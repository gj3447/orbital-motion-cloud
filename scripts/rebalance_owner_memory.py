#!/usr/bin/env python3
"""Import one released Dashboard CPU-corpus job as RAM peak evidence.

The Dashboard remains the admission and execution authority.  This module first
uses the existing OMC corpus verifier, then reads retained systemd unit
properties for that exact terminated unit.  It does not submit work, create a
lease, or turn a worker-side sampled ``memory.current`` into a peak.
"""
from __future__ import annotations

import copy
import hashlib
from pathlib import Path
import re
import subprocess
import time

try:
    from .placement import Refused, digest, load, atomic, require
    from . import rebalance_memory as memory
    from . import rebalance_workload as workload
    from . import rebalance_workload_evidence as evidence
    from . import rebalance as planner
except ImportError:
    from placement import Refused, digest, load, atomic, require
    import rebalance_memory as memory
    import rebalance_workload as workload
    import rebalance_workload_evidence as evidence
    import rebalance as planner


SCHEMA = "omc-owner-memory-import/1"
USAGE_SCHEMA = "resource-run-usage/1"
USAGE_SCOPE = "SYSTEMD_UNIT_LIFETIME"
USAGE_SOURCE = "SYSTEMD_POST_TERMINATION"
OBSERVER = "OMC_READ_ONLY_SYSTEMD_OWNER_UNIT"
_UNIT = re.compile(r"resource-runner-[A-Za-z0-9_.@-]+\.service")
_DECIMAL = re.compile(r"(?:0|[1-9][0-9]{0,18})")
_MAX = 2 ** 63 - 2                 # UINT64_MAX is an unavailable sentinel.


def _text(value, name, maximum=512):
    require(type(value) is str and 1 <= len(value) <= maximum, name + " required")
    return value


def _raw_sha(value, name):
    require(type(value) is str and re.fullmatch(r"[0-9a-f]{64}", value) is not None,
            name + " must be SHA-256 hex")
    return value


def _source_digest(value, name):
    require(type(value) is str and re.fullmatch(r"sha256:[0-9a-f]{64}", value) is not None,
            name + " must be sha256 digest")
    return value


def _decimal(value, name):
    require(type(value) is str and _DECIMAL.fullmatch(value) is not None, name + " unavailable")
    number = int(value)
    require(number <= _MAX, name + " unavailable")
    return number


def _find(registry, workload_uid, profile_uid):
    require(type(registry) is dict and registry.get("schema") == "omc-rebalance-registry/1", "registry schema")
    works = [item for item in registry.get("workloads", []) if isinstance(item, dict) and item.get("uid") == workload_uid]
    require(len(works) == 1, "registered workload required")
    work = works[0]
    profiles = [item for item in work.get("profiles", []) if isinstance(item, dict) and item.get("profile_uid") == profile_uid]
    require(len(profiles) == 1, "registered profile required")
    return work, profiles[0]


def _owner_material(root, verified):
    """Return compact pins over every owner byte relevant to this observation."""
    all_pins = workload.owner_pins(root)
    require(isinstance(all_pins, dict) and all(isinstance(v, str) and re.fullmatch(r"[0-9a-f]{64}", v) for v in all_pins.values()),
            "owner source pins unavailable")
    return digest({
        "owner_all": {key: "sha256:" + value for key, value in sorted(all_pins.items())},
        "code": "sha256:" + _raw_sha(verified["code_sha256"], "owner code"),
        "modules": {key: "sha256:" + _raw_sha(value, "owner module")
                    for key, value in sorted(verified["module_sha256"].items())},
        "policy": "sha256:" + _raw_sha(verified["policy_sha256"], "owner policy"),
        "input": "sha256:" + _raw_sha(verified["input"]["sha256"], "owner input"),
    })


