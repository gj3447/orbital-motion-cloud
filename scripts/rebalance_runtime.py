#!/usr/bin/env python3
"""Durable, canary-only owner lifecycle for an OMC rebalance plan.

This module deliberately does not start, stop, or migrate arbitrary services.
It can invoke only a registered, content-pinned owner adapter for a registered
canary workload.  The planner owns feasibility; this layer repeats that check
against fresh observations, then fences and journals an idempotent owner
lifecycle: observe, reserve, stage, verify, commit, rollback.
"""
import argparse
import copy
import fcntl
import hashlib
import json
import math
import os
from pathlib import Path
import re
import stat
import subprocess
import time
import uuid

try:
    from .placement import Refused, atomic, canonical, command, digest, load, require
except ImportError:
    from placement import Refused, atomic, canonical, command, digest, load, require

JSON_LIMIT = 2 * 1024 * 1024
PHASES = ("observe", "reserve", "stage", "verify", "commit")
RESULT_SCHEMA = "omc-rebalance-owner-result/1"


def implementation_digest():
    return "sha256:" + hashlib.sha256(Path(__file__).read_bytes()).hexdigest()


def file_digest(path):
    p = Path(path)
    require(p.is_file() and not p.is_symlink(), "Adapter must be a regular file")
    require(p.stat().st_size <= JSON_LIMIT, "Adapter exceeds review pin budget")
    return hashlib.sha256(p.read_bytes()).hexdigest()


def config_for(config, host_uid):
    require(config.get("schema") == "omc-rebalance-runtime-config/1", "Unknown runtime config")
    adapters = config.get("adapters")
    require(isinstance(adapters, dict) and host_uid in adapters, "No registered owner adapter for target host")
    adapter = adapters[host_uid]
    require(set(adapter) <= {"uid", "executable", "sha256", "timeout_seconds", "fencing"}, "Unknown owner adapter fields")
    require(isinstance(adapter.get("uid"), str) and adapter["uid"], "Missing adapter UID")
    executable = Path(adapter.get("executable", ""))
    require(executable.is_absolute() and executable.exists() and not executable.is_symlink(), "Unregistered adapter executable")
    require(stat.S_ISREG(executable.stat().st_mode), "Adapter executable is not a regular file")
    require(re.fullmatch("[a-f0-9]{64}", str(adapter.get("sha256", ""))) is not None, "Invalid adapter pin")
    require(file_digest(executable) == adapter["sha256"], "Owner adapter bytes changed")
    require(adapter.get("fencing") == "MONOTONIC_ENFORCED", "Owner adapter must enforce monotonic fences")
    timeout = adapter.get("timeout_seconds", 20)
    require(type(timeout) is int and 1 <= timeout <= 60, "Invalid adapter timeout")
    return {**adapter, "executable": str(executable), "timeout_seconds": timeout}


def locked(state_path):
    state_path = Path(state_path)
    require(state_path.is_absolute(), "State path must be absolute")
    state_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    require(state_path.parent.resolve() == state_path.parent and not state_path.parent.is_symlink(),
            "State parent must be a direct non-symlink local directory")
    mount = command(["findmnt", "-J", "-T", str(state_path.parent), "-o", "FSTYPE"])
    rows = mount.get("filesystems", [])
    require(len(rows) == 1 and rows[0].get("fstype") in ("ext4", "xfs", "btrfs", "tmpfs"),
            "Runtime lock/CAS requires local filesystem")
    lock_path = state_path.with_suffix(state_path.suffix + ".lock")
    stream = lock_path.open("a")
    try:
        fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BaseException:
        stream.close()
        raise
    return stream


def feedback_binding_path(state_path):
    # Fence/journal storage already belongs to this directory, so bind the
    # directory rather than allowing another state filename to bypass it.
    return Path(state_path).parent / "feedback-binding.json"


class _FeedbackSession:
    """Private capability held only while the combined feedback lock is open."""
    def __init__(self, path, state_path, stream):
        self.path, self.state_path, self.stream = path, state_path, stream


def bind_feedback(state_path, feedback_path):
    """Pin one feedback store to this runtime journal (both locks held)."""
    expected = {"schema": "omc-runtime-feedback-binding/1", "runtime_state": str(state_path),
                "feedback_state": str(feedback_path)}
    path = feedback_binding_path(state_path)
    if path.exists() or path.is_symlink():
        require(load(path) == expected, "Runtime feedback binding changed")
    else:
        persist(path, expected)


def require_feedback_session(state_path, session):
    path = feedback_binding_path(state_path)
    if not path.exists() and not path.is_symlink():
        require(session is None, "Missing runtime feedback binding")
        return
    binding = load(path)
    require(isinstance(binding, dict) and set(binding) == {"schema", "runtime_state", "feedback_state"} and
            binding.get("schema") == "omc-runtime-feedback-binding/1" and
            binding.get("runtime_state") == str(state_path), "Runtime feedback binding changed")
    require(isinstance(session, _FeedbackSession) and not session.stream.closed and
            session.state_path == state_path and binding["feedback_state"] == str(session.path),
            "Runtime requires its bound feedback workflow")


