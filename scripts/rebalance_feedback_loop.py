#!/usr/bin/env python3
"""A finite, counterbalanced route-feedback loop for registered corpus work.

It selects only two owner-registered corpus routes.  The loop has no daemon,
does not create a resource lease, and never changes a physical placement or a
USL/HSWM semantic context.
"""
import argparse
import copy
import json
import math
from pathlib import Path
import re
import time

try:
    from .placement import Refused, atomic, digest, load, require
    from . import rebalance_workload as workload
    from . import rebalance_cost as cost
    from .rebalance_runtime import locked
    from .resource_judgment import compiled_program, verdict
except ImportError:
    from placement import Refused, atomic, digest, load, require
    import rebalance_workload as workload
    import rebalance_cost as cost
    from rebalance_runtime import locked
    from resource_judgment import compiled_program, verdict


SCHEMA = "omc-corpus-feedback-loop/1"
MAX_ATTEMPTS = 8
PHASE_SCOPE = "Worker gate wait, input integrity, staging and payload; excludes external queue"
WORKER_SCOPE = "WORKER_PHASES_ONLY"


def _number(value, name, minimum=0.0, maximum=10**12):
    require(type(value) in (int, float) and math.isfinite(value) and minimum <= value <= maximum, "Invalid " + name)
    return float(value)


def _policy(policy):
    require(isinstance(policy, dict) and set(policy) == {"max_attempts", "max_wall_seconds", "min_gain_ms", "min_gain_fraction", "regression_ms", "regression_fraction", "score_scope"},
            "Feedback policy fields")
    require(policy.get("score_scope") in {WORKER_SCOPE, cost.SCOPE}, "Unknown feedback score scope")
    require(type(policy["max_attempts"]) is int and 4 <= policy["max_attempts"] <= MAX_ATTEMPTS, "Invalid max attempts")
    for key in ("max_wall_seconds", "min_gain_ms", "regression_ms"):
        _number(policy[key], key, 0.0)
    for key in ("min_gain_fraction", "regression_fraction"):
        _number(policy[key], key, 0.0, 1.0)
    return copy.deepcopy(policy)


def _bundle(bundle):
    workload.validate_bundle(bundle)
    require(bundle.get("template") in {"research-corpus-audit/v1", "dgx-research-corpus-audit/v1"}, "Unregistered feedback template")
    return bundle


def _route(uid, bundle):
    require(isinstance(uid, str) and uid and len(uid) <= 128, "Route UID required")
    _bundle(bundle)
    return {"uid": uid, "bundle": copy.deepcopy(bundle), "bundle_digest": bundle["bundle_digest"]}


def init(loop_id, baseline, challenger, policy, now=None):
    """Create immutable route inputs and the bounded ABBA schedule."""
    now = time.time() if now is None else _number(now, "created time")
    require(isinstance(loop_id, str) and re.fullmatch(r"[a-z0-9][a-z0-9-]{0,49}", loop_id) is not None, "Invalid loop ID")
    routes = [_route(baseline["uid"], baseline["bundle"]), _route(challenger["uid"], challenger["bundle"])]
    require(routes[0]["uid"] != routes[1]["uid"], "Route UID collision")
    first, second = routes
    for field in ("semantic_context", "semantic_context_digest", "expected_result", "source_documents"):
        require(first["bundle"].get(field) == second["bundle"].get(field), "Routes differ in " + field)
    left, right = first["bundle"]["input"], second["bundle"]["input"]
    require(left["sha256"] == right["sha256"] and left["size_bytes"] == right["size_bytes"], "Routes differ in input bytes")
    value = {"schema": SCHEMA, "loop_id": loop_id, "created_at_epoch": now,
             "semantic_context": copy.deepcopy(first["bundle"]["semantic_context"]),
             "semantic_context_digest": first["bundle"]["semantic_context_digest"],
             "policy": _policy(policy), "routes": routes, "baseline_route_uid": first["uid"],
             "active_route_uid": first["uid"], "state": "READY", "attempts": [], "pending": None,
             "route_epochs": {}, "owner_source_pins": None, "decision": None}
    if value["policy"]["score_scope"] == cost.SCOPE:
        value["observer_epoch"] = None
    value["state_digest"] = digest(value)
    return value


