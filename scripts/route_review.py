"""Rebuild a corpus route decision from its pinned inputs and saved worker receipts."""

try:
    from . import rebalance_feedback_loop as loop
    from .resource_judgment import compiled_program
except ImportError:
    import rebalance_feedback_loop as loop
    from resource_judgment import compiled_program


FINAL = {"HOLD", "ROUTE_COMMITTED", "ROUTE_ROLLED_BACK"}


def review(state):
    routes = loop._checked(state)
    baseline = state["baseline_route_uid"]
    challenger = next(route for uid, route in routes.items() if uid != baseline)
    replay = loop.init(state["loop_id"], routes[baseline], challenger, state["policy"], state["created_at_epoch"])
    schedule = loop._schedule(replay)
    verified = []
    jobs = set(state.get("previous_comparison", {}).get("job_ids", []))
    excluded = None
    for index, row in enumerate(state["attempts"]):
        loop.require(replay["state"] == "READY", "Attempt follows a completed comparison")
        route = schedule[index]
        loop.require(row["route_uid"] == route, "Attempt does not follow the pinned comparison order")
        if row["status"] == "EXCLUDED":
            loop.require(index == len(state["attempts"]) - 1 and state["state"] == "HOLD", "Unexpected excluded attempt")
            excluded = {"route_uid": route, "reason": row["reason"]}
            break
        loop.require(row["status"] == "VERIFIED", "Unknown attempt status")
        loop.require(row["job_id"] not in jobs, "Owner job appears more than once")
        jobs.add(row["job_id"])
        evidence = row["evidence"]
        wrapper = {"schema": "omc-rebalance-workload-consume/1", "status": "VERIFIED",
                   "evidence": evidence, "coordinator_cost": row.get("coordinator_cost")}
        replay["pending"] = {"job_id": row["job_id"], "route_uid": route}
        replay = loop.record(loop._save(replay), wrapper, now=row["recorded_at_epoch"])
        loop.require(len(replay["attempts"]) == index + 1 and replay["attempts"][-1]["status"] == "VERIFIED",
                     "Repeated outcome, changed node or incomparable timing")
        actual = replay["attempts"][-1]
        # Early worker-only ledgers predate the combined outcome digest and observer timing fields.
        legacy = state["policy"]["score_scope"] == loop.WORKER_SCOPE and "outcome_digest" not in row
        for key in ("outcome_id", "run_id", "evidence_digest", "score_scope", "score_ms",
                    "observation_uid", "observed_at", "outcome_digest", "observer_gap_ms"):
            if legacy and key in ("outcome_digest", "observer_gap_ms") and key not in row:
                continue
            loop.require(row[key] == actual[key], "Saved attempt differs from receipt: " + key)
        verified.append({"route_uid": route, "outcome_id": actual["outcome_id"], "score_ms": actual["score_ms"]})

    loop.require(state["route_epochs"] == replay["route_epochs"] and
                 state.get("observer_epoch") == replay.get("observer_epoch"), "Saved measurement epochs differ")
    decision = replay["decision"]
    complete = replay["state"] in FINAL
    loop.require(state["active_route_uid"] == replay["active_route_uid"], "Saved selected route differs")
    if complete:
        loop.require(state["pending"] is None and state["state"] == replay["state"], "Saved terminal state differs")
        saved = state["decision"]
        legacy_decision = (state["policy"]["score_scope"] == loop.WORKER_SCOPE and isinstance(saved, dict)
                           and set(saved) == {"kind", "gains_ms"})
        expected = {key: decision[key] for key in saved} if legacy_decision else decision
        loop.require(saved == expected, "Saved decision differs from replay")
    else:
        loop.require(state["state"] not in {"ROUTE_COMMITTED", "ROUTE_ROLLED_BACK"}, "Incomplete route comparison")
        loop.require(excluded is not None or state["state"] != "HOLD",
                     "Recorded hold lacks a completed comparison or exclusion")
    program_sha = compiled_program()[0]
    if "decision_program_sha256" in state:
        loop.require(state["decision_program_sha256"] == program_sha, "Recorded decision program revision differs")
    return {"schema": "omc-route-review/1", "status": "REPRODUCED" if complete else "INCOMPLETE",
            "loop_id": state["loop_id"], "state_digest": state["state_digest"],
            "semantic_context_digest": state["semantic_context_digest"], "policy": state["policy"],
            "recorded_state": state["state"], "verified_attempts": verified, "excluded": excluded,
            "recorded_program_sha256": state.get("decision_program_sha256"), "review_program_sha256": program_sha,
            "recorded_decision": state["decision"], "replayed_decision": decision,
            "selected_route_uid": replay["active_route_uid"] if complete else None}