def validate_state(state):
    require(isinstance(state, dict), "Rebalance state must be an object")
    require(state.get("schema") == "omc-rebalance-state/1", "Unknown rebalance state")
    require(type(state.get("generation")) is int and state["generation"] >= 0, "Invalid state generation")
    require(isinstance(state.get("placements"), dict), "State placements must be a map")
    context = state.get("semantic_context")
    require(isinstance(context, dict) and set(context) == {"usl_graph", "hswm_read_set"}, "Missing immutable semantic context")
    require(isinstance(state.get("last_moved_at", {}), dict), "Invalid cooldown history")


def validate_plan_shape(plan, state, operation, now, registry, observations, history, committed_replay=False):
    require(plan.get("schema") == "omc-rebalance-plan/1" and plan.get("status") == "READY", "Plan is not executable")
    value = {key: value for key, value in plan.items() if key != "plan_digest"}
    require(plan.get("plan_digest") == digest(value), "Plan digest mismatch")
    require(plan.get("state_digest") == digest(state), "Stale rebalance state")
    require(plan.get("semantic_context_digest") == digest(state["semantic_context"]), "Semantic context changed")
    require(plan.get("registry_digest") == digest(registry), "Registry changed")
    require(plan.get("history_digest") == digest(history), "Learning history changed")
    predictions = plan.get("metrics", {}).get("memory_predictions")
    if predictions is not None or "memory_history_digest" in plan:
        try:
            from .rebalance_memory import empty_history, validate_history
        except ImportError:
            from rebalance_memory import empty_history, validate_history
        memory_history = registry.get("memory_history", empty_history())
        validate_history(memory_history)
        require(plan.get("memory_history_digest") == digest(memory_history), "Memory learning history changed")
    require(plan.get("observation_digests") == {uid: digest(observations[uid]) for uid in observations}, "Observation bytes changed")
    require(plan.get("boot_ids") == {uid: observations[uid].get("boot_id") for uid in observations}, "Observation boot IDs changed")
    require(type(plan.get("expires_at_epoch")) in (int, float) and
            (committed_replay or now <= plan["expires_at_epoch"]), "Plan expired")
    require(re.fullmatch("[a-z0-9][a-z0-9-]{0,62}", operation) is not None, "Invalid operation key")
    moves = plan.get("moves")
    require(isinstance(moves, list) and len(moves) == 1, "Runtime executes one fenced canary move per operation")
    move = moves[0]
    require(set(move) == {"workload_uid", "source", "target"}, "Invalid move shape")
    uid = move["workload_uid"]
    require(isinstance(uid, str) and uid in state["placements"], "Move references unknown workload")
    require(state["placements"][uid] == move["source"], "Source placement changed")
    require(plan.get("placements", {}).get(uid) == move["target"], "Move and planned placement differ")
    for other, placement in state["placements"].items():
        if other != uid:
            require(plan.get("placements", {}).get(other) == placement, "Plan changes an unselected workload")
    return move


def revalidate_plan(registry, state, observations, history, plan, now):
    """Recompute benefit and hysteresis from fresh pinned inputs.

    A plan carries only registered slot IDs.  It is rebuilt as a bounded
    proposal so the planner independently verifies capacity, topology, baseline
    objective, gain threshold, cooldown and learned prediction inputs.
    """
    try:
        from .rebalance import implementation_digest as planner_digest, make_plan
    except ImportError:
        from rebalance import implementation_digest as planner_digest, make_plan
    require(plan.get("implementation_digest") == planner_digest(), "Planner implementation changed")
    proposal = {"schema": "omc-rebalance-proposal/1", "state_digest": digest(state),
                "registry_digest": digest(registry), "semantic_context_digest": digest(state["semantic_context"]),
                "placements": plan["placements"]}
    fresh = make_plan(registry, state, observations, history, proposal, now)
    require(fresh["status"] == "READY", "Fresh planner retained baseline")
    for key in ("placements", "moves", "baseline_objective_ms", "gain_ms", "registry_digest", "state_digest",
                "semantic_context_digest", "history_digest", "memory_history_digest", "observation_digests", "boot_ids", "implementation_digest"):
        require(plan.get(key) == fresh.get(key), "Forged or stale plan field: " + key)
    require(digest(plan.get("metrics")) == digest(fresh.get("metrics")), "Forged plan metrics")
    return fresh


def owner_request(plan, operation, fence, phase, move, adapter):
    """A fixed request envelope; the owner never receives an AI command or path."""
    request = {
        "schema": "omc-rebalance-owner-request/1",
        "operation": operation,
        "fence": fence,
        "phase": phase,
        "idempotency_key": operation + ":" + phase,
        "plan_digest": plan["plan_digest"],
        "adapter_uid": adapter["uid"],
        "workload_uid": move["workload_uid"],
        "source": move["source"],
        "target": move["target"],
    }
    metrics = plan.get("metrics", {})
    require(isinstance(metrics, dict), "Invalid plan metrics")
    disk = metrics.get("disk", {}).get("requirements", {}).get(move["workload_uid"])
    if disk is not None:
        request["disk_requirement"] = copy.deepcopy(disk)
    predictions = metrics.get("memory_predictions", {})
    require(isinstance(predictions, dict), "Invalid memory predictions")
    prediction = predictions.get(move["workload_uid"])
    if prediction is not None:
        require(isinstance(prediction, dict), "Invalid configured memory prediction")
    if prediction is not None and prediction.get("status") == "CONFIGURED":
        require(set(prediction) == {"host_memory_bytes", "gpu_memory_bytes", "status", "domains"},
                "Invalid configured memory prediction")
        require(type(prediction["host_memory_bytes"]) is int and prediction["host_memory_bytes"] >= 0,
                "Invalid host memory requirement")
        require(type(prediction["gpu_memory_bytes"]) is int and prediction["gpu_memory_bytes"] >= 0,
                "Invalid GPU memory requirement")
        require(isinstance(prediction["domains"], list) and prediction["domains"], "Configured memory domains required")
        # The owner receives the same domain identities the planner admitted;
        # no runtime-side reinterpretation can weaken a learned requirement.
        request["memory_requirement"] = {key: copy.deepcopy(prediction[key])
                                         for key in ("host_memory_bytes", "gpu_memory_bytes", "domains")}
    return request