def _checked(state):
    require(isinstance(state, dict) and state.get("schema") == SCHEMA, "Unknown feedback loop state")
    require(state.get("state_digest") == digest({k: v for k, v in state.items() if k != "state_digest"}), "Feedback state digest mismatch")
    require(state.get("semantic_context_digest") == digest(state.get("semantic_context")), "Feedback semantic context changed")
    _policy(state.get("policy"))
    require(isinstance(state.get("routes"), list) and len(state["routes"]) == 2, "Exactly two routes required")
    routes = {row.get("uid"): row for row in state["routes"] if isinstance(row, dict)}
    require(len(routes) == 2 and state.get("baseline_route_uid") in routes and state.get("active_route_uid") in routes, "Invalid route set")
    if "previous_comparison" in state:
        origin = state["previous_comparison"]
        require(isinstance(origin, dict) and origin.get("selected_route_uid") == state["baseline_route_uid"]
                and isinstance(origin.get("loop_id"), str) and re.fullmatch(r"[a-z0-9][a-z0-9-]{0,49}", origin["loop_id"])
                and origin["loop_id"] != state["loop_id"] and state.get("owner_source_pins"),
                "Follow-up baseline or owner binding differs")
        jobs = origin.get("job_ids")
        require(isinstance(jobs, list) and len(jobs) in (4, 8) and all(isinstance(job, str) and job for job in jobs)
                and len(set(jobs)) == len(jobs), "Invalid previous comparison job IDs")
        require(isinstance(origin.get("state_digest"), str) and re.fullmatch(r"sha256:[a-f0-9]{64}", origin["state_digest"])
                and isinstance(origin.get("review_program_sha256"), str)
                and re.fullmatch(r"[a-f0-9]{64}", origin["review_program_sha256"]), "Invalid previous comparison pins")
    for route in routes.values():
        _bundle(route.get("bundle")); require(route.get("bundle_digest") == route["bundle"].get("bundle_digest"), "Route bundle changed")
    first = next(iter(routes.values()))["bundle"]
    for route in routes.values():
        for field in ("semantic_context", "semantic_context_digest", "expected_result", "source_documents"):
            require(route["bundle"].get(field) == first.get(field), "Route shared pin changed: " + field)
        require(route["bundle"]["input"].get("sha256") == first["input"].get("sha256") and
                route["bundle"]["input"].get("size_bytes") == first["input"].get("size_bytes"), "Route input pin changed")
    require(state.get("semantic_context") == first["semantic_context"], "Route semantic context changed")
    require(state.get("owner_source_pins") is None or isinstance(state.get("owner_source_pins"), dict), "Invalid owner source pins")
    if state["policy"]["score_scope"] == WORKER_SCOPE:
        require("observer_epoch" not in state, "Worker scope cannot have coordinator clock")
    else:
        require(state.get("observer_epoch") is None or isinstance(state.get("observer_epoch"), dict), "Invalid coordinator clock epoch")
    require(isinstance(state.get("attempts"), list) and len(state["attempts"]) <= state["policy"]["max_attempts"], "Attempt limit")
    require(state.get("state") in {"READY", "RUNNING", "AWAIT_CONSUME", "HOLD", "ROUTE_COMMITTED", "ROUTE_ROLLED_BACK", "EXHAUSTED", "INVALIDATED"}, "Unknown loop state")
    return routes


def _save(value):
    result = copy.deepcopy(value); result.pop("state_digest", None); result["state_digest"] = digest(result); return result


def _schedule(state):
    baseline = state["baseline_route_uid"]
    challenger = next(row["uid"] for row in state["routes"] if row["uid"] != baseline)
    # ABBA first, BAAB confirmation.  Both give each route early/late positions.
    return [baseline, challenger, challenger, baseline, challenger, baseline, baseline, challenger]


def _worker_score(evidence):
    phases = evidence["phase_seconds"]
    return sum(_number(phases[key], "phase " + key) for key in ("wait", "stage", "run", "verify")) * 1000.0


