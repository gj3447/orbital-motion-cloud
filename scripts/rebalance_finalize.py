#!/usr/bin/env python3
"""Atomically commit OMC duration and memory learning after a runtime result.

The feedback state is a local learning snapshot, not an owner reservation or
an execution ledger.  Both histories live in one bounded JSON document, so a
crash cannot publish one history without the other.
"""
import argparse
import copy
import json
import os
import re
from pathlib import Path

try:
    from .resource_judgment import verdict
    from .placement import Refused, atomic, digest, load, require
    from . import rebalance_learning as learning
    from . import rebalance_memory as memory
    from .rebalance_runtime import locked
except ImportError:
    from resource_judgment import verdict
    from placement import Refused, atomic, digest, load, require
    import rebalance_learning as learning
    import rebalance_memory as memory
    from rebalance_runtime import locked


SCHEMA = "omc-rebalance-feedback-state/1"
MAX_COMMITS = 256


def _text(value, name):
    require(type(value) is str and 1 <= len(value) <= 128, name + " required")
    return value


def _pin(value, name):
    require(type(value) is str and len(value) == 71 and value.startswith("sha256:") and
            all(char in "0123456789abcdef" for char in value[7:]), name + " must be sha256")
    return value


def _commit(value):
    require(type(value) is dict and set(value) == {"operation", "plan_digest", "result_digest",
                                                    "duration_history_digest", "memory_history_digest"},
            "feedback commit fields")
    return {"operation": _text(value["operation"], "feedback operation"),
            "plan_digest": _pin(value["plan_digest"], "feedback plan digest"),
            "result_digest": _pin(value["result_digest"], "feedback result digest"),
            "duration_history_digest": _pin(value["duration_history_digest"], "feedback duration digest"),
            "memory_history_digest": _pin(value["memory_history_digest"], "feedback memory digest")}


def validate_feedback(value):
    """Return a defensive, bounded feedback snapshot or refuse it."""
    require(type(value) is dict and set(value) == {"schema", "generation", "duration_history",
                                                    "memory_history", "commits"}, "feedback state fields")
    require(value["schema"] == SCHEMA, "feedback state schema")
    require(type(value["generation"]) is int and 0 <= value["generation"] <= 2 ** 63 - 1,
            "feedback generation")
    # Duration learning predates a public validation wrapper; its bounded
    # internal validator is the same one used by predict/record.
    duration = learning._history(value["duration_history"])
    memory_rows = memory.validate_history(value["memory_history"])
    duration_history = {"schema": learning.SCHEMA, "rows": duration}
    memory_history = {"schema": memory.SCHEMA, "rows": memory_rows}
    require(type(value["commits"]) is list and len(value["commits"]) <= MAX_COMMITS,
            "feedback commit bound")
    commits = [_commit(item) for item in value["commits"]]
    operations = [item["operation"] for item in commits]
    require(len(operations) == len(set(operations)), "duplicate feedback operation")
    if commits:
        latest = commits[-1]
        require(latest["duration_history_digest"] == digest(duration_history) and
                latest["memory_history_digest"] == digest(memory_history),
                "feedback latest commit does not match histories")
    return {"schema": SCHEMA, "generation": value["generation"],
            "duration_history": duration_history, "memory_history": memory_history,
            "commits": commits}


def empty_feedback(duration_history=None, memory_history=None):
    """Create an uncommitted pair of already validated learning histories."""
    duration_history = learning.empty_history() if duration_history is None else duration_history
    memory_history = memory.empty_history() if memory_history is None else memory_history
    return validate_feedback({"schema": SCHEMA, "generation": 0,
                              "duration_history": duration_history, "memory_history": memory_history,
                              "commits": []})


def load_feedback(path):
    """Load the one state document that a next planning run is allowed to use."""
    return validate_feedback(load(path))


def pending_path(path):
    path = Path(path)
    return path.with_name(path.name + ".pending.json")


def pending_operation(path):
    """Read a crash-persistent operation gate while holding the feedback lock."""
    marker = pending_path(path)
    if not marker.exists() and not marker.is_symlink():
        return None
    value = load(marker)
    require(type(value) is dict and set(value) == {"schema", "operation", "plan_digest", "runtime_state"} and
            value.get("schema") == "omc-feedback-pending/1", "feedback pending fields")
    _text(value["operation"], "pending operation")
    require(re.fullmatch("[a-z0-9][a-z0-9-]{0,62}", value["operation"]) is not None,
            "pending operation key")
    _pin(value["plan_digest"], "pending plan")
    require(type(value["runtime_state"]) is str and Path(value["runtime_state"]).is_absolute(),
            "pending runtime state path")
    return value


def begin_operation(path, operation, plan_digest, runtime_state):
    """Fence the next learning transition before any owner effect (lock held)."""
    expected = {"schema": "omc-feedback-pending/1", "operation": operation,
                "plan_digest": plan_digest, "runtime_state": str(Path(runtime_state).absolute())}
    pending = pending_operation(path)
    require(pending is None or pending == expected, "Finish pending feedback operation before another execution")
    if pending is None:
        atomic(pending_path(path), expected)


