import copy
from contextlib import nullcontext
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import rebalance_finalize as finalizer
import rebalance_learning as learning
import rebalance_memory as memory
import rebalance as planner
from placement import atomic, digest


def histories():
    return learning.empty_history(), memory.empty_history()


def plan_and_result(duration_history, memory_history, operation="finish-1", duration=30.0, peak=200):
    identity = {"workload_uid": "work:a", "workload_revision": "r1", "profile_uid": "p1",
                "runtime_identity": "worker-r1", "hardware_identity": "sha256:" + "2" * 64,
                "semantic_context_digest": "sha256:" + "1" * 64,
                "source_pins": {"worker": "sha256:" + "3" * 64}}
    domain = {"uid": "memory:host:a:cgroup", "kind": "RAM"}
    prediction = {"profile_key": "profile:a", "base_ms": 10.0,
                  "features": [1.0, 0.1, 0.2, 0.3]}
    plan = {"schema": "omc-rebalance-plan/1", "registry_digest": "registry",
            "state_digest": "state", "semantic_context_digest": "semantic",
            "history_digest": digest(duration_history), "memory_history_digest": digest(memory_history),
            "moves": [{"workload_uid": "work:a"}],
            "metrics": {"predictions": {"work:a": prediction},
                        "memory_predictions": {"work:a": {"host_memory_bytes": 100,
                            "gpu_memory_bytes": 0, "status": "CONFIGURED", "domains": [{
                                "identity": identity, "domain": domain, "owner_minimum_bytes": 100}]}}}}
    plan["plan_digest"] = digest(plan)
    result = {"schema": "omc-rebalance-runtime-result/1", "status": "COMPLETE", "operation": operation,
              "plan_digest": plan["plan_digest"], "registry_digest": "registry", "previous_state_digest": "state",
              "semantic_context_digest": "semantic", "history_digest": digest(duration_history),
              "memory_history_digest": digest(memory_history), "predictions": plan["metrics"]["predictions"],
              "measurements": [{"workload_uid": "work:a", "duration_ms": duration, "verified": True}],
              "memory_peaks": [{"workload_uid": "work:a", "identity": identity, "domain": domain,
                                "interval": "COMPLETE", "kind": "PEAK_BYTES", "bytes": peak, "verified": True}]}
    return plan, result


