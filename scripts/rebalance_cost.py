"""Coordinator completion observations consumed by the bounded feedback loop.

This is caller-side cost, never an owner admission proof or a network benchmark.
The loop reads the observation to reject incomparable samples and to require a
gain larger than the inter-pass observation gaps. Worker time is not added to it.
"""
from __future__ import annotations

import copy
import hashlib
import math
import os
from pathlib import Path
import time

try:
    from .placement import Refused, digest, require
except ImportError:
    from placement import Refused, digest, require


SCOPE = "COORDINATOR_OBSERVED_COMPLETION/1"
SCHEMA = "omc-coordinator-cost/1"
OBSERVER = "omc-coordinator-observer/1"
MAX_PASSES = 128
MAX_NS = 10**20
COMMANDS = {"submit", "dispatch", "show", "reconcile"}
SOURCE_FILES = ("rebalance_cost.py", "rebalance_feedback_loop.py", "rebalance_workload.py")


def _ns(value):
    require(type(value) is int and 0 <= value <= MAX_NS, "Invalid coordinator nanoseconds")
    return value


def _identity(value):
    require(isinstance(value, dict) and set(value) == {"boot_id", "time_namespace", "clock", "implementation", "source_pins"},
            "Invalid coordinator clock identity")
    require(value["clock"] == "monotonic_ns", "Unsupported coordinator clock")
    require(all(isinstance(value[k], str) and 0 < len(value[k]) <= 256 for k in ("boot_id", "time_namespace", "implementation")),
            "Missing coordinator clock identity")
    require(isinstance(value["source_pins"], dict) and set(value["source_pins"]) == set(SOURCE_FILES),
            "Missing coordinator implementation pins")
    require(all(isinstance(v, str) and len(v) == 64 and set(v) <= set("0123456789abcdef") for v in value["source_pins"].values()),
            "Invalid coordinator implementation pin")
    return value


def snapshot():
    """A Linux boot/time-namespace scoped clock; absence invalidates cost only."""
    try:
        info = time.get_clock_info("monotonic")
        require(info.monotonic and not info.adjustable, "Coordinator clock is adjustable")
        identity = {"boot_id": Path("/proc/sys/kernel/random/boot_id").read_text().strip(),
                    "time_namespace": os.readlink("/proc/self/ns/time"),
                    "clock": "monotonic_ns", "implementation": info.implementation,
                    "source_pins": {name: hashlib.sha256(Path(__file__).with_name(name).read_bytes()).hexdigest()
                                    for name in SOURCE_FILES}}
        _identity(identity)
        return {"ns": time.monotonic_ns(), "identity": identity}
    except (OSError, Refused) as error:
        return {"ns": None, "identity": None, "error": str(error)[:300]}


def _sample(value):
    require(isinstance(value, dict), "Missing coordinator clock")
    return _ns(value.get("ns")), _identity(value.get("identity"))


def unavailable(reason):
    return {"schema": OBSERVER, "status": "UNAVAILABLE", "reason": str(reason)[:300]}


def merge_calls(*groups):
    """Diagnostic subspans overlap active time; never add them to total cost."""
    result = {}
    for group in groups:
        if group is None:
            continue
        require(isinstance(group, dict) and set(group) <= COMMANDS, "Invalid coordinator call commands")
        for name, row in group.items():
            require(isinstance(row, dict) and set(row) == {"count", "elapsed_ns", "errors"}, "Invalid coordinator call fields")
            require(type(row["count"]) is int and 0 < row["count"] <= 4096 and
                    type(row["errors"]) is int and 0 <= row["errors"] <= row["count"], "Invalid coordinator call count")
            _ns(row["elapsed_ns"])
            old = result.setdefault(name, {"count": 0, "elapsed_ns": 0, "errors": 0})
            for key in old:
                old[key] += row[key]
            require(old["count"] <= 4096, "Coordinator call bound exceeded")
            _ns(old["elapsed_ns"])
    return result


def _state(value, closed=False):
    require(isinstance(value, dict) and value.get("schema") == OBSERVER and value.get("status") == "MEASURING",
            "Coordinator observation unavailable")
    _identity(value["identity"])
    for key in ("started_ns", "last_end_ns", "active_ns", "gap_ns"):
        _ns(value[key])
    require(type(value["passes"]) is int and 0 <= value["passes"] <= MAX_PASSES, "Coordinator pass bound exceeded")
    require(value["last_end_ns"] - value["started_ns"] == value["active_ns"] + value["gap_ns"],
            "Coordinator timing partition mismatch")
    if closed:
        require(value.get("open_ns") is None, "Interrupted coordinator pass")
    merge_calls(value["owner_calls"])
    return value


