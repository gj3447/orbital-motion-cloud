import copy
import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import rebalance_memory as memory


def digest(value):
    return "sha256:" + hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


class RebalanceMemoryTests(unittest.TestCase):
    def setUp(self):
        self.identity = {"workload_uid": "work:a", "workload_revision": "r1", "profile_uid": "p1",
                         "runtime_identity": "worker-r1", "hardware_identity": "sha256:" + "2" * 64,
                         "semantic_context_digest": "sha256:" + "1" * 64,
                         "source_pins": {"worker": "sha256:" + "3" * 64}}
        self.domain = {"uid": "memory:host:a:cgroup", "kind": "RAM"}

    def outcome(self, uid, peak=150, completion="COMPLETE"):
        return {"schema": memory.OUTCOME_SCHEMA, "outcome_id": uid, "verified": True,
                "evidence_digest": "sha256:" + "4" * 64, "identity": self.identity, "domain": self.domain,
                "completion": completion,
                "peak": {"kind": "PEAK", "bytes": peak, "source": "OWNER_CGROUP_MEMORY_PEAK"} if completion == "COMPLETE" else None}

    def test_exact_identity_peak_learning_only_raises_owner_minimum_and_changes_admission(self):
        history = memory.empty_history()
        for index, peak in enumerate((120, 150, 130, 140)):
            history = memory.record(history, self.outcome("out-" + str(index), peak))
        estimate = memory.estimate(history, self.identity, self.domain, 100)
        self.assertEqual(estimate, {"required_bytes": 150, "method": "EXACT_IDENTITY_VERIFIED_PEAK_MAX", "samples": 4, "admissible": True})
        self.assertEqual(memory.admission(history, self.identity, self.domain, 100, 149)["status"], "HOLD")
        self.assertEqual(memory.admission(history, self.identity, self.domain, 200, 200)["status"], "ADMIT")
        self.assertEqual(memory.estimate(history, self.identity, self.domain, 200)["required_bytes"], 200)
        vram = self.outcome("vram", 900); vram["domain"] = {"uid": "gpu:a", "kind": "VRAM"}; vram["peak"]["source"] = "OWNER_GPU_MEMORY_PEAK"
        history = memory.record(history, vram)
        self.assertEqual(memory.estimate(history, self.identity, self.domain, 100)["required_bytes"], 150)

    def test_incompatible_censored_oom_and_sampled_current_do_not_create_unsafe_peak(self):
        history = memory.empty_history()
        for index in range(3): history = memory.record(history, self.outcome("ok-" + str(index)))
        changed = copy.deepcopy(self.identity); changed["runtime_identity"] = "sha256:" + "5" * 64
        self.assertEqual(memory.estimate(history, changed, self.domain, 100)["method"], "OWNER_MINIMUM_ONLY")
        history = memory.record(history, self.outcome("oom", completion="OOM"))
        self.assertEqual(memory.admission(history, self.identity, self.domain, 100, 100)["status"], "HOLD")
        bad = self.outcome("sampled"); bad["peak"]["kind"] = "SAMPLED_CURRENT"
        with self.assertRaises(memory.Refused): memory.record(memory.empty_history(), bad)
        uma = self.outcome("uma"); uma["domain"] = {"uid": "memory:uma:a", "kind": "UMA_SHARED"}; uma["peak"]["source"] = "OWNER_UMA_MEMORY_PEAK"
        self.assertEqual(memory.record(memory.empty_history(), uma)["rows"][0]["domain"]["kind"], "UMA_SHARED")

    def test_record_result_requires_plan_result_and_exact_peak_binding(self):
        history = memory.empty_history()
        plan = {"schema": "omc-rebalance-plan/1", "registry_digest": "reg", "state_digest": "state", "history_digest": "duration-history", "memory_history_digest": digest(history),
                "semantic_context_digest": "semantic", "moves": [{"workload_uid": "work:a"}], "metrics": {"memory_predictions": {"work:a": {
                    "host_memory_bytes": 100, "gpu_memory_bytes": 0, "status": "CONFIGURED", "domains": [{
                    "identity": self.identity, "domain": self.domain, "owner_minimum_bytes": 100}]}}}}
        plan["plan_digest"] = digest(plan)
        result = {"schema": "omc-rebalance-runtime-result/1", "status": "COMPLETE", "operation": "op",
                  "plan_digest": plan["plan_digest"], "registry_digest": "reg", "previous_state_digest": "state",
                  "semantic_context_digest": "semantic", "history_digest": "duration-history", "memory_history_digest": digest(history),
                  "memory_peaks": [{"workload_uid": "work:a", "identity": self.identity, "domain": self.domain,
                                    "interval": "COMPLETE", "kind": "PEAK_BYTES", "bytes": 150, "verified": True}]}
        recorded = memory.record_result(history, plan, result)
        self.assertEqual(recorded["rows"][0]["peak"]["bytes"], 150)
        forged = copy.deepcopy(result); forged["memory_peaks"][0]["domain"]["uid"] = "other"
        with self.assertRaises(memory.Refused): memory.record_result(history, plan, forged)
        missing = copy.deepcopy(result); missing.pop("memory_history_digest")
        with self.assertRaises(memory.Refused): memory.record_result(history, plan, missing)
        stale = copy.deepcopy(plan); stale["memory_history_digest"] = "sha256:" + "9" * 64; stale["plan_digest"] = digest({key: value for key, value in stale.items() if key != "plan_digest"})
        with self.assertRaises(memory.Refused): memory.record_result(history, stale, result)
        malformed = copy.deepcopy(result); malformed["memory_peaks"] = ["not-an-object"]
        with self.assertRaises(memory.Refused): memory.record_result(history, plan, malformed)

    def test_cli_requires_explicit_empty_history_and_preserves_legitimate_empty_peaks(self):
        history = memory.empty_history()
        plan = {"schema": "omc-rebalance-plan/1", "registry_digest": "reg", "state_digest": "state", "history_digest": "duration", "memory_history_digest": digest(history),
                "semantic_context_digest": "semantic", "moves": [{"workload_uid": "work:a"}],
                "metrics": {"memory_predictions": {}}}
        plan["plan_digest"] = digest(plan)
        result = {"schema": "omc-rebalance-runtime-result/1", "status": "COMPLETE", "operation": "op",
                  "plan_digest": plan["plan_digest"], "registry_digest": "reg", "previous_state_digest": "state",
                  "semantic_context_digest": "semantic", "history_digest": "duration", "memory_history_digest": digest(history), "memory_peaks": []}
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp); plan_path, result_path, out = root / "plan.json", root / "result.json", root / "out.json"
            plan_path.write_text(json.dumps(plan)); result_path.write_text(json.dumps(result))
            self.assertEqual(memory.main(["record-result", "--empty-history", "--plan", str(plan_path), "--result", str(result_path), "--out", str(out)]), 0)
            self.assertEqual(json.loads(out.read_text()), history)
            with self.assertRaises(SystemExit):
                memory.main(["record-result", "--plan", str(plan_path), "--result", str(result_path), "--out", str(out)])


if __name__ == "__main__":
    unittest.main()