def _epoch(evidence):
    allocation = evidence["allocation"]
    shape = []
    for domain in allocation["domains"]:
        require(isinstance(domain, dict), "Invalid allocation domain")
        shape.append({key: domain.get(key) for key in ("uid", "host_uid", "kind", "requested_memory_bytes", "protected_bytes")})
    allocation_cpu = allocation.get("cpu_domains", [])
    require(isinstance(allocation_cpu, list), "Invalid allocation CPU domains")
    cpu_shape = []
    for domain in allocation_cpu:
        require(isinstance(domain, dict), "Invalid CPU domain")
        cpu_shape.append({key: domain.get(key) for key in ("uid", "host_uid", "kind", "requested_quota_percent", "quota_us", "period_us")})
    return {"template": evidence["template"], "data_mode": evidence["data_mode"], "input": evidence["input"],
            "result": evidence["result"], "code_sha256": evidence["code_sha256"], "module_sha256": evidence["module_sha256"],
            "limits": evidence["limits"], "policy_sha256": evidence["policy_sha256"], "boot_id": evidence["boot_id"],
            "host_uid": allocation["host_uid"], "profile_uid": allocation["profile_uid"], "domain_shape": sorted(shape, key=lambda row: str(row["uid"])),
            "cpu_domain_shape": sorted(cpu_shape, key=lambda row: str(row["uid"])), "parent_cgroup": allocation.get("parent_cgroup")}


def _evidence(wrapper, route):
    require(isinstance(wrapper, dict) and wrapper.get("schema") == "omc-rebalance-workload-consume/1" and wrapper.get("status") == "VERIFIED",
            "Verified workload consume required")
    value = wrapper.get("evidence")
    required = {"schema", "status", "workload_uid", "job_id", "run_id", "reservation_id", "template", "data_mode", "input", "result",
                "code_sha256", "module_sha256", "limits", "duration_seconds", "phase_seconds", "phase_scope", "workload_timings_seconds",
                "allocation", "release_proof", "semantic_context_digest", "execution_performed", "placement_executed", "admission_grant", "policy_sha256", "boot_id"}
    require(isinstance(value, dict) and required <= set(value) and value.get("schema") == "omc-rebalance-workload-evidence/1" and value.get("status") == "VERIFIED",
            "Incomplete workload evidence")
    bundle = route["bundle"]
    require(value["template"] == bundle["template"] and value["data_mode"] == bundle["data_mode"], "Evidence route mismatch")
    require(value["input"] == {key: bundle["input"][key] for key in ("sha256", "size_bytes")} and value["result"] == bundle["expected_result"], "Evidence input/result mismatch")
    require(value["semantic_context_digest"] == bundle["semantic_context_digest"] and value["execution_performed"] is True and
            value["placement_executed"] is False and value["admission_grant"] == "NONE", "Evidence scope mismatch")
    require(isinstance(value["release_proof"], dict) and value["phase_scope"] == PHASE_SCOPE and value["release_proof"].get("state") == "SUCCEEDED" and
            value["release_proof"].get("reservation_active") is False and value["release_proof"].get("termination_confirmed") is True,
            "Evidence release proof mismatch")
    require(isinstance(value["job_id"], str) and isinstance(value["run_id"], str) and isinstance(value["reservation_id"], str), "Evidence identity")
    _worker_score(value); _number(value["duration_seconds"], "duration")
    return value


def _gain(baseline, challenger, policy):
    raw_delta = baseline["score_ms"] - challenger["score_ms"]
    uncertainty = baseline.get("observer_gap_ms", 0.0) + challenger.get("observer_gap_ms", 0.0)
    favorable = raw_delta - uncertainty
    adverse = raw_delta + uncertainty
    return (raw_delta, uncertainty,
            favorable >= policy["min_gain_ms"] and favorable >= baseline["score_ms"] * policy["min_gain_fraction"],
            adverse <= -policy["regression_ms"] and adverse <= -baseline["score_ms"] * policy["regression_fraction"])


def _decision(kind, gains):
    raw = [row[0] for row in gains]
    return {"kind": kind, "gains_ms": raw, "raw_gains_ms": raw, "uncertainty_ms": [row[1] for row in gains]}


def cohort_verdict(gains, confirmation):
    return verdict('corpus_route', {'confirmation': confirmation, 'both_gain': all(row[2] for row in gains),
                                    'any_regression': any(row[3] for row in gains)})


