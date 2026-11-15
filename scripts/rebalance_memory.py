"""Bounded, evidence-only RAM/VRAM peak estimator for OMC admissions.

This module is deliberately pure.  It neither observes hardware nor changes an
owner reservation.  A learned peak can only raise a caller's registered owner
minimum; it is never an allocatable-capacity claim.

A digest is an integrity and pinning value, not an owner signature: CLI import
accepts only runtime files already verified by the owner-runtime boundary.
"""
import argparse
import copy
import hashlib
import json
import math
from pathlib import Path

try:
    from .placement import atomic, load
except ImportError:
    from placement import atomic, load


SCHEMA = "omc-rebalance-memory-history/1"
OUTCOME_SCHEMA = "omc-rebalance-memory-outcome/1"
MAX_ROWS = 128
MIN_SAMPLES = 4
MAX_BYTES = 1 << 60


class Refused(ValueError):
    """Raised when an outcome is not immutable, verified peak evidence."""


def _require(condition, message):
    if not condition:
        raise Refused(message)


def _text(value, name, maximum=256):
    _require(type(value) is str and 1 <= len(value) <= maximum, name + " required")
    return value


def _digest(value, name):
    value = _text(value, name, 72)
    _require(value.startswith("sha256:") and len(value) == 71 and
             all(char in "0123456789abcdef" for char in value[7:]), name + " must be sha256")
    return value


def _bytes(value, name):
    _require(type(value) is int and 0 <= value <= MAX_BYTES, name + " must be bounded bytes")
    return value


def _pins(value):
    _require(type(value) is dict and 1 <= len(value) <= 16, "source_pins required")
    result = {}
    for key, digest in value.items():
        result[_text(key, "source pin key")] = _digest(digest, "source pin")
    return result


def _identity(value):
    _require(type(value) is dict and set(value) == {"workload_uid", "workload_revision", "profile_uid", "runtime_identity", "hardware_identity", "semantic_context_digest", "source_pins"},
             "identity fields")
    return {"workload_uid": _text(value["workload_uid"], "workload_uid"),
            "workload_revision": _text(value["workload_revision"], "workload_revision"),
            "profile_uid": _text(value["profile_uid"], "profile_uid"),
            "runtime_identity": _text(value["runtime_identity"], "runtime_identity"),
            "hardware_identity": _digest(value["hardware_identity"], "hardware_identity"),
            "semantic_context_digest": _digest(value["semantic_context_digest"], "semantic_context_digest"),
            "source_pins": _pins(value["source_pins"])}


def _domain(value):
    _require(type(value) is dict and set(value) == {"uid", "kind"}, "memory domain fields")
    kind = value["kind"]
    _require(kind in {"RAM", "VRAM", "UMA_SHARED"}, "unknown memory domain kind")
    return {"uid": _text(value["uid"], "memory domain uid"), "kind": kind}


def _outcome(value):
    _require(type(value) is dict and set(value) == {"schema", "outcome_id", "verified", "evidence_digest", "identity", "domain", "completion", "peak"},
             "memory outcome fields")
    _require(value["schema"] == OUTCOME_SCHEMA, "memory outcome schema")
    _require(value["verified"] is True, "unverified memory outcome")
    completion = value["completion"]
    _require(completion in {"COMPLETE", "CENSORED", "OOM"}, "memory completion")
    result = {"schema": OUTCOME_SCHEMA, "outcome_id": _text(value["outcome_id"], "outcome_id"), "verified": True,
              "evidence_digest": _digest(value["evidence_digest"], "evidence_digest"), "identity": _identity(value["identity"]),
              "domain": _domain(value["domain"]), "completion": completion}
    peak = value["peak"]
    if completion == "COMPLETE":
        _require(type(peak) is dict and set(peak) == {"kind", "bytes", "source"}, "complete peak fields")
        _require(peak["kind"] == "PEAK", "sampled current memory is not a peak")
        expected = {"RAM": "OWNER_CGROUP_MEMORY_PEAK", "VRAM": "OWNER_GPU_MEMORY_PEAK", "UMA_SHARED": "OWNER_UMA_MEMORY_PEAK"}[result["domain"]["kind"]]
        _require(peak["source"] == expected, "peak source/domain mismatch")
        result["peak"] = {"kind": "PEAK", "bytes": _bytes(peak["bytes"], "peak bytes"), "source": expected}
    else:
        _require(peak is None, "censored/OOM outcome must not claim a peak")
        result["peak"] = None
    return result