def bind_profile(registry, workload_uid, profile_uid, bundle, owner_root):
    """Freeze the one registered CPU/RAM profile eligible for an import.

    ``memory_source_pins.owner_contract`` is deliberately supplied by the
    registry owner.  It binds profile identity to the Dashboard implementation,
    policy at bind time.  The exact corpus bundle has its own source pin; both
    are rechecked before a row can be recorded.
    """
    evidence.validate_bundle(bundle)
    require(bundle["template"] == evidence.TEMPLATE, "only local registered CPU corpus imports")
    require(registry.get("semantic_context_digest") == bundle.get("semantic_context_digest"),
            "registry/bundle semantic context mismatch")
    work, profile = _find(registry, workload_uid, profile_uid)
    require(bundle["workload_uid"] == workload_uid, "bundle/workload mismatch")
    require(profile.get("host_uid") == "host:dev-01" and profile.get("gpu_uuid") is None,
            "only CPU-only dev-01 profile imports")
    require(type(work.get("cpu_millicores")) is int and work["cpu_millicores"] > 0, "registered CPU requirement")
    require(type(profile.get("owner_profile_uid")) is str and profile["owner_profile_uid"], "owner profile identity required")
    require(type(profile.get("owner_cpu_quota_percent")) is int and 1 <= profile["owner_cpu_quota_percent"] <= 100,
            "owner CPU quota registration required")
    require(work["cpu_millicores"] == profile["owner_cpu_quota_percent"] * 10,
            "registered CPU requirement must match fixed owner quota")
    requirement, estimates = planner.memory_requirement(registry, work, profile)
    require(requirement.get("status") == "CONFIGURED" and len(requirement.get("domains", [])) == 1 and
            len(estimates) == 1, "one configured RAM domain required")
    item, estimate = requirement["domains"][0], estimates[0]
    require(item["domain"]["kind"] == "RAM", "CPU corpus must use discrete RAM domain")
    source_pins = item["identity"]["source_pins"]
    require(source_pins.get("workload_bundle") == bundle["bundle_digest"],
            "memory source pins lack exact workload bundle")
    require("owner_contract" in source_pins, "memory source pins lack owner contract")
    root = Path(owner_root).resolve()
    require(root.is_absolute() and root.is_dir() and not root.is_symlink(), "owner root required")
    # This is a bind-time declaration.  It cannot itself become a sample.
    owner_all = workload.owner_pins(root)
    binding = {
        "schema": "omc-owner-memory-binding/1", "workload_uid": workload_uid,
        "profile_uid": profile_uid, "owner_profile_uid": profile["owner_profile_uid"],
        "owner_cpu_quota_percent": profile["owner_cpu_quota_percent"],
        "bundle_digest": bundle["bundle_digest"], "owner_source_pins": digest({key: "sha256:" + value for key, value in sorted(owner_all.items())}),
        "identity": copy.deepcopy(item["identity"]), "domain": copy.deepcopy(item["domain"]),
        "owner_minimum_bytes": item["owner_minimum_bytes"],
    }
    require(source_pins["owner_contract"] == binding["owner_source_pins"],
            "profile owner-contract pin differs from current owner sources")
    binding["binding_digest"] = digest(binding)
    return binding


def _parse_show(raw):
    require(type(raw) is str and len(raw.encode()) <= 16384, "systemd output bound")
    result = {}
    for line in raw.splitlines():
        key, separator, value = line.partition("=")
        require(separator and key and key not in result, "malformed systemd property")
        result[key] = value
    required = {"Id", "Description", "InvocationID", "ActiveState", "SubState", "Result", "ExecMainCode", "ExecMainStatus", "ControlGroup", "MemoryPeak", "CPUUsageNSec"}
    require(set(result) == required, "incomplete systemd property readback")
    return result