def _apply_decision(state):
    verified = [row for row in state["attempts"] if row.get("status") == "VERIFIED"]
    if len(verified) < 4:
        return
    baseline = state["baseline_route_uid"]
    first = verified[:4]
    # ABBA pairs: B/A then A/B.
    pairs = [(first[0], first[1]), (first[3], first[2])]
    gains = []
    for b, c in pairs:
        require(b["route_uid"] == baseline and c["route_uid"] != baseline, "Counterbalance sequence corrupted")
        gains.append(_gain(b, c, state["policy"]))
    challenger = pairs[0][1]["route_uid"]
    kind = cohort_verdict(gains, confirmation=False)
    state["decision_program_sha256"] = compiled_program()[0]
    state["active_route_uid"] = baseline
    state["state"] = "READY" if kind == "CHALLENGER_PENDING_CONFIRMATION" else "HOLD"
    state["decision"] = _decision(kind, gains)
    if len(verified) < 8 or kind != "CHALLENGER_PENDING_CONFIRMATION":
        return
    second = verified[4:8]
    pairs = [(second[1], second[0]), (second[2], second[3])]
    gains = []
    for b, c in pairs:
        require(b["route_uid"] == baseline and c["route_uid"] == challenger, "Confirmation sequence corrupted")
        gains.append(_gain(b, c, state["policy"]))
    kind = cohort_verdict(gains, confirmation=True)
    state["decision"] = _decision(kind, gains)
    state["state"] = {"CHALLENGER_CONFIRMED":"ROUTE_COMMITTED", "BASELINE_RESTORED_AFTER_REGRESSION":"ROUTE_ROLLED_BACK",
                      "BASELINE_RETAINED_AFTER_UNCONFIRMED":"HOLD"}[kind]
    if kind == "CHALLENGER_CONFIRMED":
        state["active_route_uid"] = challenger


