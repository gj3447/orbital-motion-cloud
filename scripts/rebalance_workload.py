#!/usr/bin/env python3
"""Run one pinned OMC corpus audit through the Dashboard's shared broker.

The broker remains the owner of reservations, systemd limits, dispatch and
release.  This adapter only preserves OMC evidence and resumes the same owner
job after an ambiguous response; it never changes a placement or HSWM state.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess
import time

try:
    from .placement import Refused, atomic, load, require
    from .rebalance_broker import owner_call, pins, verify_shared_owner
    from .rebalance_runtime import locked
    from .rebalance_workload_evidence import consume as consume_evidence, validate_bundle, REMOTE_TEMPLATE
    from .rebalance_corpus import read_bytes
except ImportError:
    from placement import Refused, atomic, load, require
    from rebalance_broker import owner_call, pins, verify_shared_owner
    from rebalance_runtime import locked
    from rebalance_workload_evidence import consume as consume_evidence, validate_bundle, REMOTE_TEMPLATE
    from rebalance_corpus import read_bytes


TEMPLATE = "research-corpus-audit/v1"
TERMINAL = {"SUCCEEDED", "FAILED", "CANCELLED", "REJECTED"}
# These participate in local/staged corpus execution but are not included in
# rebalance_broker's proposer-specific source list.
EXTRA_OWNER_FILES = ("scripts/resource_staging.py", "scripts/fleet_probe.py",
                     "scripts/resource_remote_corpus_worker.py")


def owner_pins(root):
    """Pin every Dashboard source that can affect this registered workload."""
    root = Path(root)
    result = dict(pins(root))
    for name in EXTRA_OWNER_FILES:
        path = root / name
        require(path.is_file() and not path.is_symlink(), "Missing registered owner implementation")
        result[name] = hashlib.sha256(path.read_bytes()).hexdigest()
    return result


def _operation(path):
    path = Path(path).absolute()
    require(path.parent.is_absolute() and path.parent.resolve() == path.parent,
            "Operation parent must be an existing canonical absolute path")
    return path


def _intent(path, bundle, key, current_pins, root):
    value = load(path) if path.exists() else None
    if value is None:
        return {
            "schema": "omc-rebalance-workload-operation/1",
            "key": key,
            "bundle_digest": bundle["bundle_digest"],
            "owner_source_pins": current_pins,
            "owner_repository": str(root),
            "job_id": None,
            "state": "SUBMIT_INTENT",
        }
    require(value.get("schema") == "omc-rebalance-workload-operation/1", "Unknown workload operation")
    require(value.get("key") == key and value.get("bundle_digest") == bundle["bundle_digest"],
            "Operation key/context conflict")
    require(value.get("owner_repository") == str(root), "Different shared broker owner")
    require(value.get("owner_source_pins") == current_pins,
            "Owner code/policy changed; inspect the existing owner job")
    return value


def _input_pin(bundle):
    """Recheck the exact corpus just before it becomes an owner input."""
    source = bundle["input"]
    raw = read_bytes(source["path"])
    require(len(raw) == source["size_bytes"] and hashlib.sha256(raw).hexdigest() == source["sha256"],
            "Pinned workload input changed")


def _job_matches_bundle(job, bundle):
    require(isinstance(job, dict), "Owner job result is invalid")
    spec, source = job.get("spec"), bundle["input"]
    remote = bundle["template"] == REMOTE_TEMPLATE
    require(isinstance(spec, dict) and spec.get("template") == bundle["template"] and
            (remote or spec.get("data_mode") == bundle["data_mode"]), "Owner job template/data mode mismatch")
    actual = spec.get("input")
    require(isinstance(actual, dict) and all(actual.get(key) == source[key] for key in ("path", "sha256", "size_bytes")),
            "Owner job input pin mismatch")
    if remote:
        require(isinstance(actual.get("input_inline"), str) and actual["input_inline"].encode("utf-8") == read_bytes(source["path"]),
                "Owner inline corpus differs from pinned input")
    require(isinstance(spec.get("code_sha256"), str) and spec["code_sha256"] and
            (remote or isinstance(spec.get("module_sha256"), dict) and spec["module_sha256"]),
            "Owner job code/module pins missing")


def corpus_owner_call(root, *args):
    # Native job snapshots repeat the bounded inline corpus in spec/run/receipt.
    return owner_call(root, *args, max_output_bytes=8*1024**2)


def _timed_owner_call(call, clock_ns):
    """Wrap owner calls in bounded coordinator-side observation only.

    The values describe this OMC process waiting for an owner command.  They
    are deliberately not a queue, network, capacity, or worker-runtime claim.
    """
    measurements = {}

    def sample_clock():
        try:
            value = clock_ns()
        except Exception:
            return None
        return value if type(value) is int else None

    def invoke(root, *args):
        command = args[0] if args and isinstance(args[0], str) else "unknown"
        item = measurements.setdefault(command, {"count": 0, "elapsed_ns": 0, "errors": 0})
        item["count"] += 1
        started = sample_clock()
        try:
            return call(root, *args)
        except BaseException:
            item["errors"] += 1
            raise
        finally:
            finished = sample_clock()
            # A clock failure or rollback makes this command's accumulated
            # observation unavailable.  It must not be converted to zero or
            # made available again by a later successful command.
            if (item["elapsed_ns"] is None or started is None or finished is None or
                    finished < started):
                item["elapsed_ns"] = None
            else:
                item["elapsed_ns"] += finished - started

    return invoke, measurements


def run(root, operation_path, bundle, key, call=corpus_owner_call, clock_ns=time.monotonic_ns):
    """Make one bounded lifecycle pass, preserving the same job after uncertainty."""
    def sample_clock():
        try:
            value = clock_ns()
        except Exception:
            return None
        return value if type(value) is int else None

    started = sample_clock()
    validate_bundle(bundle)
    require(re.fullmatch(r"[a-z0-9][a-z0-9-]{0,62}", key) is not None, "Invalid operation key")
    root = Path(root).resolve()
    require(root.is_absolute() and root.is_dir(), "Direct shared owner checkout required")
    operation_path = _operation(operation_path)
    verify_shared_owner(root)
    call, coordinator_calls = _timed_owner_call(call, clock_ns)
    with locked(operation_path):
        current_pins = owner_pins(root)
        intent = _intent(operation_path, bundle, key, current_pins, root)
        if intent["job_id"] is None:
            # The input is prepared by OMC's approved shared-storage writer.
            # Submit its pinned path directly; never copy it into a private
            # broker directory or substitute a second ledger.
            # Persist before any mutating call.  A lost submit reply therefore
            # resumes the owner's idempotency key instead of accepting another
            # OMC context at this operation path.
            atomic(operation_path, intent)
            _input_pin(bundle)
            require(owner_pins(root) == current_pins, "Owner code/policy changed before submit")
            options = ["--template", bundle["template"]]
            if bundle["template"] == TEMPLATE:
                options += ["--data-mode", bundle["data_mode"]]
            job = call(root, "submit", "--input", bundle["input"]["path"], "--key", "omc-workload:" + key, *options)
            require(isinstance(job, dict) and isinstance(job.get("job_id"), str), "Owner submit result is invalid")
            _job_matches_bundle(job, bundle)
            intent.update(job_id=job["job_id"], state=job.get("state", "UNKNOWN"))
            atomic(operation_path, intent)
        else:
            job = call(root, "show", intent["job_id"])
        require(isinstance(job, dict) and job.get("job_id") == intent["job_id"], "Owner job identity mismatch")
        _job_matches_bundle(job, bundle)
        if job.get("state") == "QUEUED":
            try:
                require(owner_pins(root) == current_pins, "Owner code/policy changed before dispatch")
                job = call(root, "dispatch", job["job_id"], "--expected-revision", str(job["revision"]))
            except (Refused, subprocess.TimeoutExpired, OSError) as error:
                # Dispatch may have persisted START_INTENT before its response
                # disappeared.  Read the original job; never resubmit.
                job = call(root, "show", intent["job_id"])
                intent["dispatch_message"] = str(error)[:1500]
        elif job.get("state") not in TERMINAL:
            job = call(root, "reconcile", job["job_id"])
        require(isinstance(job, dict) and job.get("job_id") == intent["job_id"], "Owner job identity mismatch")
        _job_matches_bundle(job, bundle)
        require(owner_pins(root) == current_pins,
                "Owner implementation changed during execution; inspect the existing owner job")
        intent.update(state=job.get("state", "UNKNOWN"), reservation_id=job.get("reservation_id"),
                      run_id=job.get("run_id"), reservation_active=job.get("reservation_active"))
        atomic(operation_path, intent)
        state = job.get("state")
        return {
            "schema": "omc-rebalance-workload-pass/1",
            "operation": intent,
            "job": job,
            "controller_pass_elapsed_ms": (
                (finished - started) / 1_000_000
                if (started is not None and (finished := sample_clock()) is not None and finished >= started)
                else None
            ),
            "coordinator_calls": coordinator_calls,
            "placement_executed": False,
            "next_action": "CONSUME" if state == "SUCCEEDED" else
                           ("INSPECT_FAILURE" if state in TERMINAL else "RECONCILE_SAME_JOB"),
            "reservation_scope": "REGISTERED_CPU_CORPUS_AUDIT_ONLY",
        }


def consume(bundle, job, owner_root, call=corpus_owner_call, clock_ns=time.monotonic_ns):
    """Return independently checked owner evidence without authorizing placement."""
    validate_bundle(bundle)
    root = Path(owner_root).resolve()
    verify_shared_owner(root)
    require(isinstance(job, dict) and isinstance(job.get("job_id"), str), "Owner job identity required")
    call, coordinator_calls = _timed_owner_call(call, clock_ns)
    live = call(root, "show", job["job_id"])
    require(live == job, "Owner job changed or supplied snapshot is untrusted")
    _job_matches_bundle(live, bundle)
    value = consume_evidence(bundle, live, root)
    return {
        "schema": "omc-rebalance-workload-consume/1",
        "status": "VERIFIED",
        "evidence": value,
        "job_id": live.get("job_id"),
        "run_id": live.get("run_id"),
        "reservation_id": live.get("reservation_id"),
        "coordinator_calls": coordinator_calls,
        "placement_executed": False,
        "allocation_scope": "Registered CPU corpus audit; no generic capacity or placement lease",
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    run_parser = commands.add_parser("run")
    for name in ("owner", "operation", "bundle", "key"):
        run_parser.add_argument("--" + name, required=True)
    run_parser.add_argument("--out")
    consume_parser = commands.add_parser("consume")
    for name in ("owner", "bundle", "job"):
        consume_parser.add_argument("--" + name, required=True)
    consume_parser.add_argument("--out")
    args = parser.parse_args(argv)
    try:
        result = (run(args.owner, args.operation, load(args.bundle), args.key) if args.command == "run" else
                  consume(load(args.bundle), load(args.job), args.owner))
        if args.out:
            atomic(args.out, result)
        else:
            print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))
        return 0
    except (Refused, OSError, KeyError, TypeError, ValueError, subprocess.TimeoutExpired) as error:
        print(json.dumps({"status": "BLOCKED", "reason": str(error)}, ensure_ascii=False))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
