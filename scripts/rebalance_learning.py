"""Bounded contextual duration estimates for OMC rebalance proposals.

This is a local, deterministic aid for ranking already-valid plans.  It does
not reserve or move resources, alter an HSWM graph, or claim calibrated
statistical confidence.  Callers must independently validate every proposed
placement and its observation pins.
"""

import copy
import hashlib
import json
import math


SCHEMA = "omc-rebalance-history/1"
MAX_ROWS = 256
MIN_LEARNED_SAMPLES = 6
RIDGE_LAMBDA = 1.0
MIN_DURATION_MS = 1e-6
MAX_DURATION_MS = 1e12


class Refused(ValueError):
    """Raised for a malformed or inconsistent learning record."""


def _require(condition, message):
    if not condition:
        raise Refused(message)


def _finite_number(value, name, *, positive=False):
    _require(type(value) in (int, float) and not isinstance(value, bool) and math.isfinite(value),
             name + " must be finite")
    _require(not positive or MIN_DURATION_MS <= value <= MAX_DURATION_MS, name + " outside bounded duration range")
    return float(value)


def _profile(value):
    _require(type(value) is str and 1 <= len(value) <= 512, "profile_key required")
    return value


def _features(value):
    _require(type(value) is list and len(value) == 4, "features must contain four floats")
    result = []
    for index, item in enumerate(value):
        _require(type(item) is float and math.isfinite(item), "feature must be finite float")
        result.append(item)
    _require(result[0] == 1.0, "features[0] must be 1.0")
    for item in result[1:]:
        _require(0.0 <= item <= 1.0, "resource demand fraction outside 0..1")
    return result


def _outcome(value):
    _require(type(value) is str and 1 <= len(value) <= 128, "outcome_id required")
    return value


def _row(value):
    _require(type(value) is dict, "history row must be an object")
    _require(set(value) == {"profile_key", "features", "base_ms", "duration_ms", "outcome", "verified", "outcome_id"},
             "history row fields")
    row = {
        "profile_key": _profile(value["profile_key"]),
        "features": _features(value["features"]),
        "base_ms": _finite_number(value["base_ms"], "base_ms", positive=True),
        "duration_ms": _finite_number(value["duration_ms"], "duration_ms", positive=True),
        "outcome_id": _outcome(value["outcome_id"]),
    }
    _require(value["outcome"] == "COMPLETE", "only COMPLETE observations are admissible")
    _require(value["verified"] is True, "only verified observations are admissible")
    row.update({"outcome": "COMPLETE", "verified": True})
    return row


def _history(value):
    _require(type(value) is dict and set(value) == {"schema", "rows"}, "history fields")
    _require(value["schema"] == SCHEMA, "history schema")
    _require(type(value["rows"]) is list and len(value["rows"]) <= MAX_ROWS, "history row limit")
    rows = [_row(row) for row in value["rows"]]
    ids = [row["outcome_id"] for row in rows]
    _require(len(ids) == len(set(ids)), "duplicate outcome_id in history")
    return rows


def empty_history():
    """Return a fresh, in-memory history document; this function never writes it."""
    return {"schema": SCHEMA, "rows": []}


def _solve(matrix, vector):
    """Deterministic Gaussian elimination for the fixed 4x4 ridge system."""
    augmented = [list(row) + [value] for row, value in zip(matrix, vector)]
    count = len(augmented)
    for column in range(count):
        pivot = max(range(column, count), key=lambda row: (abs(augmented[row][column]), -row))
        _require(abs(augmented[pivot][column]) > 1e-12, "singular ridge system")
        augmented[column], augmented[pivot] = augmented[pivot], augmented[column]
        divisor = augmented[column][column]
        augmented[column] = [item / divisor for item in augmented[column]]
        for row in range(count):
            if row == column:
                continue
            factor = augmented[row][column]
            augmented[row] = [left - factor * right for left, right in zip(augmented[row], augmented[column])]
    return [augmented[row][-1] for row in range(count)]


def _fit(rows):
    matrix = [[0.0] * 4 for _ in range(4)]
    vector = [0.0] * 4
    targets = []
    for row in rows:
        target = row["duration_ms"] / row["base_ms"]
        _require(math.isfinite(target) and 0 < target <= MAX_DURATION_MS, "duration/base ratio outside bounded range")
        targets.append(target)
        for i in range(4):
            vector[i] += row["features"][i] * target
            for j in range(4):
                matrix[i][j] += row["features"][i] * row["features"][j]
    for index in range(4):
        matrix[index][index] += RIDGE_LAMBDA
    coefficients = _solve(matrix, vector)
    residual = max(abs(target - sum(coefficient * feature for coefficient, feature in zip(coefficients, row["features"])))
                   for target, row in zip(targets, rows))
    return coefficients, residual