def _history(value):
    _require(type(value) is dict and set(value) == {"schema", "rows"} and value["schema"] == SCHEMA, "memory history schema")
    _require(type(value["rows"]) is list and len(value["rows"]) <= MAX_ROWS, "memory history bound")
    rows = [_outcome(row) for row in value["rows"]]
    ids = [row["outcome_id"] for row in rows]
    _require(len(ids) == len(set(ids)), "duplicate memory outcome")
    return rows


def empty_history():
    return {"schema": SCHEMA, "rows": []}


def validate_history(history):
    """Validate an optional registry snapshot without modifying or learning it."""
    return copy.deepcopy(_history(history))


def record(history, outcome):
    """Return an immutable-style copy; identical replay is idempotent."""
    rows, row = _history(history), _outcome(outcome)
    for existing in rows:
        if existing["outcome_id"] == row["outcome_id"]:
            _require(existing == row, "conflicting repeated memory outcome")
            return {"schema": SCHEMA, "rows": copy.deepcopy(rows)}
    return {"schema": SCHEMA, "rows": copy.deepcopy((rows + [row])[-MAX_ROWS:])}


def estimate(history, identity, domain, owner_minimum_bytes):
    """Return a conservative exact-identity requirement, never a capacity grant."""
    rows, identity, domain, minimum = _history(history), _identity(identity), _domain(domain), _bytes(owner_minimum_bytes, "owner minimum")
    matching = [row for row in rows if row["identity"] == identity and row["domain"] == domain]
    if any(row["completion"] in {"OOM", "CENSORED"} for row in matching):
        return {"required_bytes": minimum, "method": "HOLD_INCOMPLETE_EVIDENCE", "samples": 0, "admissible": False}
    complete = [row for row in matching if row["completion"] == "COMPLETE"]
    if len(complete) < MIN_SAMPLES:
        return {"required_bytes": minimum, "method": "OWNER_MINIMUM_ONLY", "samples": len(complete), "admissible": True}
    peaks = [row["peak"]["bytes"] for row in complete]
    required = max([minimum] + peaks)
    return {"required_bytes": required, "method": "EXACT_IDENTITY_VERIFIED_PEAK_MAX", "samples": len(complete), "admissible": True}


def admission(history, identity, domain, owner_minimum_bytes, available_bytes):
    """Answer a local constraint check; callers still need owner admission."""
    available = _bytes(available_bytes, "available bytes")
    result = estimate(history, identity, domain, owner_minimum_bytes)
    result["available_bytes"] = available
    result["status"] = "ADMIT" if result["admissible"] and available >= result["required_bytes"] else "HOLD"
    return result