def call_owner(adapter, request_path, request):
    # Executable and arguments are fixed here.  The request is our generated
    # durable file, never a graph/LLM supplied command line.
    result = subprocess.run([adapter["executable"], request["phase"], "--request", str(request_path)],
                            capture_output=True, timeout=adapter["timeout_seconds"])
    require(len(result.stdout) <= JSON_LIMIT and len(result.stderr) <= JSON_LIMIT, "Owner adapter output exceeds budget")
    require(result.returncode == 0, "Owner adapter failed: " + result.stderr.decode(errors="replace")[:500])
    try:
        answer = json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        raise Refused("Owner adapter returned invalid JSON") from exc
    return validate_owner_receipt(request, answer)


def validate_owner_receipt(request, answer):
    """Recheck the full identity on disk replay as well as live owner replies."""
    expected = {"schema": RESULT_SCHEMA, "operation": request["operation"], "fence": request["fence"],
                "phase": request["phase"], "idempotency_key": request["idempotency_key"],
                "plan_digest": request["plan_digest"], "adapter_uid": request["adapter_uid"],
                "workload_uid": request["workload_uid"], "target": request["target"], "status": "OK"}
    require(isinstance(answer, dict) and all(answer.get(key) == value for key, value in expected.items()), "Owner adapter receipt mismatch")
    disk = request.get("disk_requirement")
    if disk is not None and request["phase"] == "observe":
        require(type(answer.get("disk_reservation_protocol")) is int and answer["disk_reservation_protocol"] == 1,
                "Owner does not support disk-bound placement")
    if disk is not None and request["phase"] == "reserve":
        claim = answer.get("disk_reservation")
        require(isinstance(claim, dict) and claim.get("pool_uid") == disk["pool_uid"] and
                type(claim.get("growth_bytes")) is int and claim["growth_bytes"] >= disk["growth_bytes"] and
                isinstance(claim.get("reservation_id"), str) and bool(claim["reservation_id"]),
                "Missing or insufficient owner disk reservation")
        require(claim.get("source_writes_fenced") is True,
                "Owner did not fence the source writer before destination staging")
    if request["phase"] == "rollback":
        require(answer.get("state") in {"ROLLED_BACK", "CANCELLED", "FAILED", "TIMED_OUT"} and
                answer.get("reservation_active") is False, "Owner rollback lacks terminal reservation release proof")
    if request["phase"] == "commit":
        require(answer.get("state") == "SUCCEEDED" and answer.get("reservation_active") is False,
                "Owner commit lacks terminal reservation release proof")
    return answer


def verified_measurements(receipt, workload_uid):
    """Accept only an explicit owner measurement; never lifecycle wall time."""
    rows = receipt.get("measurements")
    require(isinstance(rows, list) and rows, "Owner commit lacks measured canary result")
    selected = []
    for row in rows:
        require(isinstance(row, dict) and set(row) == {"workload_uid", "duration_ms", "verified"}, "Invalid owner measurement")
        require(row["workload_uid"] == workload_uid and row["verified"] is True, "Owner measurement is not verified for workload")
        require(type(row["duration_ms"]) in (int, float) and 0 < row["duration_ms"] < 10**12, "Invalid measured duration")
        selected.append({"workload_uid": row["workload_uid"], "duration_ms": row["duration_ms"], "verified": True})
    return selected


def verify_memory_reservation(request, receipt):
    """Require an owner lease for every configured planner memory requirement."""
    required = request.get("memory_requirement")
    if required is None:
        return None
    acknowledgement = receipt.get("memory_reservation")
    require(isinstance(acknowledgement, dict) and set(acknowledgement) ==
            {"reservation_id", "host_memory_bytes", "gpu_memory_bytes", "domains"},
            "Owner reserve receipt lacks bound memory reservation")
    require(isinstance(acknowledgement["reservation_id"], str) and acknowledgement["reservation_id"],
            "Owner memory reservation identifier required")
    for key in ("host_memory_bytes", "gpu_memory_bytes"):
        require(type(acknowledgement[key]) is int and acknowledgement[key] >= required[key],
                "Owner memory reservation below requested bytes")
    require(acknowledgement["domains"] == required["domains"], "Owner memory reservation domains differ")
    return copy.deepcopy(acknowledgement)