def begin(previous, clock):
    """Checkpoint the returned open pass before any owner action."""
    if isinstance(previous, dict) and previous.get("status") == "UNAVAILABLE":
        return copy.deepcopy(previous)
    try:
        now, identity = _sample(clock)
        if previous is None:
            value = {"schema": OBSERVER, "status": "MEASURING", "identity": copy.deepcopy(identity),
                     "started_ns": now, "last_end_ns": now, "active_ns": 0, "gap_ns": 0,
                     "passes": 0, "open_ns": None, "owner_calls": {}}
        else:
            value = copy.deepcopy(_state(previous, closed=True))
        require(value["identity"] == identity, "Coordinator clock or implementation changed")
        require(now >= value["last_end_ns"], "Coordinator clock moved backwards")
        require(value["passes"] < MAX_PASSES, "Coordinator pass bound exceeded")
        value["gap_ns"] += now - value["last_end_ns"]
        value["last_end_ns"] = now
        value["open_ns"] = now
        return value
    except (Refused, KeyError, TypeError) as error:
        return unavailable(error)


def end(observer, clock, owner_calls=None):
    if isinstance(observer, dict) and observer.get("status") == "UNAVAILABLE":
        return copy.deepcopy(observer)
    try:
        value = copy.deepcopy(_state(observer))
        now, identity = _sample(clock)
        require(value["identity"] == identity, "Coordinator clock or implementation changed")
        start = _ns(value.get("open_ns"))
        require(start == value["last_end_ns"] and now >= start, "Invalid coordinator pass order")
        value["active_ns"] += now - start
        value["last_end_ns"] = now
        value["passes"] += 1
        value["open_ns"] = None
        value["owner_calls"] = merge_calls(value["owner_calls"], owner_calls)
        _state(value, closed=True)
        require(sum(v["elapsed_ns"] for v in value["owner_calls"].values()) <= value["active_ns"],
                "Coordinator call time exceeds containing spans")
        return value
    except (Refused, KeyError, TypeError) as error:
        return unavailable(error)


def finish(observer, evidence):
    """Bind caller timing to the independently verified native result, once."""
    value = {"schema": SCHEMA, "score_scope": SCOPE, "job_id": evidence["job_id"], "run_id": evidence["run_id"],
             "evidence_digest": digest(evidence)}
    try:
        row = _state(observer, closed=True)
        require(row["passes"] > 0, "No completed coordinator pass")
        value.update(status="MEASURED", identity=copy.deepcopy(row["identity"]),
                     started_ns=row["started_ns"], ended_ns=row["last_end_ns"],
                     elapsed_ns=row["last_end_ns"] - row["started_ns"], active_ns=row["active_ns"],
                     observer_gap_ns=row["gap_ns"], pass_count=row["passes"], owner_calls=copy.deepcopy(row["owner_calls"]))
    except (Refused, KeyError, TypeError) as error:
        reason = observer.get("reason", str(error)) if isinstance(observer, dict) else str(error)
        value.update(status="UNAVAILABLE", reason=str(reason)[:300])
    value["cost_digest"] = digest(value)
    return value


def validate(value, evidence):
    require(isinstance(value, dict) and value.get("schema") == SCHEMA and value.get("score_scope") == SCOPE,
            "Missing coordinator completion observation")
    require(value.get("cost_digest") == digest({k: v for k, v in value.items() if k != "cost_digest"}), "Coordinator cost digest mismatch")
    require(value.get("status") == "MEASURED", "Coordinator cost unavailable")
    require(set(value) == {"schema", "score_scope", "job_id", "run_id", "evidence_digest", "status", "identity", "started_ns", "ended_ns",
                           "elapsed_ns", "active_ns", "observer_gap_ns", "pass_count", "owner_calls", "cost_digest"}, "Coordinator cost fields")
    require(value["job_id"] == evidence["job_id"] and value["run_id"] == evidence["run_id"] and
            value["evidence_digest"] == digest(evidence), "Coordinator cost result binding mismatch")
    _identity(value["identity"])
    for key in ("started_ns", "ended_ns", "elapsed_ns", "active_ns", "observer_gap_ns"):
        _ns(value[key])
    require(type(value["pass_count"]) is int and 1 <= value["pass_count"] <= MAX_PASSES, "Coordinator pass count invalid")
    require(value["ended_ns"] - value["started_ns"] == value["elapsed_ns"] == value["active_ns"] + value["observer_gap_ns"],
            "Coordinator cost timing partition mismatch")
    calls = merge_calls(value["owner_calls"])
    require(sum(v["elapsed_ns"] for v in calls.values()) <= value["active_ns"], "Coordinator calls exceed active time")
    phases = evidence["phase_seconds"]
    require(all(type(phases[k]) in (int, float) and math.isfinite(phases[k]) and phases[k] >= 0 for k in ("wait", "stage", "run", "verify")),
            "Invalid worker phases for coordinator cost")
    worker_ns = sum(phases[k] for k in ("wait", "stage", "run", "verify")) * 10**9
    require(value["elapsed_ns"] + 1 >= worker_ns, "Coordinator observation cannot contain worker phases")
    return value["elapsed_ns"] / 10**6, value["observer_gap_ns"] / 10**6