def finish_operation(path):
    """Release the durable gate only after feedback publication or safe abort."""
    marker = pending_path(path)
    if marker.exists():
        marker.unlink()
        fd = os.open(marker.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def planner_inputs(registry, feedback):
    """Return (duration_history, registry copy) with memory history from feedback.

    The caller supplies this derived registry to ``make_plan``.  Replacing the
    embedded history is deliberate: a registry is a capability/admission
    snapshot, while this state is the sole local learning snapshot.
    """
    feedback = validate_feedback(feedback)
    require(type(registry) is dict, "registry required")
    derived = copy.deepcopy(registry)
    derived["memory_history"] = copy.deepcopy(feedback["memory_history"])
    return copy.deepcopy(feedback["duration_history"]), derived


def _same_commit(existing, expected):
    require(existing == expected, "conflicting replay of feedback operation")


def finalize(feedback, plan, result):
    """Pure all-or-nothing history transition for one completed operation."""
    prior = validate_feedback(feedback)
    require(type(plan) is dict and plan.get("schema") == "omc-rebalance-plan/1", "plan schema")
    require(plan.get("plan_digest") == digest({key: value for key, value in plan.items() if key != "plan_digest"}),
            "plan digest mismatch")
    require(type(result) is dict and result.get("schema") == "omc-rebalance-runtime-result/1" and
            result.get("status") == "COMPLETE", "completed runtime result required")
    operation = _text(result.get("operation"), "runtime operation")
    require(result.get("plan_digest") == plan.get("plan_digest"), "runtime plan digest mismatch")
    # A crash after atomic publication leaves the old plan's prior-history pins
    # stale.  Check a durable operation/result identity before those pins so a
    # byte-identical replay is harmless, while any altered replay is refused.
    duplicate = [item for item in prior["commits"] if item["operation"] == operation]
    if duplicate:
        _same_commit(duplicate[0], {"operation": operation, "plan_digest": _pin(plan.get("plan_digest"), "plan digest"),
                                    "result_digest": digest(result),
                                    "duration_history_digest": duplicate[0]["duration_history_digest"],
                                    "memory_history_digest": duplicate[0]["memory_history_digest"]})
        return prior
    decision = verdict('hswm', {
        'duration_matches': plan.get('history_digest') == digest(prior['duration_history']),
        'memory_matches': plan.get('memory_history_digest') == digest(prior['memory_history']),
    })
    require(decision != 'DURATION_HISTORY_CHANGED', "feedback duration history changed")
    require(decision == 'RECORD_OUTCOME', "feedback memory history changed")
    # Validate both complete transformations before returning a state that can
    # be written.  No caller can persist a duration-only update on memory error.
    next_duration = learning.record_result(prior["duration_history"], plan, result)
    next_memory = memory.record_result(prior["memory_history"], plan, result)
    expected = {"operation": operation,
                "plan_digest": _pin(plan.get("plan_digest"), "plan digest"),
                "result_digest": digest(result),
                "duration_history_digest": digest(next_duration),
                "memory_history_digest": digest(next_memory)}
    commits = (prior["commits"] + [expected])[-MAX_COMMITS:]
    return validate_feedback({"schema": SCHEMA, "generation": prior["generation"] + 1,
                              "duration_history": next_duration, "memory_history": next_memory,
                              "commits": commits})


def commit(state_path, plan, result):
    """Import a trusted local runtime result under the single feedback lock.

    Hash pins validate consistency, not the writer's authority. Callers must
    supply the durable result produced by their registered runtime; arbitrary
    external JSON is not authenticated by this local import API.
    """
    state_path = Path(state_path).absolute()
    with locked(state_path):
        pending = pending_operation(state_path)
        if pending is not None:
            require(type(plan) is dict and type(result) is dict and
                    pending["operation"] == result.get("operation") and
                    pending["plan_digest"] == plan.get("plan_digest"),
                    "Finish pending feedback operation before another result")
            durable = Path(pending["runtime_state"]).parent / "operations" / pending["operation"] / "result.json"
            require(load(durable) == result, "Pending feedback requires its durable runtime result")
        current = load_feedback(state_path)
        updated = finalize(current, plan, result)
        if updated != current:
            atomic(state_path, updated)
        if pending is not None:
            finish_operation(state_path)
        return updated


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    init = commands.add_parser("init")
    init.add_argument("--state", required=True)
    duration = init.add_mutually_exclusive_group(required=True)
    duration.add_argument("--history")
    duration.add_argument("--empty-history", action="store_true")
    memory_arg = init.add_mutually_exclusive_group(required=True)
    memory_arg.add_argument("--memory-history")
    memory_arg.add_argument("--empty-memory-history", action="store_true")
    final = commands.add_parser("finalize")
    final.add_argument("--state", required=True)
    final.add_argument("--plan", required=True)
    final.add_argument("--result", required=True)
    args = parser.parse_args(argv)
    try:
        state_path = Path(args.state).absolute()
        if args.command == "init":
            value = empty_feedback(learning.empty_history() if args.empty_history else load(args.history),
                                   memory.empty_history() if args.empty_memory_history else load(args.memory_history))
            with locked(state_path):
                require(not state_path.exists(), "feedback state already exists")
                atomic(state_path, value)
        else:
            value = commit(state_path, load(args.plan), load(args.result))
        print(json.dumps({"ok": True, "generation": value["generation"],
                          "duration_history_digest": digest(value["duration_history"]),
                          "memory_history_digest": digest(value["memory_history"])},
                         sort_keys=True, separators=(",", ":")))
        return 0
    except (Refused, learning.Refused, memory.Refused, OSError, TypeError, ValueError) as error:
        print(json.dumps({"ok": False, "error": str(error)}, sort_keys=True, separators=(",", ":")))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