def verified_memory_peaks(receipt, plan, workload_uid, reservation=None):
    """Validate optional complete-interval peak receipts before the state CAS."""
    rows = receipt.get("memory_peaks", [])
    require(isinstance(rows, list) and len(rows) <= 16, "Invalid owner memory peaks")
    prediction = plan.get("metrics", {}).get("memory_predictions", {}).get(workload_uid)
    if not rows:
        return []
    require(prediction is not None and prediction.get("status") == "CONFIGURED",
            "Memory peaks require configured moved workload")
    require(isinstance(reservation, dict), "Memory peaks require owner reservation")
    try:
        from .rebalance_memory import Refused as MemoryRefused, validate_peak_measurement
    except ImportError:
        from rebalance_memory import Refused as MemoryRefused, validate_peak_measurement
    domains = set()
    for row in rows:
        try:
            normalized = validate_peak_measurement(row, prediction, workload_uid)
        except MemoryRefused as error:
            raise Refused(str(error)) from error
        domain_uid = normalized["domain"]["uid"]
        require(domain_uid not in domains, "Duplicate owner memory peak domain")
        kind = normalized['domain']['kind']
        limits = [reservation['gpu_memory_bytes'] if kind == 'VRAM' else reservation['host_memory_bytes']]
        if kind == 'UMA_SHARED' and prediction['gpu_memory_bytes']:
            limits.append(reservation['gpu_memory_bytes'])
        require(normalized['bytes'] <= min(limits), "Owner peak exceeds acknowledged memory reservation")
        domains.add(domain_uid)
    return copy.deepcopy(rows)


def persist(path, value):
    atomic(path, value)


def run_phase(adapter, op_dir, plan, operation, fence, phase, move, clock=time.time, hswm=None, canonical_readset=None,
              semantic_context=None,
              cleanup=False):
    require(file_digest(adapter["executable"]) == adapter["sha256"], "Owner adapter changed during operation")
    receipt_path = op_dir / (phase + ".json")
    request = owner_request(plan, operation, fence, phase, move, adapter)
    if receipt_path.exists():
        # Returning an already-issued effect is not new placement admission.
        return validate_owner_receipt(request, load(receipt_path))
    # Cleanup can only reuse this durable operation/fence after no commit
    # request exists.  It is never a fresh placement admission, so expiry and
    # evidence drift must not strand an already-acquired owner reservation.
    if cleanup:
        require(phase == 'rollback' and not (op_dir / 'commit.request.json').exists(),
                'Cleanup requires an uncommitted rollback')
        intent = load(op_dir / 'intent.json')
        require(intent.get('operation') == operation and intent.get('fence') == fence and
                intent.get('plan_digest') == plan['plan_digest'], 'Cleanup intent/fence mismatch')
    else:
        require(clock() <= plan["expires_at_epoch"], "Plan expired before owner effect")
    request_path = op_dir / (phase + ".request.json")
    persist(request_path, request)
    # A receipt is durable evidence from an already-issued effect. Cleanup is
    # the same operation/fence's release path, not a new placement admission:
    # a changed read-set must not strand an already-reserved owner resource.
    if not cleanup:
        canonical_phase_check(canonical_readset, semantic_context)
        hswm_phase_check(hswm, semantic_context)
    receipt = validate_owner_receipt(request, call_owner(adapter, request_path, request))
    persist(receipt_path, receipt)
    return receipt


def hswm_preflight(registry, semantic_context):
    """Recapture the registered read-only HSWM evidence before owner effects."""
    present = {key for key in ("hswm_binding", "hswm_checkout") if key in registry}
    require(not present or present == {"hswm_binding", "hswm_checkout"}, "Incomplete HSWM binding registration")
    if not present:
        return None
    try:
        from . import rebalance_hswm
    except ImportError:
        import rebalance_hswm
    binding, checkout = registry["hswm_binding"], registry["hswm_checkout"]
    rebalance_hswm.validate_binding(binding, semantic_context, checkout)
    captured = rebalance_hswm.capture(checkout, binding.get("bundle", {}).get("id"), semantic_context)
    require(captured == binding, "HSWM preflight evidence differs from registered binding")
    return {"binding": binding, "checkout": checkout}


def hswm_phase_check(hswm, semantic_context):
    if hswm is None:
        return None
    try:
        from . import rebalance_hswm
    except ImportError:
        import rebalance_hswm
    return rebalance_hswm.validate_binding(hswm["binding"], semantic_context, hswm["checkout"])


def canonical_preflight(registry, semantic_context):
    """Recapture a registered owner canonical read-set before owner effects."""
    keys = {key for key in ("canonical_readset_registration", "canonical_readset_binding") if key in registry}
    require(not keys or keys == {"canonical_readset_registration", "canonical_readset_binding"},
            "Incomplete canonical read-set registration")
    if not keys:
        require(not registry.get("policy", {}).get("require_canonical_readset", False), "Canonical owner read-set required")
        return None
    try:
        from . import rebalance_canonical
    except ImportError:
        import rebalance_canonical
    registration, binding = registry["canonical_readset_registration"], registry["canonical_readset_binding"]
    if registry.get("policy", {}).get("require_canonical_readset") is True:
        rebalance_canonical.require_pinned_registration(registration)
    rebalance_canonical.recapture_binding(binding, registration, semantic_context)
    return {"registration": registration, "binding": binding}


def canonical_phase_check(canonical_readset, semantic_context):
    if canonical_readset is None:
        return None
    try:
        from . import rebalance_canonical
    except ImportError:
        import rebalance_canonical
    return rebalance_canonical.recapture_binding(canonical_readset["binding"], canonical_readset["registration"], semantic_context)