def step(state, owner_root, operations_root, now=None, run=workload.run, consume=workload.consume,
         source_pins=workload.owner_pins, checkpoint=None, clock=cost.snapshot):
    """Advance at most one owner job; terminal success is consumed immediately."""
    routes = _checked(state); value = copy.deepcopy(state); now = time.time() if now is None else _number(now, "step time")
    if value["state"] in {"HOLD", "ROUTE_COMMITTED", "ROUTE_ROLLED_BACK", "EXHAUSTED", "INVALIDATED"}:
        return _save(value)
    pending = value.get("pending")
    origin = value.get("previous_comparison")
    if origin and pending is None and not value["attempts"] and origin["review_program_sha256"] != compiled_program()[0]:
        value["state"] = "INVALIDATED"
        value["decision"] = {"kind":"DECISION_PROGRAM_CHANGED"}
        return _save(value)
    # A wall budget prevents a *new* owner submission.  It cannot erase an
    # already-issued job whose reservation/outcome remains uncertain.
    if pending is None and now - value["created_at_epoch"] > value["policy"]["max_wall_seconds"]:
        value["state"] = "EXHAUSTED"; return _save(value)
    current_pins = source_pins(owner_root)
    require(isinstance(current_pins, dict) and current_pins, "Owner source pins unavailable")
    if value["owner_source_pins"] is None:
        value["owner_source_pins"] = copy.deepcopy(current_pins)
    elif value["owner_source_pins"] != current_pins:
        value["state"] = "INVALIDATED"; value["decision"] = {"kind": "OWNER_SOURCE_PINS_CHANGED"}
        snapshot = _save(value)
        if checkpoint: checkpoint(snapshot)
        return snapshot
    if pending is None:
        require(len(value["attempts"]) < value["policy"]["max_attempts"], "Attempt budget exhausted")
        route_uid = _schedule(value)[len(value["attempts"])]
        operations = Path(operations_root).absolute()
        operations.mkdir(mode=0o700, parents=True, exist_ok=True)
        require(operations.resolve() == operations and not operations.is_symlink(), "Operations root must be direct")
        directory = operations / value["loop_id"]
        directory.mkdir(mode=0o700, exist_ok=True)
        require(directory.resolve() == directory and not directory.is_symlink(), "Operation directory must be direct")
        path = directory / ("attempt-" + str(len(value["attempts"]) + 1) + ".json")
        pending = {"route_uid": route_uid, "operation_path": str(path), "key": value["loop_id"] + "-" + str(len(value["attempts"]) + 1)}
        value["pending"] = pending; value["state"] = "RUNNING"
    if value["policy"]["score_scope"] == cost.SCOPE:
        prior = pending.get("cost_observer")
        prior_operation = Path(pending["operation_path"]).exists()
        if prior is None and (pending.get("job_id") is not None or prior_operation):
            pending["cost_observer"] = cost.unavailable("Missing checkpointed coordinator observation")
        else:
            pending["cost_observer"] = cost.begin(prior, clock())
    snapshot = _save(value)
    if checkpoint: checkpoint(snapshot)
    route = routes[pending["route_uid"]]
    passed = run(owner_root, pending["operation_path"], route["bundle"], pending["key"])
    value["pending"]["job_id"] = passed["job"].get("job_id")
    if passed["next_action"] == "CONSUME":
        try:
            checked = consume(route["bundle"], passed["job"], owner_root)
            if value["policy"]["score_scope"] == cost.SCOPE:
                try:
                    calls = cost.merge_calls(passed.get("coordinator_calls"), checked.get("coordinator_calls"))
                    value["pending"]["cost_observer"] = cost.end(value["pending"]["cost_observer"], clock(), calls)
                except Refused as error:
                    value["pending"]["cost_observer"] = cost.unavailable(error)
                checked = copy.deepcopy(checked)
                checked["coordinator_cost"] = cost.finish(value["pending"]["cost_observer"], checked["evidence"])
                if checkpoint: checkpoint(_save(value))
            return record(_save(value), checked, now)
        except Refused as error:
            value["state"] = "INVALIDATED"; value["decision"] = {"kind": "CONSUME_REJECTED", "reason": str(error)[:500]}
            return _save(value)
    if value["policy"]["score_scope"] == cost.SCOPE:
        value["pending"]["cost_observer"] = cost.end(value["pending"]["cost_observer"], clock(), passed.get("coordinator_calls"))
    if passed["next_action"] == "INSPECT_FAILURE":
        value["attempts"].append({"route_uid": route["uid"], "status": "EXCLUDED", "job_id": passed["job"].get("job_id"),
                                  "run_id": passed["job"].get("run_id"), "reason": passed["job"].get("state")})
        value["pending"] = None; value["state"] = "HOLD"
    else:
        value["state"] = "AWAIT_CONSUME"
    snapshot = _save(value)
    if checkpoint: checkpoint(snapshot)
    return snapshot


