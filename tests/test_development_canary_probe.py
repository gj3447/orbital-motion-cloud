import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from scripts import development_canary_probe as probe


def catalog(root):
    runner = root / "proxmox-scratch"; runner.write_text("fixture")
    return {"authority": "OWNER_LOCAL_CONFIGURATION",
            "nodes": {"dev-01": {"uid": "host:dev-01", "adapter": "scratch", "authority": "Dimension Walker",
                                  "runner": str(runner)}}, "programs": {}}


def owner(project, blockers, *, at=100.0, ready=False):
    return {"schema": "storage-jobs/v1", "observed_epoch": at,
            "resource_headroom": {"load1": 20.0, "limits": {"max_load1": 12}},
            "ram_admission": {"schema": "storage-ram-admission/v1"},
            "submission": {"project": project, "label": probe.LABEL, "blockers": blockers,
                           "lease_ids": [], "queued_behind": [], "can_attempt_admission": ready,
                           "reservation_created": False, "requested_ram_bytes": probe.RAM_BYTES}}


class CanaryProbeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name).resolve()
        self.data = catalog(self.root)
        self.project = "0" * 20

    def tearDown(self):
        self.temp.cleanup()

    def classify(self, value, *, now=105):
        with patch.object(probe, "_project", return_value=self.project):
            return probe.classify(value, self.data, now=now)

    def test_ready_is_only_a_recheck_signal(self):
        value = self.classify(owner(self.project, [], ready=True))
        self.assertEqual((value["status"], value["reason"]), ("MATCH", "CANARY_ADMISSION_READY"))
        self.assertFalse(value["evidence"]["runtime_effects"])
        self.assertFalse(value["evidence"]["reservation_created"])

    def test_cpu_fifo_and_ram_are_waiting_without_submission(self):
        value = self.classify(owner(self.project, ["cpu-load", "ELIGIBLE_FIFO_WAITERS", "ram-reserve"]))
        self.assertEqual(value["status"], "WAITING")
        self.assertEqual(value["reason"], "WAIT_ELIGIBLE_FIFO_WAITERS_cpu-load_ram-reserve")
        self.assertFalse(value["evidence"]["can_attempt_admission"])

    def test_stale_unknown_and_bad_project_are_not_waiting(self):
        self.assertEqual(self.classify(owner(self.project, [], ready=True), now=131)["status"], "UNKNOWN")
        self.assertEqual(self.classify(owner("a" * 20, ["cpu-load"]))["status"], "UNKNOWN")
        self.assertEqual(self.classify(owner(self.project, ["unknown-ram-commitment"]))["status"], "UNKNOWN")
        self.assertEqual(self.classify(owner(self.project, [], ready=False))["status"], "UNKNOWN")
        malformed = owner(self.project, ["cpu-load"])
        malformed["submission"]["blockers"] = "cpu-load"
        self.assertEqual(self.classify(malformed)["status"], "UNKNOWN")

    def test_observe_uses_registered_runner_once_and_rejects_transport_error(self):
        raw = json.dumps(owner(self.project, ["cpu-load"])).encode()
        with patch.object(probe.launch, "load", return_value=self.data), \
                patch.object(probe.launch, "validate", return_value=self.data), \
                patch.object(probe, "_project", return_value=self.project), \
                patch.object(probe.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, raw, b"")) as run:
            value = probe.observe(now=lambda: 105)
        self.assertEqual(value["status"], "WAITING")
        self.assertEqual(run.call_args.args[0][-4:], ["--for-label", probe.LABEL, "--ram-bytes", str(probe.RAM_BYTES)])
        with patch.object(probe.launch, "load", return_value=self.data), \
                patch.object(probe.launch, "validate", return_value=self.data), \
                patch.object(probe.subprocess, "run", return_value=subprocess.CompletedProcess([], 1, b"", b"refused")):
            self.assertEqual(probe.observe()["status"], "UNKNOWN")


if __name__ == "__main__":
    unittest.main()