def rollback(adapter, op_dir, plan, operation, fence, move, clock=time.time, hswm=None, canonical_readset=None, semantic_context=None):
    try:
        return run_phase(adapter, op_dir, plan, operation, fence, "rollback", move, clock, hswm, canonical_readset, semantic_context,
                         cleanup=True)
    except (Refused, subprocess.TimeoutExpired) as exc:
        persist(op_dir / "rollback-failed.json", {"error": str(exc), "at_epoch": time.time()})
        raise


def reservation_may_exist(op_dir):
    """Requests are durable before dispatch; absence can prove no reservation.

    An observe-only crash has no owner lease to roll back. Later phase files
    without the reserve request indicate a broken journal, not an empty lease.
    """
    reserved = (op_dir / "reserve.request.json").is_file()
    if not reserved:
        require(not any((op_dir / name).exists() for phase in ("reserve", "stage", "verify", "commit")
                        for name in (phase + ".json", phase + ".request.json")),
                "Owner journal lacks its reservation request")
    return reserved


def validate_terminal_journal(op_dir, status):
    """Require the durable owner release receipt for a terminal operation."""
    if status == "COMPLETE":
        phase = "commit"
    elif status == "ROLLED_BACK" and reservation_may_exist(op_dir):
        phase = "rollback"
    else:
        return
    require((op_dir / (phase + ".request.json")).is_file() and (op_dir / (phase + ".json")).is_file(),
            "Prior " + phase + " release proof missing")
    request = load(op_dir / (phase + ".request.json"))
    intent = load(op_dir / "intent.json")
    require(request.get("phase") == phase and request.get("operation") == op_dir.name and
            all(request.get(key) == intent.get(key) for key in ("operation", "fence", "plan_digest")),
            "Terminal release proof differs from original intent")
    validate_owner_receipt(request, load(op_dir / (phase + ".json")))


def abort_uncommitted(registry, state, state_path, plan, config, operation, op_dir, proposer=None):
    """Release only a durable pre-commit operation; never admit another move.

    A crash can outlive observation/plan TTL or a canonical read-set revision.
    These are admission constraints, not grounds for retaining an old lease.
    Historical plan/config and the exact durable fence still bind cleanup.
    """
    intent_path = op_dir / "intent.json"
    require(intent_path.is_file(), "No operation to recover")
    require(not (op_dir / "commit.request.json").exists(),
            "Commit outcome requires owner reconciliation; rollback is forbidden")
    intent = load(intent_path)
    require(plan.get("schema") == "omc-rebalance-plan/1" and plan.get("status") == "READY", "Invalid recovery plan")
    require(plan.get("plan_digest") == digest({k: v for k, v in plan.items() if k != "plan_digest"}),
            "Recovery plan digest mismatch")
    require(intent.get("schema") == "omc-rebalance-runtime-intent/1" and
            intent.get("operation") == operation and intent.get("plan_digest") == plan["plan_digest"],
            "Recovery intent mismatch")
    require(intent.get("state_digest") == plan.get("state_digest") == digest(state), "Recovery state changed")
    require(plan.get("semantic_context_digest") == digest(state["semantic_context"]), "Recovery semantic context changed")
    require(intent.get("registry_digest") == plan.get("registry_digest") == digest(registry) and
            intent.get("config_digest") == digest(config), "Recovery configuration changed")
    fence = intent.get("fence")
    require(type(fence) is int and fence > 0 and load(state_path.parent / "fence.json").get("value") == fence,
            "Recovery fence changed")
    moves = plan.get("moves")
    require(isinstance(moves, list) and len(moves) == 1, "Recovery requires one durable move")
    move = moves[0]
    require(isinstance(move, dict) and set(move) == {"workload_uid", "source", "target"}, "Invalid recovery move")
    require(move["workload_uid"] in config.get("canary_workloads", []) and
            state["placements"].get(move["workload_uid"]) == move["source"] and
            plan.get("placements", {}).get(move["workload_uid"]) == move["target"], "Recovery placement changed")
    adapter = config_for(config, move["target"]["host_uid"])
    require(intent.get("adapter_sha256") == adapter["sha256"], "Recovery adapter changed")
    reserved = reservation_may_exist(op_dir)
    receipts = [rollback(adapter, op_dir, plan, operation, fence, move)] if reserved else []
    result = {"schema": "omc-rebalance-runtime-result/1", "status": "ROLLED_BACK",
              "operation": operation, "fence": fence, "plan_digest": plan["plan_digest"],
              "recovery": "EXPLICIT_PRECOMMIT_ABORT" if reserved else "NO_RESERVATION_REQUESTED",
              "receipts": receipts}
    if proposer is not None:
        result["proposer"] = proposer
    persist(op_dir / "result.json", result)
    return result