def _canonical_digest(value):
    return "sha256:" + hashlib.sha256(
        json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def validate_peak_measurement(measurement, expected_prediction, workload_uid):
    """Normalize one owner peak receipt against one exact planner prediction."""
    _require(type(measurement) is dict and set(measurement) == {"workload_uid", "identity", "domain", "interval", "kind", "bytes", "verified"},
             "memory peak measurement fields")
    _require(measurement["workload_uid"] == workload_uid, "memory peak workload")
    _require(type(expected_prediction) is dict and set(expected_prediction) == {"host_memory_bytes", "gpu_memory_bytes", "domains", "status"},
             "memory prediction fields")
    _bytes(expected_prediction["host_memory_bytes"], "host memory prediction")
    _bytes(expected_prediction["gpu_memory_bytes"], "GPU memory prediction")
    _require(expected_prediction["status"] == "CONFIGURED" and type(expected_prediction["domains"]) is list and 1 <= len(expected_prediction["domains"]) <= 2,
             "unconfigured memory prediction")
    _require(measurement["verified"] is True and measurement["interval"] == "COMPLETE" and measurement["kind"] == "PEAK_BYTES",
             "unverified or non-complete memory peak")
    identity, domain = _identity(measurement["identity"]), _domain(measurement["domain"])
    candidates = [item for item in expected_prediction["domains"] if type(item) is dict and set(item) == {"identity", "domain", "owner_minimum_bytes"} and
                  identity == _identity(item["identity"]) and domain == _domain(item["domain"])]
    _require(len(candidates) == 1, "memory peak identity/domain mismatch")
    _bytes(candidates[0]["owner_minimum_bytes"], "owner minimum")
    return {"identity": identity, "domain": domain, "bytes": _bytes(measurement["bytes"], "peak bytes")}


def record_result(history, plan, result):
    """Import only completed, plan-pinned owner peak measurements.

    `memory_peaks` is optional so existing runtime receipts remain compatible.
    Every imported row is independently tied to the plan's exact prediction;
    an unbound `verified` boolean or a planner estimate cannot become data.
    """
    rows = _history(history)
    _require(type(plan) is dict and plan.get("schema") == "omc-rebalance-plan/1", "plan schema")
    _require(plan.get("plan_digest") == _canonical_digest({key: value for key, value in plan.items() if key != "plan_digest"}),
             "plan digest mismatch")
    _require(type(result) is dict and result.get("schema") == "omc-rebalance-runtime-result/1" and result.get("status") == "COMPLETE",
             "completed runtime result required")
    for result_key, plan_key in (("plan_digest", "plan_digest"), ("registry_digest", "registry_digest"),
                                 ("previous_state_digest", "state_digest"), ("semantic_context_digest", "semantic_context_digest")):
        _require(result.get(result_key) == plan.get(plan_key), "runtime " + result_key + " mismatch")
    _require(result.get("history_digest") == plan.get("history_digest"), "runtime duration history mismatch")
    history_digest = _canonical_digest(history)
    _require(plan.get("memory_history_digest") == history_digest, "plan memory history mismatch")
    _require(result.get("memory_history_digest") == plan.get("memory_history_digest") == history_digest,
             "runtime memory history mismatch")
    predictions = plan.get("metrics", {}).get("memory_predictions")
    _require(type(predictions) is dict, "memory predictions required")
    peaks = result.get("memory_peaks", [])
    _require(type(peaks) is list and len(peaks) <= 16, "memory peaks bound")
    staged = {"schema": SCHEMA, "rows": copy.deepcopy(rows)}
    moves = plan.get("moves")
    _require(type(moves) is list and len(moves) == 1 and type(moves[0]) is dict and type(moves[0].get("workload_uid")) is str,
             "plan moved workload required")
    moved_workload = moves[0]["workload_uid"]
    operation = _text(result.get("operation"), "operation")
    seen = set()
    result_digest = _canonical_digest(result)
    for index, measurement in enumerate(peaks):
        _require(type(measurement) is dict and "workload_uid" in measurement, "memory peak measurement fields")
        workload_uid = measurement["workload_uid"]
        _require(type(workload_uid) is str and workload_uid == moved_workload and workload_uid in predictions, "memory peak workload")
        expected = predictions[workload_uid]
        normalized = validate_peak_measurement(measurement, expected, workload_uid)
        outcome_key = (workload_uid, normalized["domain"]["uid"])
        _require(outcome_key not in seen, "duplicate memory peak domain")
        seen.add(outcome_key)
        outcome = {"schema": OUTCOME_SCHEMA, "outcome_id": operation + ":memory:" + workload_uid + ":" + str(index),
                   "verified": True, "evidence_digest": result_digest, "identity": normalized["identity"],
                   "domain": normalized["domain"], "completion": "COMPLETE",
                   "peak": {"kind": "PEAK", "bytes": normalized["bytes"],
                            "source": {"RAM": "OWNER_CGROUP_MEMORY_PEAK", "VRAM": "OWNER_GPU_MEMORY_PEAK", "UMA_SHARED": "OWNER_UMA_MEMORY_PEAK"}[normalized["domain"]["kind"]]}}
        staged = record(staged, outcome)
    return staged


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    record_parser = commands.add_parser("record-result")
    source = record_parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--history")
    source.add_argument("--empty-history", action="store_true")
    record_parser.add_argument("--plan", required=True)
    record_parser.add_argument("--result", required=True)
    record_parser.add_argument("--out", required=True)
    args = parser.parse_args(argv)
    try:
        # placement.load rejects symlinks and JSON over its bounded read limit.
        history = empty_history() if args.empty_history else load(args.history)
        value = record_result(history, load(args.plan), load(args.result))
        atomic(Path(args.out), value)
        print(json.dumps({"ok": True, "rows": len(value["rows"]), "history_digest": _canonical_digest(value)},
                         sort_keys=True, separators=(",", ":")))
        return 0
    except (Refused, OSError, TypeError, ValueError) as error:
        print(json.dumps({"ok": False, "error": str(error)}, sort_keys=True, separators=(",", ":")))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
