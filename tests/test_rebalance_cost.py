import copy
import unittest

from scripts import rebalance_cost as cost
from scripts.placement import Refused, digest


def clock(ns, boot="boot-a"):
    return {"ns": ns, "identity": {"boot_id": boot, "time_namespace": "time:[1]",
                                    "clock": "monotonic_ns", "implementation": "clock_gettime(CLOCK_MONOTONIC)",
                                    "source_pins": {k: "a" * 64 for k in cost.SOURCE_FILES}}}


def evidence():
    return {"job_id": "job-a", "run_id": "run-a", "semantic_context_digest": "unchanged",
            "phase_seconds": {"wait": 0, "stage": 0, "run": 0.000001, "verify": 0}}


class CoordinatorCostTests(unittest.TestCase):
    def measured(self):
        observer = cost.begin(None, clock(1000))
        observer = cost.end(observer, clock(6000), {"dispatch": {"count": 1, "elapsed_ns": 3000, "errors": 0}})
        observer = cost.begin(observer, clock(36000))
        observer = cost.end(observer, clock(41000), {"show": {"count": 1, "elapsed_ns": 2000, "errors": 0}})
        return cost.finish(observer, evidence())

    def test_observed_latency_includes_gap_without_double_counting_calls(self):
        result = self.measured()
        self.assertEqual(cost.validate(result, evidence()), (0.04, 0.03))
        self.assertEqual(result["active_ns"], 10000)
        self.assertEqual(result["elapsed_ns"], 40000)
        self.assertEqual(result["pass_count"], 2)
        self.assertEqual(sum(r["elapsed_ns"] for r in result["owner_calls"].values()), 5000)

    def test_unfinished_pass_is_never_resumed_as_complete_timing(self):
        opened = cost.begin(None, clock(1000))
        broken = cost.begin(opened, clock(2000))
        self.assertEqual(broken["status"], "UNAVAILABLE")
        self.assertEqual(cost.end(broken, clock(3000)), broken)
        record = cost.finish(broken, evidence())
        self.assertEqual(record["status"], "UNAVAILABLE")
        with self.assertRaisesRegex(Refused, "unavailable"):
            cost.validate(record, evidence())

    def test_clock_epoch_change_and_reversal_preserve_only_unavailable_cost(self):
        for after in (clock(2000, "boot-b"), clock(999), {"ns": None, "identity": None}):
            with self.subTest(after=after):
                result = cost.end(cost.begin(None, clock(1000)), after)
                self.assertEqual(result["status"], "UNAVAILABLE")
        closed = cost.end(cost.begin(None, clock(1000)), clock(2000))
        self.assertEqual(cost.begin(closed, clock(3000))["status"], "MEASURING")
        changed = clock(3000); changed["identity"]["time_namespace"] = "time:[2]"
        self.assertEqual(cost.begin(closed, changed)["status"], "UNAVAILABLE")

    def test_binding_digest_partition_and_worker_containment_reject_tampering(self):
        result = self.measured()
        for key, value in (("job_id", "job-other"), ("evidence_digest", "wrong"), ("active_ns", 9999),
                           ("observer_gap_ns", -1), ("elapsed_ns", True), ("pass_count", 129)):
            changed = copy.deepcopy(result); changed[key] = value
            changed["cost_digest"] = digest({k: v for k, v in changed.items() if k != "cost_digest"})
            with self.subTest(key=key), self.assertRaises(Refused):
                cost.validate(changed, evidence())
        changed = copy.deepcopy(result); changed["elapsed_ns"] += 1
        with self.assertRaisesRegex(Refused, "digest"):
            cost.validate(changed, evidence())
        slow = evidence(); slow["phase_seconds"]["run"] = 1
        changed = copy.deepcopy(result); changed["evidence_digest"] = digest(slow)
        changed["cost_digest"] = digest({k: v for k, v in changed.items() if k != "cost_digest"})
        with self.assertRaisesRegex(Refused, "contain"):
            cost.validate(changed, slow)

    def test_bounded_passes_and_overlapping_subspans_cannot_create_cost(self):
        opened = cost.begin(None, clock(1000))
        calls = {"show": {"count": 1, "elapsed_ns": 2000, "errors": 0}}
        self.assertEqual(cost.end(opened, clock(2000), calls)["status"], "UNAVAILABLE")
        value = None
        for i in range(cost.MAX_PASSES):
            value = cost.end(cost.begin(value, clock(i * 1000)), clock(i * 1000 + 500))
        self.assertEqual(cost.begin(value, clock(999999))["status"], "UNAVAILABLE")


if __name__ == "__main__":
    unittest.main()