def proposal_provenance(value, plan):
    """Bind a consumed AI result to the exact independently validated plan.

    This retains attribution from the upstream consume artifact. It is not an
    owner permit; normal capacity, freshness, benefit and lifecycle checks run.
    """
    if value is None:
        return None
    require(isinstance(value, dict) and value.get("schema") == "omc-rebalance-proposer-result/1" and
            value.get("status") == "VERIFIED" and value.get("inference_executed") is True and
            value.get("placement_executed") is False and
            value.get("learning_scope") == "PROPOSER_LATENCY; NOT_WORKLOAD_SERVICE_TIME",
            "Verified proposer result required")
    require(value.get("plan") == plan and plan.get("plan_digest") ==
            digest({key: item for key, item in plan.items() if key != "plan_digest"}),
            "Proposer plan digest mismatch")
    require(value.get("semantic_context_digest") == plan.get("semantic_context_digest"),
            "Proposer semantic context changed")
    fields = ("job_id", "run_id", "reservation_id", "candidate_id", "model_id", "context_digest")
    require(all(isinstance(value.get(key), str) and 0 < len(value[key]) <= 256 for key in fields),
            "Proposer provenance identity missing")
    require(re.fullmatch(r"candidate:(?:keep|move-[1-3])", value["candidate_id"]) is not None and
            re.fullmatch(r"sha256:[a-f0-9]{64}", value["context_digest"]) is not None,
            "Invalid proposer candidate/context")
    duration = value.get("inference_duration_ms")
    require(type(duration) in (int, float) and math.isfinite(duration) and 0 < duration <= 30000,
            "Invalid measured inference duration")
    return {"schema": "omc-runtime-proposer-provenance/1", "result_digest": digest(value),
            "scope": "PINNED_CONSUME_ARTIFACT; NOT_EXECUTION_AUTHORITY",
            **{key: value[key] for key in fields}, "inference_duration_ms": duration}


