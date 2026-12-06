import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts import development_canary_probe as probe


def catalog(root):
    runner = root / "proxmox-scratch"
    runner.write_text("fixture")
    return {"authority": "OWNER_LOCAL_CONFIGURATION",
            "nodes": {"dev-01": {"uid": "host:dev-01", "adapter": "scratch", "authority": "Dimension Walker",
                                  "runner": str(runner)}}, "programs": {}}


def preview(*, status="BLOCKED", project="0" * 20, cpu=(), ram=(), submission=(), storage="READY", ready=False, at=100.0):
    return {"schema": "omc-scratch-admission-preview/1", "status": status,
            "diagnostic": {"schema": "omc-scratch-admission-diagnostic/1", "owner": "MANAGED_SCRATCH",
                           "label": probe.LABEL, "project": project, "requested_ram_bytes": probe.RAM_BYTES,
                           "reservation_created": False, "observed_epoch": at,
                           "cpu_memory_headroom": {"blockers": list(cpu)},
                           "ram_admission": {"blockers": list(ram)},
                           "submission": {"blockers": list(submission), "can_attempt_admission": ready},
                           "storage_budget": {"status": storage, "requested_bytes": probe.DISK_BYTES,
                                              "reservation_created": False}}}


class CanaryProbeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name).resolve()
        self.data = catalog(self.root)

    def tearDown(self):
        self.temp.cleanup()

    def classify(self, value, *, now=105):
        with patch.object(probe, "_project", return_value="0" * 20):
            return probe.classify(value, self.data, now=now)

    def test_ready_is_only_a_recheck_signal(self):
        value = self.classify(preview(status="READY", ready=True))
        self.assertEqual((value["status"], value["reason"]), ("MATCH", "CANARY_ADMISSION_READY"))
        self.assertFalse(value["evidence"]["runtime_effects"])
        self.assertFalse(value["evidence"]["reservation_created"])

    def test_cpu_ram_and_storage_blockers_remain_visible(self):
        value = self.classify(preview(cpu=["cpu-load", "memory-reserve"], ram=["ram-budget-exhausted"],
                                      submission=["ram-reserve"], storage="BLOCKED"))
        self.assertEqual(value["status"], "WAITING")
        self.assertEqual(value["reason"], "WAIT_cpu-load_memory-reserve_ram-budget-exhausted_ram-reserve_storage-budget")
        self.assertEqual(value["evidence"]["storage_status"], "BLOCKED")
        self.assertFalse(value["evidence"]["can_attempt_admission"])

    def test_free_queue_does_not_override_full_root_or_thin_pool(self):
        for reason, code in (("Root reserve exhausted", "storage-root-reserve"),
                             ("Thin pool is critical", "storage-thin-pool")):
            with self.subTest(reason=reason):
                data = preview(ready=True, storage="BLOCKED")
                data["diagnostic"]["storage_budget"]["reason"] = reason
                result = self.classify(data)
                self.assertEqual(result["reason"], "WAIT_" + code)
                self.assertFalse(result["evidence"]["can_attempt_admission"])
                self.assertTrue(result["evidence"]["submission_can_attempt_admission"])
                self.assertEqual(result["evidence"]["project"], "0" * 20)

    def test_stale_unknown_and_contradictory_ready_are_fail_closed(self):
        self.assertEqual(self.classify(preview(status="READY", ready=True), now=131)["status"], "UNKNOWN")
        self.assertEqual(self.classify(preview(storage="UNAVAILABLE"))["reason"], "CANARY_STORAGE_PREVIEW_UNAVAILABLE")
        self.assertEqual(self.classify(preview(storage="UNKNOWN"))["reason"], "CANARY_STORAGE_PREVIEW_UNKNOWN")
        self.assertEqual(self.classify(preview(status="READY", cpu=["cpu-load"], ready=True))["status"], "UNKNOWN")
        self.assertEqual(self.classify(preview(project="1" * 20))["status"], "UNKNOWN")
        self.assertEqual(self.classify(preview(submission=["unknown-native-code"]))["status"], "UNKNOWN")
        self.assertEqual(self.classify(preview(cpu=["cpu-load", "cpu-load"]))["status"], "UNKNOWN")

    def test_observe_reuses_complete_registered_preview(self):
        native = preview(cpu=["cpu-load"], ram=["ram-budget-exhausted"], submission=["ram-reserve"])
        with patch.object(probe.launch, "load", return_value=self.data), \
                patch.object(probe.launch, "validate", return_value=self.data), \
                patch.object(probe, "_project", return_value="0" * 20), \
                patch.object(probe.launch, "scratch_admission_preview", return_value=native) as read:
            value = probe.observe(now=lambda: 105)
        self.assertEqual(value["status"], "WAITING")
        self.assertEqual(read.call_args.kwargs, {"label": probe.LABEL, "ram_bytes": probe.RAM_BYTES,
                                                  "disk_bytes": probe.DISK_BYTES, "cwd": probe.ROOT})
        with patch.object(probe.launch, "load", return_value=self.data), \
                patch.object(probe.launch, "validate", return_value=self.data), \
                patch.object(probe, "_project", return_value="0" * 20), \
                patch.object(probe.launch, "scratch_admission_preview", side_effect=ValueError("owner changed")):
            self.assertEqual(probe.observe()["status"], "UNKNOWN")


if __name__ == "__main__":
    unittest.main()
