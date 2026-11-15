#!/usr/bin/env python3
"""Bounded, resumable bridge from the registered proposer to one runtime canary.

The cycle has no scheduler or reservation state of its own.  It pins the inputs
used for a single broker job, then delegates every owner effect to the existing
broker and runtime journals.
"""
import argparse
import hashlib
import json
import math
import re
import time
from pathlib import Path

try:
    from . import rebalance_broker as broker
    from . import rebalance_finalize as finalizer
    from . import rebalance_runtime as runtime
    from .placement import atomic, digest, load, require
    from .rebalance_runtime import locked
except ImportError:
    import rebalance_broker as broker
    import rebalance_finalize as finalizer
    import rebalance_runtime as runtime
    from placement import atomic, digest, load, require
    from rebalance_runtime import locked

MAX_PASSES = 16
MAX_WALL = 900
TERMINAL = {"COMPLETE", "ROLLED_BACK", "HOLD", "FAILED"}


def _absolute(path):
    path = Path(path).absolute()
    require(path.is_absolute() and not path.is_symlink(), "absolute regular path required")
    return path


def _pin(path):
    path = _absolute(path)
    require(path.is_file(), "missing input")
    raw = path.read_bytes()
    return {"path": str(path), "bytes_sha256": hashlib.sha256(raw).hexdigest()}


def _read_pin(pin):
    path = Path(pin["path"])
    require(path.is_file() and not path.is_symlink(), "mutable cycle input missing")
    require(hashlib.sha256(path.read_bytes()).hexdigest() == pin["bytes_sha256"],
            "mutable cycle input drift")
    return load(path)


def _write(path, value):
    atomic(Path(path), value)


def _now(value):
    value = time.time() if value is None else value
    require(type(value) in (int, float) and math.isfinite(value), "finite epoch required")
    return value


def _cycle(path):
    value = load(path)
    require(value.get("schema") == "omc-rebalance-cycle/1", "bad cycle")
    return value


def _runtime_dir(cycle):
    return Path(cycle["runtime_state"]).parent / "operations" / cycle["operation"]


def _runtime_started(cycle):
    directory = _runtime_dir(cycle)
    return any((directory / name).is_file()
               for name in ("intent.json", "prepared-result.json", "result.json"))


def _current_inputs(cycle):
    """Reject changes before an effect; permit only same-operation recovery.

    Runtime commits necessarily change its durable state.  Once the matching
    runtime journal exists, that one file is read live for recovery, while all
    admission/configuration inputs retain their original byte pins.
    """
    values = {}
    runtime_pin = cycle["runtime_state_pin"]
    if _runtime_started(cycle):
        runtime_path = Path(runtime_pin["path"])
        require(runtime_path.is_file() and not runtime_path.is_symlink(), "runtime state missing")
    else:
        _read_pin(runtime_pin)
    runtime_finished = (_runtime_dir(cycle) / "result.json").is_file()
    for name, pin in cycle["inputs"].items():
        if name == "state" and _runtime_started(cycle):
            path = Path(pin["path"])
            require(path.is_file() and not path.is_symlink(), "runtime state missing")
            values[name] = load(path)
        elif name == "feedback" and runtime_finished:
            # Finalizing learning legitimately changes feedback before a crash
            # can persist the cycle receipt. The same result journal is the
            # only authority for allowing this recovery read.
            path = Path(pin["path"])
            require(path.is_file() and not path.is_symlink(), "feedback missing")
            values[name] = load(path)
        else:
            values[name] = _read_pin(pin)
    return values


def init_cycle(path, *, owner, operation, runtime_state, feedback, registry, state,
               observations, config, service_uid, gpu_uuid, knowledge=False, now=None):
    """Pin one proposer input and create a read-only coordinator record."""
    path = _absolute(path)
    require(re.fullmatch(r"[a-z0-9][a-z0-9-]{0,62}", operation), "bad operation")
    require(not path.exists(), "cycle already exists")
    now = _now(now)
    runtime_state = _absolute(runtime_state)
    owner = _absolute(owner)
    supplied = {name: _absolute(value) for name, value in {
        "runtime_state": runtime_state, "feedback": feedback, "registry": registry,
        "state": state, "observations": observations, "config": config,
    }.items()}
    # Keep the complete filename so cycles with different extensions cannot
    # accidentally share immutable artifacts or a broker operation journal.
    bundle_path = path.with_name(path.name + ".bundle.json")
    config_path = path.with_name(path.name + ".config.json")
    broker_operation_path = path.with_name(path.name + ".broker-operation.json")
    artifacts = [path, bundle_path, config_path, broker_operation_path]
    require(len({str(item) for item in artifacts}) == len(artifacts) and
            not ({str(item) for item in artifacts} & {str(owner), *(str(item) for item in supplied.values())}),
            "cycle artifact/input path collision")
    # Serialize initialization of this cycle. A crash leaving partial
    # artifacts is refused on retry rather than overwriting those artifacts.
    with locked(path):
        require(not any(item.exists() or item.is_symlink() for item in artifacts),
                "cycle or immutable artifact already exists")
        inputs = {name: _pin(value) for name, value in supplied.items() if name != "runtime_state"}
        values = {name: _read_pin(pin) for name, pin in inputs.items()}
        require(digest(values["state"]) == digest(load(runtime_state)),
                "planner state and runtime state differ")
        history, derived = finalizer.planner_inputs(values["registry"], values["feedback"])
        # prepare only builds a bounded input; it never contacts the owner.
        bundle = broker.prepare(derived, values["state"], values["observations"],
                                service_uid, gpu_uuid, history, now, with_knowledge=knowledge)
        _write(bundle_path, bundle)
        # Runtime consumes an immutable configuration artifact, not a mutable
        # path supplied at a later step. Original config pin detects drift.
        _write(config_path, values["config"])
        value = {
            "schema": "omc-rebalance-cycle/1", "operation": operation,
            "owner": str(owner), "runtime_state": str(runtime_state),
            "runtime_state_pin": _pin(runtime_state),
            "created_at_epoch": now, "deadline_epoch": now + MAX_WALL,
            "passes": 0, "status": "READY_TO_INFER", "inputs": inputs,
            "bundle": _pin(bundle_path), "config_artifact": _pin(config_path),
            "broker_operation": str(broker_operation_path),
            "runtime_result": None,
        }
        _write(path, value)
        return value