def apply(registry, state_path, plan, fresh_observations, config, operation, recover=False, now=None, validator=None, history=None, replanner=None, clock=time.time, abort=False, proposal_result=None, _feedback_session=None):
    """Apply exactly one registered canary move; return a durable receipt.

    `registry` and `fresh_observations` are passed through the planner's own
    validator, so a plan cannot bypass host/GPU/network freshness checks here.
    """
    now = time.time() if now is None else now
    require(all(isinstance(value, dict) for value in (registry, plan, fresh_observations, config)),
            "Registry, plan, observations and config must be objects")
    require(isinstance(operation, str) and re.fullmatch("[a-z0-9][a-z0-9-]{0,62}", operation) is not None,
            "Invalid operation key")
    require(not abort or recover, "Abort requires recover with the same operation key")
    proposer = proposal_provenance(proposal_result, plan)
    # Imported lazily so parsing/inspection stays usable before the planner is
    # installed; production apply always requires the independent validator.
    if validator is None:
        try:
            from .rebalance import validate_assignment as validator
        except ImportError:
            from rebalance import validate_assignment as validator
    if history is None:
        try:
            from .rebalance_learning import empty_history
        except ImportError:
            from rebalance_learning import empty_history
        history = empty_history()
    state_path = Path(state_path)
    with locked(state_path):
        require_feedback_session(state_path, _feedback_session)
        op_dir = state_path.parent / "operations" / operation
        result_path = op_dir / "result.json"
        # A CAS may already have succeeded when a process died before it wrote
        # the final receipt.  Do not revalidate the *old* state first.
        if result_path.exists():
            result = load(result_path)
            require(result.get("plan_digest") == plan.get("plan_digest"), "Operation key conflict")
            require(result.get("proposer") == proposer, "Operation proposer provenance changed")
            require(result.get("status") in {"COMPLETE", "ROLLED_BACK"}, "Operation result is not terminal")
            validate_terminal_journal(op_dir, result["status"])
            return result
        state = load(state_path)
        prepared_path = op_dir / "prepared-result.json"
        if prepared_path.exists() and state.get("last_operation") == operation:
            prepared = load(prepared_path)
            require(prepared.get("plan_digest") == plan.get("plan_digest"), "Prepared result conflict")
            require(prepared.get("proposer") == proposer, "Prepared proposer provenance changed")
            require(recover, "Committed state needs recover to publish final receipt")
            require(prepared.get("status") == "COMPLETE", "Prepared result is not complete")
            validate_terminal_journal(op_dir, "COMPLETE")
            persist(result_path, prepared)
            return prepared
        validate_state(state)
        if (op_dir / "intent.json").exists():
            require(load(op_dir / "intent.json").get("proposer") == proposer,
                    "Intent proposer provenance changed")
        if abort:
            return abort_uncommitted(registry, state, state_path, plan, config, operation, op_dir, proposer)
        committed_replay = recover and (op_dir / "commit.json").is_file()
        if committed_replay:
            require(all((op_dir / (phase + ".json")).is_file() for phase in PHASES),
                    "Committed recovery requires every durable phase receipt")
        move = validate_plan_shape(plan, state, operation, now, registry, fresh_observations, history, committed_replay)
        require(move["workload_uid"] in config.get("canary_workloads", []), "Only registered canaries may be actuated")
        adapter = config_for(config, move["target"]["host_uid"])
        # These are intentionally independent of plan-cached metrics.  First
        # repeat exact constraint feasibility, then rebuild the objective and
        # hysteresis decision to reject a forged but merely feasible plan.
        if not committed_replay:
            validator(registry, state, fresh_observations, plan["placements"], now=now)
            (revalidate_plan if replanner is None else replanner)(registry, state, fresh_observations, history, plan, now)
        # This capture is a read-only native workspace verification.  It occurs
        # before intent-side owner activity and does not confer execution
        # authority; each subsequent owner call rechecks the pinned sources.
        hswm = None if committed_replay else hswm_preflight(registry, state["semantic_context"])
        canonical_readset = None if committed_replay else canonical_preflight(registry, state["semantic_context"])
        intent_path = op_dir / "intent.json"
        if intent_path.exists():
            intent = load(intent_path)
            require(intent.get("plan_digest") == plan["plan_digest"], "Operation key conflict")
            require(recover, "Incomplete operation requires recover with same key")
        else:
            require(not recover, "No operation to recover")
            for prior in (state_path.parent / "operations").glob("*/intent.json"):
                require((prior.parent / "result.json").is_file(), "Resolve prior operation before starting another")
                terminal = load(prior.parent / "result.json")
                require(isinstance(terminal, dict) and terminal.get("status") in {"COMPLETE", "ROLLED_BACK"},
                        "Prior operation result is not terminal")
                validate_terminal_journal(prior.parent, terminal["status"])
            fence_path = state_path.parent / "fence.json"
            prior = load(fence_path)["value"] if fence_path.exists() else 0
            require(type(prior) is int and prior >= 0, "Invalid durable fence sequence")
            fence = prior + 1
            persist(fence_path, {"schema": "omc-rebalance-fence/1", "value": fence})
            intent = {"schema": "omc-rebalance-runtime-intent/1", "operation": operation,
                                  "fence": fence, "plan_digest": plan["plan_digest"], "state_digest": digest(state),
                                  "registry_digest": digest(registry), "config_digest": digest(config),
                                  "adapter_sha256": adapter["sha256"], "started_at_epoch": now}
            if proposer is not None:
                intent["proposer"] = proposer
            persist(intent_path, intent)
        intent = load(intent_path)
        fence = intent["fence"]
        require(intent.get("operation") == operation and intent.get("state_digest") == digest(state) and
                intent.get("adapter_sha256") == adapter["sha256"] and type(fence) is int and fence > 0 and
                load(state_path.parent / "fence.json").get("value") == fence, "Durable intent/fence changed")
        require(intent.get("registry_digest") == digest(registry) and intent.get("config_digest") == digest(config), "Intent configuration changed")
        try:
            receipts = []
            for phase in PHASES:
                receipt = run_phase(adapter, op_dir, plan, operation, fence, phase, move, clock, hswm,
                                    canonical_readset, state["semantic_context"])
                if phase == "reserve":
                    verify_memory_reservation(owner_request(plan, operation, fence, phase, move, adapter), receipt)
                if phase == "verify" and move["workload_uid"] in plan["metrics"].get("disk", {}).get("requirements", {}):
                    claim = receipts[PHASES.index("reserve")]["disk_reservation"]
                    actual = receipt.get("disk_write_verification")
                    require(isinstance(actual, dict) and actual.get("verified") is True and
                            actual.get("pool_uid") == claim["pool_uid"] and
                            actual.get("reservation_id") == claim["reservation_id"],
                            "Owner did not verify actual writer on reserved disk pool")
                receipts.append(receipt)
        except (Refused, subprocess.TimeoutExpired):
            # Once a commit request has been issued, outcome is ambiguous until
            # an owner status contract resolves it.  Never roll it back blind.
            if not (op_dir / "commit.request.json").exists():
                if reservation_may_exist(op_dir):
                    rollback(adapter, op_dir, plan, operation, fence, move, clock, hswm, canonical_readset,
                             state["semantic_context"])
                failure = {"schema":"omc-rebalance-runtime-result/1", "status":"ROLLED_BACK",
                           "operation":operation, "fence":fence, "plan_digest":plan["plan_digest"]}
                if proposer is not None:
                    failure["proposer"] = proposer
                persist(result_path, failure)
            raise
        require(digest(load(state_path)) == plan["state_digest"], "State CAS conflict")
        next_state = copy.deepcopy(state)
        next_state["placements"][move["workload_uid"]] = move["target"]
        next_state.setdefault("last_moved_at", {})[move["workload_uid"]] = now
        next_state["generation"] += 1
        next_state["last_operation"] = operation
        # Semantic context is carried byte-for-byte.  It is neither projected
        # back to HSWM nor rewritten by a physical placement transition.
        require(next_state["semantic_context"] == state["semantic_context"], "Semantic context mutation")
        measurements = verified_measurements(receipts[-1], move["workload_uid"])
        reservation = verify_memory_reservation(owner_request(plan, operation, fence, 'reserve', move, adapter), receipts[1])
        memory_peaks = verified_memory_peaks(receipts[-1], plan, move["workload_uid"], reservation)
        result = {"schema": "omc-rebalance-runtime-result/1", "status": "COMPLETE", "operation": operation,
                  "fence": fence, "plan_digest": plan["plan_digest"], "previous_state_digest": digest(state),
                  "state_digest": digest(next_state), "semantic_context_digest": digest(state["semantic_context"]),
                  "registry_digest": digest(registry), "history_digest": digest(history),
                  "observation_digests": {uid: digest(fresh_observations[uid]) for uid in fresh_observations},
                  "predictions": plan["metrics"]["predictions"], "measurements": measurements,
                  "memory_peaks": memory_peaks,
                  "adapter_uid": adapter["uid"], "adapter_sha256": adapter["sha256"], "receipts": receipts,
                  "implementation_digest": implementation_digest(), "completed_at_epoch": time.time()}
        if "memory_history_digest" in plan:
            result["memory_history_digest"] = plan["memory_history_digest"]
        if proposer is not None:
            result["proposer"] = proposer
        persist(op_dir / "prepared-result.json", result)
        persist(state_path, next_state)
        persist(result_path, result)
        return result