class FinalizeTests(unittest.TestCase):
    def setUp(self):
        self.duration, self.memory = histories()
        self.feedback = finalizer.empty_feedback(self.duration, self.memory)

    def test_commits_both_histories_once_and_is_idempotent(self):
        plan, result = plan_and_result(self.duration, self.memory)
        updated = finalizer.finalize(self.feedback, plan, result)
        self.assertEqual(updated["generation"], 1)
        self.assertEqual(len(updated["duration_history"]["rows"]), 1)
        self.assertEqual(len(updated["memory_history"]["rows"]), 1)
        self.assertEqual(finalizer.finalize(updated, plan, result), updated)

    def test_atomic_publish_replay_after_crash_is_exactly_once(self):
        plan, result = plan_and_result(self.duration, self.memory)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "feedback.json"
            atomic(path, self.feedback)
            original_lock = finalizer.locked
            finalizer.locked = lambda path: nullcontext()
            try:
                published = finalizer.commit(path, plan, result)
                # Simulate restart after the replacement write but before the
                # caller could receive a success response.
                replayed = finalizer.commit(path, plan, result)
            finally:
                finalizer.locked = original_lock
            self.assertEqual(replayed, published)
            self.assertEqual(json.loads(path.read_text()), published)

    def test_memory_failure_cannot_change_persisted_duration_history(self):
        plan, result = plan_and_result(self.duration, self.memory)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "feedback.json"
            atomic(path, self.feedback)
            original, original_lock = finalizer.memory.record_result, finalizer.locked
            finalizer.memory.record_result = lambda *args: (_ for _ in ()).throw(memory.Refused("synthetic memory failure"))
            finalizer.locked = lambda path: nullcontext()
            try:
                with self.assertRaisesRegex(memory.Refused, "synthetic"):
                    finalizer.commit(path, plan, result)
            finally:
                finalizer.memory.record_result, finalizer.locked = original, original_lock
            self.assertEqual(json.loads(path.read_text()), self.feedback)

    def test_conflicting_replay_and_stale_prior_history_are_refused(self):
        plan, result = plan_and_result(self.duration, self.memory)
        updated = finalizer.finalize(self.feedback, plan, result)
        conflicting = copy.deepcopy(result)
        conflicting["measurements"][0]["duration_ms"] = 31.0
        with self.assertRaisesRegex(finalizer.Refused, "conflicting replay"):
            finalizer.finalize(updated, plan, conflicting)
        stale_plan, stale_result = plan_and_result(self.duration, self.memory, "finish-2")
        with self.assertRaisesRegex(finalizer.Refused, "history changed"):
            finalizer.finalize(updated, stale_plan, stale_result)
        forged_state = copy.deepcopy(updated)
        forged_state["commits"][-1]["duration_history_digest"] = "sha256:" + "0" * 64
        with self.assertRaisesRegex(finalizer.Refused, "latest commit"):
            finalizer.validate_feedback(forged_state)

    def test_replay_of_an_older_published_operation_never_rolls_back_newer_state(self):
        first_plan, first_result = plan_and_result(self.duration, self.memory, "finish-1")
        first = finalizer.finalize(self.feedback, first_plan, first_result)
        second_plan, second_result = plan_and_result(first["duration_history"], first["memory_history"], "finish-2")
        second = finalizer.finalize(first, second_plan, second_result)
        self.assertEqual(finalizer.finalize(second, first_plan, first_result), second)

    def test_planner_inputs_replace_memory_history_and_supply_duration_history(self):
        plan, result = plan_and_result(self.duration, self.memory)
        updated = finalizer.finalize(self.feedback, plan, result)
        source_registry = {"schema": "registry", "memory_history": memory.empty_history(), "other": {"x": 1}}
        history, derived = finalizer.planner_inputs(source_registry, updated)
        self.assertEqual(history, updated["duration_history"])
        self.assertEqual(derived["memory_history"], updated["memory_history"])
        self.assertEqual(source_registry["memory_history"], memory.empty_history())
        self.assertEqual(digest(history), updated["commits"][-1]["duration_history_digest"])
        self.assertEqual(digest(derived["memory_history"]), updated["commits"][-1]["memory_history_digest"])

    def test_next_real_plan_pins_both_histories_from_feedback(self):
        # Keep the fixture local: this is the smallest registered cluster that
        # reaches make_plan without any owner adapter or external workload.
        context = {"usl_graph": {"schema": "usl-resource-graph/v1", "resources": [{"id": "r", "roles": [], "locator": "owner://r"}]},
                   "hswm_read_set": {}}
        hosts = []
        observations = {}
        for uid in ("a", "b"):
            host = "host:" + uid; gpu = "GPU-" + uid
            hosts.append({"uid": host, "boot_id": "boot-" + uid, "cpu_reserve_millicores": 1,
                          "memory_reserve_bytes": 1, "gpu_reserve_bytes": 1, "memory_topology": "DISCRETE",
                          "gpus": [{"uuid": gpu, "features": ["cuda"], "numa_node": 0}]})
            observations[host] = {"schema": "omc-rebalance-observation/1", "status": "OBSERVED", "host_uid": host,
                "boot_id": "boot-" + uid, "observed_at_epoch": 10.0, "ttl_seconds": 60,
                "cpu": {"status": "OBSERVED", "capacity_millicores": 1000, "available_millicores": 1000},
                "memory": {"status": "OBSERVED", "available_bytes": 1000},
                "admission": {"cpu": "OWNER_SCHEDULABLE", "memory": "OWNER_SCHEDULABLE"},
                "gpus": [{"uuid": gpu, "capacity_bytes": 1000, "available_bytes": 1000, "allocation_state": "OWNER_ALLOCATABLE"}],
                "numa": [{"node": 0, "available_bytes": 1000, "available_millicores": 1000}],
                "topology": {"coverage": "REGISTERED_DIRECTED_LINKS_ONLY", "links": []}}
        work = {"uid": "work:x", "revision": "r", "resource_ids": ["r"], "cpu_millicores": 1,
                "memory_bytes": 1, "gpu_memory_bytes": 1, "transfer_bytes": 0, "calls_per_window": 1,
                "migration_mode": "REPLICABLE", "required_features": [], "gpu_features": ["cuda"],
                "profiles": [{"profile_uid": "p:a", "host_uid": "host:a", "gpu_uuid": "GPU-a", "service_time_ms": 2.0,
                              "queue_ms": 0.0, "warmup_ms": 0.0, "features": [], "numa_node": 0},
                             {"profile_uid": "p:b", "host_uid": "host:b", "gpu_uuid": "GPU-b", "service_time_ms": 1.0,
                              "queue_ms": 0.0, "warmup_ms": 0.0, "features": [], "numa_node": 0}]}
        registry = {"schema": "omc-rebalance-registry/1", "hosts": hosts, "workloads": [work],
                    "semantic_context_digest": digest(context), "communications": [],
                    "policy": {"window_seconds": 10.0, "min_gain_ms": 0.0, "min_gain_fraction": 0.0,
                               "cooldown_seconds": 0.0, "max_network_fraction": 1.0, "max_moves": 1,
                               "max_transfer_bytes": 0}}
        state = {"schema": "omc-rebalance-state/1", "generation": 0, "semantic_context": context,
                 "placements": {"work:x": {"host_uid": "host:a", "gpu_uuid": "GPU-a", "profile_uid": "p:a"}},
                 "last_moved_at": {"work:x": 0.0}}
        plan, result = plan_and_result(self.duration, self.memory)
        updated = finalizer.finalize(self.feedback, plan, result)
        history, derived = finalizer.planner_inputs(registry, updated)
        next_plan = planner.make_plan(derived, state, observations, history=history, now=10.0)
        self.assertEqual(next_plan["history_digest"], digest(updated["duration_history"]))
        self.assertEqual(next_plan["memory_history_digest"], digest(updated["memory_history"]))

    def test_cli_init_and_finalize_share_one_state_file(self):
        plan, result = plan_and_result(self.duration, self.memory)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory); state, plan_path, result_path = root / "feedback.json", root / "plan.json", root / "result.json"
            plan_path.write_text(json.dumps(plan)); result_path.write_text(json.dumps(result))
            original_lock = finalizer.locked
            finalizer.locked = lambda path: nullcontext()
            try:
                self.assertEqual(finalizer.main(["init", "--state", str(state), "--empty-history", "--empty-memory-history"]), 0)
                self.assertEqual(finalizer.main(["finalize", "--state", str(state), "--plan", str(plan_path), "--result", str(result_path)]), 0)
            finally:
                finalizer.locked = original_lock
            self.assertEqual(finalizer.load_feedback(state)["generation"], 1)


if __name__ == "__main__":
    unittest.main()