def record(state, wrapper, now=None):
    """Admit one verified result once; no failed/unknown record becomes learning data."""
    routes = _checked(state); value = copy.deepcopy(state); now = time.time() if now is None else _number(now, "record time")
    # Replays may arrive after the durable pending marker was cleared.  Admit
    # the exact same already-recorded evidence idempotently before requiring a
    # currently pending owner job.
    raw_evidence = wrapper.get("evidence") if isinstance(wrapper, dict) else None
    raw_cost = wrapper.get("coordinator_cost") if isinstance(wrapper, dict) else None
    if isinstance(raw_evidence, dict) and isinstance(raw_evidence.get("job_id"), str) and isinstance(raw_evidence.get("run_id"), str):
        replay_id = raw_evidence["job_id"] + ":" + raw_evidence["run_id"]
        replay_digest = digest({"evidence": raw_evidence, "coordinator_cost": raw_cost})
        for row in value["attempts"]:
            if row.get("outcome_id") == replay_id:
                legacy_worker_replay = (value["policy"]["score_scope"] == WORKER_SCOPE and raw_cost is None and
                                        row.get("outcome_digest") is None and row.get("evidence_digest") == digest(raw_evidence))
                require(row.get("outcome_digest") == replay_digest or legacy_worker_replay, "Conflicting duplicate outcome")
                return _save(value)
    pending = value.get("pending"); require(isinstance(pending, dict) and pending.get("route_uid") in routes, "No pending route to consume")
    evidence = _evidence(wrapper, routes[pending["route_uid"]])
    require(evidence["job_id"] == pending.get("job_id"), "Evidence job does not match pending operation")
    require(evidence["job_id"] not in value.get("previous_comparison", {}).get("job_ids", ()),
            "Previous comparison job cannot count as a new observation")
    # The result importer deliberately produces small, path-free evidence.  Keep
    # the complete normalized record for audit, but never permit this state file
    # to become an unbounded artifact store.
    normalized_bytes = json.dumps(evidence, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                                  allow_nan=False).encode("utf-8")
    require(len(normalized_bytes) <= 256 * 1024, "Verified evidence exceeds audit bound")
    evidence = json.loads(normalized_bytes.decode("utf-8"))
    identity = evidence["job_id"] + ":" + evidence["run_id"]; evidence_digest = digest(evidence)
    scope = value["policy"]["score_scope"]
    coordinator_cost = None
    if scope == WORKER_SCOPE:
        require(raw_cost is None, "Worker scope cannot consume coordinator timing")
        score_ms, gap_ms = _worker_score(evidence), 0.0
    else:
        require(raw_cost is not None, "Coordinator score requires coordinator timing")
        coordinator_cost = copy.deepcopy(raw_cost)
        try:
            score_ms, gap_ms = cost.validate(coordinator_cost, evidence)
        except Refused:
            value["attempts"].append({"status": "EXCLUDED", "route_uid": pending["route_uid"], "outcome_id": identity,
                                      "evidence_digest": evidence_digest,
                                      "outcome_digest": digest({"evidence": evidence, "coordinator_cost": coordinator_cost}),
                                      "job_id": evidence["job_id"], "run_id": evidence["run_id"],
                                      "reason": "COORDINATOR_COST_UNAVAILABLE", "evidence": copy.deepcopy(evidence),
                                      "coordinator_cost": coordinator_cost})
            value["pending"] = None; value["state"] = "HOLD"
            value["decision"] = {"kind": "COORDINATOR_COST_UNAVAILABLE"}
            return _save(value)
        identity_pin = coordinator_cost["identity"]
        if value["observer_epoch"] is None:
            value["observer_epoch"] = copy.deepcopy(identity_pin)
        elif value["observer_epoch"] != identity_pin:
            value["attempts"].append({"status": "EXCLUDED", "route_uid": pending["route_uid"], "outcome_id": identity,
                                      "evidence_digest": evidence_digest,
                                      "outcome_digest": digest({"evidence": evidence, "coordinator_cost": coordinator_cost}),
                                      "job_id": evidence["job_id"], "run_id": evidence["run_id"],
                                      "reason": "COORDINATOR_CLOCK_CHANGED", "evidence": copy.deepcopy(evidence),
                                      "coordinator_cost": coordinator_cost})
            value["pending"] = None; value["state"] = "HOLD"
            value["decision"] = {"kind": "COORDINATOR_CLOCK_CHANGED"}
            return _save(value)
    outcome_digest = digest({"evidence": evidence, "coordinator_cost": coordinator_cost})
    route_uid = pending["route_uid"]; epoch = _epoch(evidence)
    old = value["route_epochs"].get(route_uid)
    if old is not None and old != epoch:
        value["state"] = "INVALIDATED"; value["decision"] = {"kind": "ROUTE_EPOCH_CHANGED", "route_uid": route_uid}; return _save(value)
    value["route_epochs"][route_uid] = epoch
    value["attempts"].append({"status": "VERIFIED", "route_uid": route_uid, "outcome_id": identity, "evidence_digest": evidence_digest,
                              "outcome_digest": outcome_digest, "job_id": evidence["job_id"], "run_id": evidence["run_id"], "score_ms": score_ms,
                              "observer_gap_ms": gap_ms, "score_scope": scope, "recorded_at_epoch": now,
                              "observation_uid": evidence["allocation"].get("observation_uid"),
                              "observed_at": evidence["allocation"].get("observed_at"),
                              "evidence": copy.deepcopy(evidence), "coordinator_cost": coordinator_cost})
    value["pending"] = None; value["state"] = "READY"; _apply_decision(value)
    if len(value["attempts"]) >= value["policy"]["max_attempts"] and value["state"] == "READY": value["state"] = "EXHAUSTED"
    return _save(value)


