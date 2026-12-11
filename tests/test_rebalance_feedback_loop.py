import copy
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import rebalance_feedback_loop as loop
import rebalance_cost as cost
from route_review import review


def bundle(template, mode):
    context = {"usl_graph": {"schema": "usl-resource-graph/v1"}, "hswm_read_set": {"pin": "same"}}
    value = {"schema": "omc-rebalance-workload-bundle/1", "template": template, "data_mode": mode,
             "input": {"path": "/tmp/" + mode, "sha256": "a" * 64, "size_bytes": 10}, "semantic_context": context,
             "semantic_context_digest": loop.digest(context), "expected_result": {"schema": "research-corpus-audit/1"},
             "source_documents": [{"uid": "source:a"}]}
    value["bundle_digest"] = loop.digest(value)
    return value


def policy():
    return {"max_attempts": 8, "max_wall_seconds": 99, "min_gain_ms": 5.0, "min_gain_fraction": 0.0,
            "regression_ms": 5.0, "regression_fraction": 0.0, "score_scope": "WORKER_PHASES_ONLY"}


def coordinator_policy():
    value = policy()
    value["score_scope"] = cost.SCOPE
    return value


def clock(ns, boot="boot-observer"):
    return {"ns": ns, "identity": {"boot_id": boot, "time_namespace": "time:[1]", "clock": "monotonic_ns",
                                      "implementation": "clock_gettime(CLOCK_MONOTONIC)",
                                      "source_pins": {name: "a" * 64 for name in cost.SOURCE_FILES}}}