def apply_with_feedback(feedback_path, registry, state_path, plan, observations, config, operation,
                        recover=False, abort=False, proposal_result=None, finalize=False):
    """Serialize execution and learning, retaining a crash-persistent gate.

    Lock order is feedback then runtime state. A COMPLETE result whose learning
    write failed keeps the gate, so another operation cannot consume its prior
    history and permanently displace the missing sample.
    """
    try:
        from . import rebalance_finalize as feedback_store
    except ImportError:
        import rebalance_finalize as feedback_store
    require(finalize is True, "--feedback execution requires --finalize-feedback")
    path, state_path = Path(feedback_path).absolute(), Path(state_path)
    require(state_path.is_absolute(), "State path must be absolute")
    require(path != state_path and feedback_store.pending_path(path) != state_path,
            "Feedback and runtime state paths must differ")
    require(isinstance(operation, str) and re.fullmatch("[a-z0-9][a-z0-9-]{0,62}", operation) is not None,
            "Invalid operation key")
    require(isinstance(plan, dict) and plan.get("plan_digest") == digest({k: v for k, v in plan.items() if k != "plan_digest"}),
            "Plan digest mismatch")
    proposal_provenance(proposal_result, plan)
    require(path not in {feedback_binding_path(state_path), state_path.parent / "fence.json"},
            "Feedback path overlaps runtime journal")
    with locked(path) as feedback_lock:
        feedback = feedback_store.load_feedback(path)
        history, derived = feedback_store.planner_inputs(registry, feedback)
        with locked(state_path):
            bind_feedback(state_path, path)
        session = _FeedbackSession(path, state_path, feedback_lock)
        op_dir = state_path.parent / "operations" / operation
        for filename in ("intent.json", "result.json"):
            if (op_dir / filename).exists():
                existing = load(op_dir / filename)
                require(isinstance(existing, dict) and existing.get("plan_digest") == plan["plan_digest"],
                        "Operation key conflict")
        if finalize:
            feedback_store.begin_operation(path, operation, plan["plan_digest"], state_path)
        else:
            require(feedback_store.pending_operation(path) is None,
                    "Finish pending feedback operation before another execution")
        try:
            result = apply(derived, state_path, plan, observations, config, operation, recover,
                           history=history, abort=abort, proposal_result=proposal_result, _feedback_session=session)
        except BaseException:
            # A crash after intent must keep the gate. A preflight refusal has
            # no owner effects, while a durable rollback is already terminal.
            terminal = load(op_dir / "result.json") if (op_dir / "result.json").is_file() else None
            if finalize and (not (op_dir / "intent.json").exists() or
                             (isinstance(terminal, dict) and terminal.get("status") == "ROLLED_BACK")):
                feedback_store.finish_operation(path)
            raise
        if finalize:
            if result.get("status") == "COMPLETE":
                updated = feedback_store.finalize(feedback, plan, result)
                if updated != feedback:
                    atomic(path, updated)
            require(result.get("status") in ("COMPLETE", "ROLLED_BACK"), "Unresolved runtime feedback result")
            feedback_store.finish_operation(path)
        return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--registry", required=True)
    parser.add_argument("--state", required=True)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--plan")
    source.add_argument("--proposal-result", help="Pin a verified proposer consume artifact to this operation")
    parser.add_argument("--observations", required=True)
    history_source = parser.add_mutually_exclusive_group()
    history_source.add_argument("--history")
    history_source.add_argument("--feedback", help="Use the same combined feedback state as the planner")
    parser.add_argument("--finalize-feedback", action="store_true",
                        help="After COMPLETE, atomically record both histories in --feedback; same operation can resume")
    parser.add_argument("--config", required=True)
    parser.add_argument("--operation", required=True)
    parser.add_argument("--recover", action="store_true")
    parser.add_argument("--abort", action="store_true", help="With --recover, release a pre-commit reservation using its original intent")
    args = parser.parse_args(argv)
    try:
        require(not args.finalize_feedback or args.feedback, "--finalize-feedback requires --feedback")
        require(not args.feedback or args.finalize_feedback, "--feedback execution requires --finalize-feedback")
        registry = load(args.registry)
        history = load(args.history) if args.history else None
        proposal_result = load(args.proposal_result) if args.proposal_result else None
        if args.proposal_result:
            require(isinstance(proposal_result, dict), "Proposer result object required")
            plan = proposal_result.get("plan")
        else:
            plan = load(args.plan)
        require(isinstance(plan, dict), "Plan object required")
        observations, config = load(args.observations), load(args.config)
        if args.feedback:
            result = apply_with_feedback(args.feedback, registry, Path(args.state), plan, observations,
                                         config, args.operation, args.recover, args.abort, proposal_result,
                                         finalize=args.finalize_feedback)
        else:
            result = apply(registry, Path(args.state), plan, observations, config, args.operation, args.recover,
                           history=history, abort=args.abort, proposal_result=proposal_result)
        print(canonical(result).decode())
    except (Refused, subprocess.TimeoutExpired, OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