def advance(path, now=None, broker_run=broker.run, consume=broker.consume,
            apply=runtime.apply_with_feedback):
    """Make one broker *or* one runtime pass, never both in one invocation."""
    path = _absolute(path)
    now = _now(now)
    # Cycle lock is deliberately outermost. Runtime then preserves its required
    # feedback -> state order inside apply_with_feedback.
    with locked(path):
        cycle = _cycle(path)
        if cycle["status"] in TERMINAL or cycle["status"] == "WAITING_OWNER_RECONCILIATION":
            return cycle
        if cycle["passes"] >= MAX_PASSES:
            cycle["status"] = "WAITING_OWNER_RECONCILIATION"
            cycle["reason"] = "cycle pass bound reached"
            _write(path, cycle)
            return cycle
        values = _current_inputs(cycle)
        bundle = _read_pin(cycle["bundle"])
        config = _read_pin(cycle["config_artifact"])
        cycle["passes"] += 1
        # The pass budget is durable before a broker/runtime call: a process
        # death after an external effect cannot produce unlimited retries.
        _write(path, cycle)
        expired = now >= cycle["deadline_epoch"]
        if cycle["status"] in {"READY_TO_INFER", "WAITING_INFERENCE"}:
            # broker.run can dispatch a QUEUED job. After deadline it is not
            # safe to call that combined submit/dispatch API at all; leave the
            # same durable operation for an owner-specific reconciler.
            if expired:
                cycle["status"] = "WAITING_OWNER_RECONCILIATION"
                cycle["reason"] = "deadline forbids broker dispatch"
                _write(path, cycle)
                return cycle
            result = broker_run(cycle["owner"], Path(cycle["broker_operation"]),
                                bundle, cycle["operation"])
            job = result["job"]
            cycle["broker_pass"] = result
            if job.get("state") not in broker.TERMINAL:
                cycle["status"] = "WAITING_INFERENCE"
            elif job.get("state") != "SUCCEEDED":
                cycle["status"] = "FAILED"
                cycle["reason"] = "inference terminal " + str(job.get("state"))
            else:
                proposal = consume(bundle, job, now)
                cycle["proposal"] = proposal
                cycle["status"] = "READY_TO_APPLY" if proposal["plan"].get("status") == "READY" else "HOLD"
            _write(path, cycle)
            return cycle
        if cycle["status"] == "READY_TO_APPLY":
            # Apply is a canary owner effect. Past deadline we leave a durable,
            # explicit state for an operator; we never start it late.
            # An intent/reserve journal is not a receipt: recover=True could
            # still issue owner phases. At deadline only a completed result is
            # safe to feed through feedback replay; all other recovery waits.
            if expired and not (_runtime_dir(cycle) / "result.json").is_file():
                cycle["status"] = "WAITING_OWNER_RECONCILIATION"
                cycle["reason"] = "deadline before runtime completion"
                _write(path, cycle)
                return cycle
            result = apply(Path(cycle["inputs"]["feedback"]["path"]), values["registry"], Path(cycle["runtime_state"]),
                           cycle["proposal"]["plan"], values["observations"], config,
                           cycle["operation"], recover=_runtime_started(cycle),
                           proposal_result=cycle["proposal"], finalize=True)
            cycle["runtime_result"] = result
            cycle["status"] = result["status"]
            _write(path, cycle)
            return cycle
        raise ValueError("unknown cycle state")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    init = sub.add_parser("init")
    for name in ("cycle", "owner", "operation", "runtime-state", "feedback", "registry", "state",
                 "observations", "config", "service-uid", "gpu-uuid"):
        init.add_argument("--" + name, required=True)
    init.add_argument("--knowledge", action="store_true")
    step = sub.add_parser("step"); step.add_argument("--cycle", required=True)
    show = sub.add_parser("show"); show.add_argument("--cycle", required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "init":
            output = init_cycle(args.cycle, owner=args.owner, operation=args.operation,
                runtime_state=args.runtime_state, feedback=args.feedback, registry=args.registry,
                state=args.state, observations=args.observations, config=args.config,
                service_uid=args.service_uid, gpu_uuid=args.gpu_uuid, knowledge=args.knowledge)
        elif args.command == "step":
            output = advance(args.cycle)
        else:
            output = _cycle(_absolute(args.cycle))
        print(json.dumps(output, ensure_ascii=False, indent=2))
        return 0
    except Exception as error:
        print(json.dumps({"status": "BLOCKED", "reason": str(error)}))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