class FeedbackLoopTests(unittest.TestCase):
    def setUp(self):
        self.original = loop.workload.validate_bundle
        loop.workload.validate_bundle = lambda value: None
        self.state = loop.init("loop-a", {"uid": "baseline", "bundle": bundle("research-corpus-audit/v1", "stream")},
                               {"uid": "challenger", "bundle": bundle("dgx-research-corpus-audit/v1", "inline")}, policy(), now=1)

    def tearDown(self): loop.workload.validate_bundle = self.original

    def wrapper(self, state, route_uid, index, score):
        route = next(row for row in state["routes"] if row["uid"] == route_uid)
        b = route["bundle"]
        state = copy.deepcopy(state)
        state["pending"] = {"route_uid": route_uid, "job_id": "job-" + str(index)}
        state["state"] = "AWAIT_CONSUME"; state = loop._save(state)
        phases = {"wait": score / 1000.0, "stage": 0.0, "run": 0.0, "verify": 0.0}
        evidence = {"schema": "omc-rebalance-workload-evidence/1", "status": "VERIFIED", "workload_uid": "work:a",
                    "job_id": "job-" + str(index), "run_id": "run-" + str(index), "reservation_id": "res-" + str(index),
                    "template": b["template"], "data_mode": b["data_mode"], "input": {"sha256": "a" * 64, "size_bytes": 10},
                    "result": b["expected_result"], "code_sha256": "c" * 64, "module_sha256": {"m": "d" * 64}, "limits": {"x": 1},
                    "duration_seconds": score / 1000.0, "phase_seconds": phases, "phase_scope": loop.PHASE_SCOPE,
                    "workload_timings_seconds": {"run": 0.0, "stage": 0.0, "total": 0.0},
                    "allocation": {"host_uid": "host:" + route_uid, "profile_uid": "profile:" + route_uid,
                                   "domains": [{"uid": "domain:" + route_uid}], "observation_uid": "obs:" + route_uid, "observed_at": "t"},
                    "release_proof": {"state": "SUCCEEDED", "reservation_active": False, "termination_confirmed": True},
                    "semantic_context_digest": b["semantic_context_digest"], "execution_performed": True,
                    "placement_executed": False, "admission_grant": "NONE", "policy_sha256": "e" * 64, "boot_id": "boot:" + route_uid}
        return state, {"schema": "omc-rebalance-workload-consume/1", "status": "VERIFIED", "evidence": evidence}

    def admit(self, state, route_uid, index, score):
        state, value = self.wrapper(state, route_uid, index, score)
        return loop.record(state, value, now=index)

    def coordinator_wrapper(self, state, route_uid, index, elapsed_ms, gap_ms=0, boot="boot-observer"):
        state, value = self.wrapper(state, route_uid, index, 1)
        started = index * 1_000_000
        observer = cost.begin(None, clock(started, boot))
        active = max(1, int((elapsed_ms - gap_ms) * 1_000_000))
        observer = cost.end(observer, clock(started + active, boot), {"show": {"count": 1, "elapsed_ns": 1, "errors": 0}})
        if gap_ms:
            observer = cost.begin(observer, clock(started + active + int(gap_ms * 1_000_000), boot))
            observer = cost.end(observer, clock(started + int(elapsed_ms * 1_000_000), boot), {"show": {"count": 1, "elapsed_ns": 1, "errors": 0}})
        value["coordinator_cost"] = cost.finish(observer, value["evidence"])
        return state, value

    def coordinator_admit(self, state, route_uid, index, elapsed_ms, gap_ms=0, boot="boot-observer"):
        state, value = self.coordinator_wrapper(state, route_uid, index, elapsed_ms, gap_ms, boot)
        return loop.record(state, value, now=index)

    def test_abba_then_regression_restores_baseline_without_placement(self):
        state = self.state
        for index, (route, score) in enumerate((("baseline", 20), ("challenger", 10), ("challenger", 10), ("baseline", 20)), 1):
            state = self.admit(state, route, index, score)
        self.assertEqual(state["active_route_uid"], "baseline")
        self.assertEqual(state["decision"]["kind"], "CHALLENGER_PENDING_CONFIRMATION")
        self.assertIsNone(review(state)["selected_route_uid"])
        for index, (route, score) in enumerate((("challenger", 30), ("baseline", 20), ("baseline", 20), ("challenger", 30)), 5):
            state = self.admit(state, route, index, score)
        self.assertEqual(state["state"], "ROUTE_ROLLED_BACK")
        self.assertEqual(review(state)["selected_route_uid"], "baseline")
        self.assertEqual(state["active_route_uid"], "baseline")
        self.assertEqual(len(state["attempts"]), 8)

    def test_confirmed_eight_sample_cohort_activates_challenger(self):
        state = self.state
        for index, (route, score) in enumerate((("baseline", 20), ("challenger", 10), ("challenger", 10), ("baseline", 20),
                                                 ("challenger", 10), ("baseline", 20), ("baseline", 20), ("challenger", 10)), 1):
            state = self.admit(state, route, index, score)
        self.assertEqual(state["state"], "ROUTE_COMMITTED")
        self.assertEqual(state["active_route_uid"], "challenger")
        self.assertEqual(state["decision"]["kind"], "CHALLENGER_CONFIRMED")
        self.assertEqual(review(state)["selected_route_uid"], "challenger")

    def test_follow_up_uses_reproduced_selection_and_starts_with_no_old_jobs(self):
        state = loop._save({**self.state, "owner_source_pins":{"owner":"r1"}})
        scores = (20,10,10,20,10,20,20,10)
        for index, (uid, score) in enumerate(zip(loop._schedule(state), scores), 1):
            state = self.admit(state, uid, index, score)
            if index == 4:
                with self.assertRaisesRegex(loop.Refused, "no reproduced final"):
                    loop.follow_up(state, "again", 4, 60, now=10)
        original = copy.deepcopy(state)
        fresh = loop.follow_up(state, "again", 4, 60, now=10)
        self.assertEqual((fresh["baseline_route_uid"], fresh["attempts"], fresh["pending"]), ("challenger", [], None))
        self.assertEqual(fresh["previous_comparison"]["state_digest"], state["state_digest"])
        self.assertEqual(fresh["policy"], {**state["policy"], "max_attempts":4, "max_wall_seconds":60})
        with self.assertRaisesRegex(loop.Refused, "Previous comparison job"):
            self.admit(fresh, "challenger", 1, 10)
        damaged = loop._save({**state, "decision_program_sha256":"0"*64})
        with self.assertRaisesRegex(loop.Refused, "program revision differs"):
            loop.follow_up(damaged, "again", 4, 60)
        with self.assertRaisesRegex(loop.Refused, "new loop ID"):
            loop.follow_up(state, state["loop_id"], 4, 60, now=10)
        calls = []
        def run(owner, path, b, key):
            calls.append((key,b["bundle_digest"]))
            return {"job":{"job_id":"fresh-job"}, "next_action":"SHOW"}
        with tempfile.TemporaryDirectory() as tmp:
            stale = copy.deepcopy(fresh)
            stale["previous_comparison"]["review_program_sha256"] = "0"*64
            invalid = loop.step(loop._save(stale), "owner", tmp, now=11, run=run)
            self.assertEqual((invalid["decision"]["kind"], calls), ("DECISION_PROGRAM_CHANGED", []))
            invalid = loop.step(fresh, "owner", tmp, now=11, source_pins=lambda _: {"owner":"r2"}, run=run)
            self.assertEqual((invalid["state"], calls), ("INVALIDATED", []))
            waiting = loop.step(fresh, "owner", tmp, now=11, source_pins=lambda _: {"owner":"r1"}, run=run)
            self.assertEqual(waiting["pending"]["route_uid"], "challenger")
            self.assertEqual(calls, [("again-1", state["routes"][1]["bundle_digest"])])
        self.assertEqual(state, original)

    def test_review_rejects_inconsistent_history_even_with_a_new_state_digest(self):
        state = self.state
        for index, route in enumerate(("baseline", "challenger", "challenger", "baseline"), 1):
            state = self.admit(state, route, index, 20)
        damaged = copy.deepcopy(state)
        damaged["attempts"][-1]["evidence"]["boot_id"] = "rebooted"
        with self.assertRaisesRegex(loop.Refused, "changed node"):
            review(loop._save(damaged))
        damaged = copy.deepcopy(state)
        damaged["attempts"][2] = damaged["attempts"][1]
        with self.assertRaisesRegex(loop.Refused, "more than once"):
            review(loop._save(damaged))
        damaged = copy.deepcopy(state)
        damaged["attempts"][0]["score_ms"] += 1
        with self.assertRaisesRegex(loop.Refused, "score_ms"):
            review(loop._save(damaged))
        damaged = copy.deepcopy(state)
        damaged["decision"]["kind"] = "CHALLENGER_CONFIRMED"
        with self.assertRaisesRegex(loop.Refused, "decision differs"):
            review(loop._save(damaged))

        legacy = copy.deepcopy(state)
        for row in legacy["attempts"]:
            del row["outcome_digest"], row["observer_gap_ms"], row["coordinator_cost"]
        legacy["decision"] = {k: state["decision"][k] for k in ("kind", "gains_ms")}
        self.assertEqual(review(loop._save(legacy))["status"], "REPRODUCED")

    def test_epoch_change_invalidates_and_duplicate_is_idempotent(self):
        state, value = self.wrapper(self.state, "baseline", 1, 20)
        first = loop.record(state, value, now=1)
        self.assertEqual(loop.record(first, value, now=2)["attempts"], first["attempts"])
        self.assertEqual(first["attempts"][0]["observation_uid"], "obs:baseline")
        self.assertEqual(first["attempts"][0]["observed_at"], "t")
        self.assertEqual(first["attempts"][0]["evidence"], value["evidence"])
        state, changed = self.wrapper(first, "baseline", 2, 20)
        changed["evidence"]["boot_id"] = "new-boot"
        self.assertEqual(loop.record(state, changed, now=2)["state"], "INVALIDATED")

    def test_conflicting_replay_refused_and_capacity_shape_change_invalidates(self):
        state, value = self.wrapper(self.state, "baseline", 1, 20)
        first = loop.record(state, value, now=1)
        conflicting = copy.deepcopy(value); conflicting["evidence"]["phase_seconds"]["wait"] = 0.021
        with self.assertRaisesRegex(loop.Refused, "Conflicting duplicate"):
            loop.record(first, conflicting, now=2)
        state, changed = self.wrapper(first, "baseline", 2, 20)
        changed["evidence"]["allocation"]["domains"][0]["kind"] = "different-capacity-shape"
        self.assertEqual(loop.record(state, changed, now=2)["state"], "INVALIDATED")

    def test_hysteresis_retains_baseline_and_context_bytes_are_immutable(self):
        state = self.state
        for index, (route, score) in enumerate((("baseline", 20), ("challenger", 16), ("challenger", 16), ("baseline", 20)), 1):
            state = self.admit(state, route, index, score)
        self.assertEqual(state["state"], "HOLD"); self.assertEqual(state["active_route_uid"], "baseline")
        tampered = copy.deepcopy(self.state); tampered["semantic_context"]["hswm_read_set"]["pin"] = "mutated"; tampered = loop._save(tampered)
        with self.assertRaisesRegex(loop.Refused, "semantic context"):
            loop._checked(tampered)

    def test_unknown_resumes_same_pending_job_and_failure_holds(self):
        calls = []
        def run(owner, path, selected, key):
            calls.append((str(path), key)); return {"job": {"job_id": "job-x", "state": "UNKNOWN"}, "next_action": "RECONCILE_SAME_JOB"}
        with tempfile.TemporaryDirectory() as temp:
            first = loop.step(self.state, "/owner", temp, now=2, run=run, consume=None, source_pins=lambda root: {"pin": "a"})
            second = loop.step(first, "/owner", temp, now=3, run=run, consume=None, source_pins=lambda root: {"pin": "a"})
        self.assertEqual(calls[0], calls[1]); self.assertEqual(len(second["attempts"]), 0)
        def failed(owner, path, selected, key): return {"job": {"job_id": "job-f", "state": "FAILED", "run_id": "run-f"}, "next_action": "INSPECT_FAILURE"}
        held = loop.step(self.state, "/owner", "/tmp/ops", now=2, run=failed, consume=None, source_pins=lambda root: {"pin": "a"})
        self.assertEqual(held["state"], "HOLD"); self.assertEqual(held["attempts"][0]["status"], "EXCLUDED")
        self.assertEqual(review(held)["status"], "INCOMPLETE")

    def test_success_step_consumes_once_and_records_verified_outcome(self):
        _, verified = self.wrapper(self.state, "baseline", 1, 20)
        def run(owner, path, selected, key):
            return {"job": {"job_id": "job-1", "state": "SUCCEEDED"}, "next_action": "CONSUME"}
        result = loop.step(self.state, "/owner", "/tmp/ops", now=2, run=run, consume=lambda *args: verified, source_pins=lambda root: {"pin": "a"})
        self.assertEqual(result["attempts"][0]["status"], "VERIFIED")
        self.assertIsNone(result["pending"])

    def test_source_pin_drift_invalidates_before_another_owner_call(self):
        calls = []
        def run(*args): calls.append(args); raise AssertionError("must not execute")
        frozen = copy.deepcopy(self.state); frozen["owner_source_pins"] = {"policy": "old"}; frozen = loop._save(frozen)
        result = loop.step(frozen, "/owner", "/tmp/ops", now=2, run=run, consume=None, source_pins=lambda root: {"policy": "new"})
        self.assertEqual(result["state"], "INVALIDATED"); self.assertEqual(calls, [])

    def test_pending_unknown_survives_wall_deadline_and_consume_failure_invalidates(self):
        calls = []
        def unknown(owner, path, selected, key):
            calls.append(key); return {"job": {"job_id": "job-x", "state": "UNKNOWN"}, "next_action": "RECONCILE_SAME_JOB"}
        state = loop.step(self.state, "/owner", "/tmp/ops", now=2, run=unknown, consume=None, source_pins=lambda root: {"p": "1"})
        resumed = loop.step(state, "/owner", "/tmp/ops", now=999, run=unknown, consume=None, source_pins=lambda root: {"p": "1"})
        self.assertEqual(calls, ["loop-a-1", "loop-a-1"]); self.assertEqual(resumed["state"], "AWAIT_CONSUME")
        def succeeded(owner, path, selected, key): return {"job": {"job_id": "job-1", "state": "SUCCEEDED"}, "next_action": "CONSUME"}
        failed = loop.step(self.state, "/owner", "/tmp/ops", now=2, run=succeeded,
                           consume=lambda *args: (_ for _ in ()).throw(loop.Refused("bad artifact")), source_pins=lambda root: {"p": "1"})
        self.assertEqual(failed["state"], "INVALIDATED"); self.assertEqual(failed["decision"]["kind"], "CONSUME_REJECTED")

    def test_coordinator_scope_uses_whole_observation_and_gap_guard(self):
        state = loop.init("loop-observed", {"uid": "baseline", "bundle": bundle("research-corpus-audit/v1", "stream")},
                          {"uid": "challenger", "bundle": bundle("dgx-research-corpus-audit/v1", "inline")}, coordinator_policy(), now=1)
        for index, (route, elapsed) in enumerate((("baseline", 100), ("challenger", 90), ("challenger", 90), ("baseline", 100)), 1):
            state = self.coordinator_admit(state, route, index, elapsed, gap_ms=10)
        self.assertEqual(state["state"], "HOLD")
        self.assertEqual(state["decision"]["kind"], "BASELINE_RETAINED")
        self.assertEqual(state["decision"]["raw_gains_ms"], [10.0, 10.0])
        self.assertEqual(state["decision"]["uncertainty_ms"], [20.0, 20.0])
        self.assertEqual(review(state)["replayed_decision"]["uncertainty_ms"], [20.0, 20.0])
        self.assertEqual(state["attempts"][0]["score_ms"], 100.0)
        self.assertEqual(state["attempts"][0]["observer_gap_ms"], 10.0)

    def test_coordinator_scope_rejects_mixed_timing_and_clock_epoch(self):
        state = loop.init("loop-observed", {"uid": "baseline", "bundle": bundle("research-corpus-audit/v1", "stream")},
                          {"uid": "challenger", "bundle": bundle("dgx-research-corpus-audit/v1", "inline")}, coordinator_policy(), now=1)
        pending, plain = self.wrapper(state, "baseline", 1, 1)
        with self.assertRaisesRegex(loop.Refused, "requires coordinator"):
            loop.record(pending, plain, now=1)
        state = self.coordinator_admit(state, "baseline", 1, 20)
        pending, changed = self.coordinator_wrapper(state, "baseline", 2, 20, boot="boot-changed")
        result = loop.record(pending, changed, now=2)
        self.assertEqual(result["state"], "HOLD")
        self.assertEqual(result["attempts"][-1]["status"], "EXCLUDED")

    def test_coordinator_unavailable_cost_excludes_verified_evidence_and_holds(self):
        state = loop.init("loop-observed", {"uid": "baseline", "bundle": bundle("research-corpus-audit/v1", "stream")},
                          {"uid": "challenger", "bundle": bundle("dgx-research-corpus-audit/v1", "inline")}, coordinator_policy(), now=1)
        pending, value = self.wrapper(state, "baseline", 1, 1)
        value["coordinator_cost"] = cost.finish(cost.unavailable("crashed open pass"), value["evidence"])
        result = loop.record(pending, value, now=1)
        self.assertEqual(result["state"], "HOLD")
        self.assertEqual(result["attempts"][0]["status"], "EXCLUDED")
        self.assertEqual(result["attempts"][0]["evidence"], value["evidence"])

    def test_coordinator_replay_binds_the_timing_record(self):
        state = loop.init("loop-observed", {"uid": "baseline", "bundle": bundle("research-corpus-audit/v1", "stream")},
                          {"uid": "challenger", "bundle": bundle("dgx-research-corpus-audit/v1", "inline")}, coordinator_policy(), now=1)
        pending, value = self.coordinator_wrapper(state, "baseline", 1, 20)
        recorded = loop.record(pending, value, now=1)
        self.assertEqual(loop.record(recorded, value, now=2)["attempts"], recorded["attempts"])
        changed = copy.deepcopy(value)
        changed["coordinator_cost"]["elapsed_ns"] += 1
        changed["coordinator_cost"]["cost_digest"] = loop.digest({k: v for k, v in changed["coordinator_cost"].items() if k != "cost_digest"})
        with self.assertRaisesRegex(loop.Refused, "Conflicting duplicate"):
            loop.record(recorded, changed, now=2)
        missing = copy.deepcopy(value); missing.pop("coordinator_cost")
        with self.assertRaisesRegex(loop.Refused, "Conflicting duplicate"):
            loop.record(recorded, missing, now=2)

    def test_existing_operation_or_bad_call_timing_excludes_cost_but_preserves_evidence(self):
        state = loop.init("loop-observed", {"uid": "baseline", "bundle": bundle("research-corpus-audit/v1", "stream")},
                          {"uid": "challenger", "bundle": bundle("dgx-research-corpus-audit/v1", "inline")}, coordinator_policy(), now=1)
        _, verified = self.wrapper(state, "baseline", 1, 1)
        with tempfile.TemporaryDirectory() as temp:
            operation = Path(temp) / "old-operation.json"; operation.write_text("{}")
            pending = copy.deepcopy(state)
            pending["pending"] = {"route_uid": "baseline", "operation_path": str(operation), "key": "loop-observed-1"}
            pending["state"] = "RUNNING"; pending = loop._save(pending)
            result = loop.step(pending, "/owner", temp, now=2,
                               run=lambda *args: {"job": {"job_id": "job-1", "state": "SUCCEEDED"}, "next_action": "CONSUME", "coordinator_calls": {}},
                               consume=lambda *args: verified, source_pins=lambda root: {"pin": "a"}, clock=lambda: clock(1000))
        self.assertEqual(result["state"], "HOLD")
        self.assertEqual(result["attempts"][0]["reason"], "COORDINATOR_COST_UNAVAILABLE")
        state = loop.init("loop-observed-b", {"uid": "baseline", "bundle": bundle("research-corpus-audit/v1", "stream")},
                          {"uid": "challenger", "bundle": bundle("dgx-research-corpus-audit/v1", "inline")}, coordinator_policy(), now=1)
        result = loop.step(state, "/owner", "/tmp/ops", now=2,
                           run=lambda *args: {"job": {"job_id": "job-1", "state": "SUCCEEDED"}, "next_action": "CONSUME",
                                              "coordinator_calls": {"show": {"count": 1, "elapsed_ns": None, "errors": 0}}},
                           consume=lambda *args: verified, source_pins=lambda root: {"pin": "a"}, clock=lambda: clock(1000))
        self.assertEqual(result["state"], "HOLD")
        self.assertEqual(result["attempts"][0]["reason"], "COORDINATOR_COST_UNAVAILABLE")


if __name__ == "__main__": unittest.main()