def observe_usage(job, *, command=subprocess.run, boot_reader=None, now=time.time):
    """Read retained post-termination unit counters for one already-verified job."""
    runner = job.get("runner") if isinstance(job, dict) else None
    require(isinstance(runner, dict), "runner required")
    unit = runner.get("unit")
    run_id, invocation, boot = runner.get("run_id"), runner.get("invocation_id"), runner.get("boot_id")
    spec_hash = runner.get("spec_sha256")
    require(type(unit) is str and _UNIT.fullmatch(unit) is not None, "unexpected runner unit")
    for value, name in ((run_id, "run id"), (invocation, "invocation"), (boot, "boot"), (spec_hash, "spec hash")):
        _text(value, name)
    if boot_reader is None:
        boot_reader = lambda: Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    require(boot_reader() == boot, "owner boot changed")
    argv = ["systemctl", "--user", "show", unit, "--property=Id", "--property=Description", "--property=InvocationID",
            "--property=ActiveState", "--property=SubState", "--property=Result", "--property=ExecMainCode",
            "--property=ExecMainStatus", "--property=ControlGroup", "--property=MemoryPeak", "--property=CPUUsageNSec"]
    completed = command(argv, capture_output=True, text=True, timeout=5, check=False)
    require(getattr(completed, "returncode", None) == 0, "systemd unit readback failed")
    values = _parse_show(getattr(completed, "stdout", ""))
    require(values["Id"] == unit and values["InvocationID"] == invocation, "systemd unit identity mismatch")
    require(values["Description"] == "resource-runner:" + run_id + ":" + spec_hash, "systemd description mismatch")
    require(values["Result"] == "success" and values["ExecMainCode"] == "1" and values["ExecMainStatus"] == "0",
            "systemd execution was not successful")
    require(values["SubState"] == "exited" or (values["ActiveState"] == "inactive" and values["ControlGroup"] == ""),
            "systemd unit not terminal")
    # Recheck after the external read.  A host reboot during the read makes
    # retained counters ambiguous even when their old InvocationID remains.
    require(boot_reader() == boot, "owner boot changed during systemd observation")
    observed = now()
    require(type(observed) in (int, float), "usage observation time")
    return {"schema": USAGE_SCHEMA, "status": "OBSERVED", "scope": USAGE_SCOPE, "source": USAGE_SOURCE,
            "observer": OBSERVER, "run_id": run_id, "invocation_id": invocation, "boot_id": boot, "unit": unit,
            "memory_peak_bytes": _decimal(values["MemoryPeak"], "MemoryPeak"),
            "cpu_usage_ns": _decimal(values["CPUUsageNSec"], "CPUUsageNSec"), "observed_at": str(observed),
            "readback_sha256": "sha256:" + hashlib.sha256(raw := getattr(completed, "stdout", "").encode()).hexdigest()}


def _usage_proof(usage):
    """Keep a retry timestamp out of the immutable execution-proof digest."""
    return {key: value for key, value in usage.items() if key != "observed_at"}


def _zero_events(receipt):
    raw = receipt.get("memory_events") if isinstance(receipt, dict) else None
    require(type(raw) is str and len(raw) <= 4096, "worker memory events required")
    rows = {}
    for line in raw.splitlines():
        key, value = line.split(" ", 1) if line.count(" ") == 1 else (None, None)
        require(key and value and key not in rows and _DECIMAL.fullmatch(value), "invalid worker memory events")
        rows[key] = int(value)
    require(rows.get("oom") == 0 and rows.get("oom_kill") == 0, "worker reports OOM")