def predict(profile_key, base_ms, features, history):
    """Return a bounded estimate from verified samples for one exact profile."""
    profile_key = _profile(profile_key)
    base_ms = _finite_number(base_ms, "base_ms", positive=True)
    features = _features(features)
    rows = _history(history)
    matching = [row for row in rows if row["profile_key"] == profile_key]
    if len(matching) < MIN_LEARNED_SAMPLES:
        return {"estimate_ms": base_ms, "conservative_ms": base_ms,
                "method": "OWNER_PRIOR", "samples": len(matching)}
    coefficients, residual = _fit(matching)
    multiplier = sum(coefficient * feature for coefficient, feature in zip(coefficients, features))
    _require(math.isfinite(multiplier) and math.isfinite(residual), "nonfinite learned estimate")
    estimate = max(MIN_DURATION_MS, base_ms * multiplier)
    conservative = max(MIN_DURATION_MS, estimate + base_ms * residual)
    _require(math.isfinite(estimate) and math.isfinite(conservative), "nonfinite learned duration")
    return {"estimate_ms": estimate, "conservative_ms": conservative,
            "method": "RIDGE_RESIDUAL_MULTIPLIER", "samples": len(matching)}


def record(history, profile_key, base_ms, features, duration_ms, outcome_id):
    """Return a new bounded history after admitting one verified completion.

    The caller supplies only completed and independently verified measurements;
    malformed or conflicting duplicate observations are refused rather than
    silently ignored.
    """
    rows = _history(history)
    row = {
        "profile_key": _profile(profile_key), "features": _features(features),
        "base_ms": _finite_number(base_ms, "base_ms", positive=True),
        "duration_ms": _finite_number(duration_ms, "duration_ms", positive=True),
        "outcome": "COMPLETE", "verified": True, "outcome_id": _outcome(outcome_id),
    }
    for existing in rows:
        if existing["outcome_id"] == row["outcome_id"]:
            _require(existing == row, "conflicting repeated outcome_id")
            return {"schema": SCHEMA, "rows": copy.deepcopy(rows)}
    rows.append(row)
    return {"schema": SCHEMA, "rows": copy.deepcopy(rows[-MAX_ROWS:])}


def _digest(value):
    """Match OMC's canonical SHA-256 pins without importing a runtime writer."""
    return "sha256:" + hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()


def record_result(history, plan, result):
    """Admit verified measurements from one completed owner-runtime transition.

    This is deliberately a pure transformation.  It accepts only the runtime
    result tied byte-for-byte to the plan and its prior semantic context; it
    does not treat a planner estimate or an owner receipt as a performance
    observation by itself.
    """
    rows = _history(history)
    _require(type(plan) is dict and plan.get("schema") == "omc-rebalance-plan/1", "plan schema")
    _require(plan.get("plan_digest") == _digest({key: value for key, value in plan.items() if key != "plan_digest"}),
             "plan digest mismatch")
    _require(type(result) is dict and result.get("schema") == "omc-rebalance-runtime-result/1" and
             result.get("status") == "COMPLETE", "completed runtime result required")
    _require(result.get("plan_digest") == plan.get("plan_digest"), "runtime plan digest mismatch")
    _require(result.get("registry_digest") == plan.get("registry_digest"), "runtime registry digest mismatch")
    _require(result.get("previous_state_digest") == plan.get("state_digest"), "runtime previous state mismatch")
    _require(result.get("semantic_context_digest") == plan.get("semantic_context_digest"),
             "runtime semantic context mismatch")
    _require(result.get("history_digest") == _digest(history), "runtime history digest mismatch")
    predictions = plan.get("metrics", {}).get("predictions")
    _require(type(predictions) is dict and result.get("predictions") == predictions,
             "runtime prediction pin mismatch")
    operation = _outcome(result.get("operation"))
    measurements = result.get("measurements")
    _require(type(measurements) is list and measurements, "runtime measurements required")
    staged = {"schema": SCHEMA, "rows": copy.deepcopy(rows)}
    seen = set()
    for index, measurement in enumerate(measurements):
        _require(type(measurement) is dict and set(measurement) == {"workload_uid", "duration_ms", "verified"},
                 "runtime measurement fields")
        uid = measurement["workload_uid"]
        _require(type(uid) is str and uid in predictions and uid not in seen, "runtime measurement workload")
        seen.add(uid)
        _require(measurement["verified"] is True, "runtime measurement is not verified")
        prediction = predictions[uid]
        _require(type(prediction) is dict and {"profile_key", "features", "base_ms"} <= set(prediction),
                 "plan prediction provenance")
        staged = record(staged, prediction["profile_key"], prediction["base_ms"], prediction["features"],
                        measurement["duration_ms"], operation + ":" + uid + ":" + str(index))
    return staged