def follow_up(previous, loop_id, max_attempts, max_wall_seconds, now=None):
    """Use a reproduced route choice as the baseline of a fresh comparison."""
    if __package__:
        from .route_review import review
    else:
        from route_review import review
    require(loop_id != previous.get("loop_id"), "Follow-up needs a new loop ID")
    result = review(previous)
    require(result["status"] == "REPRODUCED" and result["selected_route_uid"] is not None,
            "Previous comparison has no reproduced final selection")
    require(previous["owner_source_pins"], "Previous comparison has no owner source pins")
    routes = {r["uid"]: r for r in previous["routes"]}
    baseline = routes.pop(result["selected_route_uid"])
    challenger, = routes.values()
    policy = {**previous["policy"], "max_attempts":max_attempts, "max_wall_seconds":max_wall_seconds}
    state = init(loop_id, baseline, challenger, policy, now)
    state["owner_source_pins"] = copy.deepcopy(previous["owner_source_pins"])
    state["previous_comparison"] = {"loop_id":previous["loop_id"], "state_digest":previous["state_digest"],
                                    "decision":result["replayed_decision"]["kind"],
                                    "selected_route_uid":baseline["uid"],
                                    "job_ids":[row["job_id"] for row in previous["attempts"]],
                                    "review_program_sha256":result["review_program_sha256"]}
    return _save(state)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__); commands = parser.add_subparsers(dest="command", required=True)
    init_p = commands.add_parser("init")
    for name in ("loop-id", "baseline-bundle", "challenger-bundle", "state") : init_p.add_argument("--" + name, required=True)
    init_p.add_argument("--max-attempts", type=int, default=8); init_p.add_argument("--max-wall-seconds", type=float, default=1800)
    init_p.add_argument("--min-gain-ms", type=float, default=5); init_p.add_argument("--min-gain-fraction", type=float, default=0)
    init_p.add_argument("--regression-ms", type=float, default=0); init_p.add_argument("--regression-fraction", type=float, default=0)
    init_p.add_argument("--score-scope", choices=(WORKER_SCOPE, cost.SCOPE), default=WORKER_SCOPE)
    follow = commands.add_parser("follow-up", help="Prepare a new comparison from a reproduced prior decision")
    for name in ("prior-state", "loop-id", "state"):
        follow.add_argument("--" + name, required=True)
    follow.add_argument("--max-attempts", type=int, required=True)
    follow.add_argument("--max-wall-seconds", type=float, required=True)
    step_p = commands.add_parser("step"); step_p.add_argument("--owner", required=True); step_p.add_argument("--state", required=True); step_p.add_argument("--operations-root", required=True)
    status_p = commands.add_parser("status"); status_p.add_argument("--state", required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "init":
            policy = {"max_attempts": args.max_attempts, "max_wall_seconds": args.max_wall_seconds, "min_gain_ms": args.min_gain_ms,
                      "min_gain_fraction": args.min_gain_fraction, "regression_ms": args.regression_ms, "regression_fraction": args.regression_fraction,
                      "score_scope": args.score_scope}
            baseline, challenger = load(args.baseline_bundle), load(args.challenger_bundle)
            state_path = Path(args.state).absolute()
            with locked(state_path):
                require(not state_path.exists(), "Feedback state already exists")
                result = init(args.loop_id, {"uid": "baseline", "bundle": baseline}, {"uid": "challenger", "bundle": challenger}, policy)
                atomic(state_path, result)
        elif args.command == "follow-up":
            state_path = Path(args.state).absolute()
            with locked(state_path):
                require(not state_path.exists(), "Feedback state already exists")
                result = follow_up(load(args.prior_state), args.loop_id, args.max_attempts, args.max_wall_seconds)
                atomic(state_path, result)
        elif args.command == "step":
            state_path = Path(args.state).absolute()
            with locked(state_path):
                result = step(load(state_path), args.owner, args.operations_root, checkpoint=lambda value: atomic(state_path, value))
                atomic(state_path, result)
        else:
            result = load(args.state)
            _checked(result)
        print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False)); return 0
    except (Refused, OSError, KeyError, TypeError, ValueError) as error:
        print(json.dumps({"status": "BLOCKED", "reason": str(error)}, ensure_ascii=False)); return 2


if __name__ == "__main__": raise SystemExit(main())