def import_result(history, registry, binding, bundle, job, owner_root, *, owner_call=workload.corpus_owner_call,
                  command=subprocess.run, boot_reader=None, now=time.time):
    """Return a new memory history only for an independently verified peak."""
    memory.validate_history(history)
    require(type(binding) is dict and binding.get("schema") == "omc-owner-memory-binding/1", "memory binding schema")
    require(binding.get("binding_digest") == digest({key: value for key, value in binding.items() if key != "binding_digest"}),
            "memory binding digest")
    expected = bind_profile(registry, binding.get("workload_uid"), binding.get("profile_uid"), bundle, owner_root)
    require(binding == expected, "memory binding changed")
    verified_wrapper = workload.consume(bundle, job, owner_root, call=owner_call)
    require(verified_wrapper.get("status") == "VERIFIED" and verified_wrapper.get("placement_executed") is False,
            "owner workload evidence required")
    verified = verified_wrapper.get("evidence")
    require(isinstance(verified, dict) and verified.get("schema") == "omc-rebalance-workload-evidence/1", "native evidence required")
    require(verified.get("workload_uid") == binding["workload_uid"] and verified.get("template") == evidence.TEMPLATE,
            "workload/template mismatch")
    require(verified.get("limits", {}).get("cpu_quota_percent") == binding["owner_cpu_quota_percent"], "owner CPU quota mismatch")
    allocation = verified.get("allocation", {})
    require(allocation.get("profile_uid") == binding["owner_profile_uid"], "owner profile mismatch")
    require(all(type(row) is dict and row.get("requested_memory_bytes", -1) >= binding["owner_minimum_bytes"]
                for row in allocation.get("domains", [])), "owner allocation below registered RAM minimum")
    require(verified.get("limits", {}).get("memory_max_bytes", -1) >= binding["owner_minimum_bytes"],
            "owner memory limit below registered RAM minimum")
    require(binding["owner_source_pins"] == digest({key: "sha256:" + value for key, value in sorted(workload.owner_pins(owner_root).items())}),
            "owner source pins changed")
    material = _owner_material(owner_root, verified)
    usage = observe_usage(job, command=command, boot_reader=boot_reader, now=now)
    require(usage["run_id"] == verified["run_id"] and usage["invocation_id"] == job["runner"]["invocation_id"] and
            usage["boot_id"] == verified["boot_id"], "usage/evidence identity mismatch")
    require(0 < usage["memory_peak_bytes"] <= verified["limits"]["memory_max_bytes"],
            "systemd RAM peak exceeds acknowledged owner limit")
    require(binding["owner_source_pins"] == digest({key: "sha256:" + value for key, value in sorted(workload.owner_pins(owner_root).items())}),
            "owner source pins changed during systemd observation")
    _zero_events(job["runner"].get("receipt"))
    outcome = {"schema": memory.OUTCOME_SCHEMA, "outcome_id": verified["job_id"] + ":" + verified["run_id"] + ":ram",
               "verified": True, "evidence_digest": digest({"workload": verified, "usage": _usage_proof(usage),
                                                               "owner_evidence_pins": material}),
               "identity": copy.deepcopy(binding["identity"]), "domain": copy.deepcopy(binding["domain"]),
               "completion": "COMPLETE", "peak": {"kind": "PEAK", "bytes": usage["memory_peak_bytes"],
               "source": "OWNER_CGROUP_MEMORY_PEAK"}}
    updated = memory.record(history, outcome)
    return {"schema": SCHEMA, "status": "VERIFIED", "usage": usage, "outcome": outcome,
            "history": updated, "placement_executed": False,
            "cpu_usage_ns": usage["cpu_usage_ns"],
            "source_pins": {"owner_all": binding["owner_source_pins"],
                            "code": "sha256:" + verified["code_sha256"],
                            "modules": {key: "sha256:" + value for key, value in sorted(verified["module_sha256"].items())},
                            "policy": "sha256:" + verified["policy_sha256"],
                            "input": "sha256:" + verified["input"]["sha256"],
                            "owner_evidence": material},
            "oom_scope": "WORKER_PRE_TERMINATION_INDICATOR_ONLY"}


def main(argv=None):
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--history", required=True)
    parser.add_argument("--registry", required=True)
    parser.add_argument("--binding", required=True)
    parser.add_argument("--bundle", required=True)
    parser.add_argument("--job", required=True)
    parser.add_argument("--owner", required=True)
    parser.add_argument("--out-history", required=True)
    args = parser.parse_args(argv)
    try:
        result = import_result(load(args.history), load(args.registry), load(args.binding), load(args.bundle), load(args.job), args.owner)
        atomic(args.out_history, result["history"])
        print(json.dumps({"status": result["status"], "rows": len(result["history"]["rows"])}, sort_keys=True))
        return 0
    except (Refused, OSError, ValueError, TypeError, subprocess.TimeoutExpired) as error:
        print(json.dumps({"status": "BLOCKED", "reason": str(error)}, sort_keys=True))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
