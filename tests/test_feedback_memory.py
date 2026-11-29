import json
import os
from pathlib import Path
import tempfile
import unittest

from scripts import feedback_memory as memory


RUN_ID = "d01-feedback-scratch-20261126-01"
RESERVATION = "a" * 32


class FeedbackMemoryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name).resolve()
        self.cgroup_root = self.root / "cgroup"
        self.scope = self.cgroup_root / ("omc-managed-" + RESERVATION + ".scope")
        self.scope.mkdir(parents=True)
        self.artifacts = self.root / "runs" / ("feedback-runtime-" + RESERVATION) / "artifacts"
        self.artifacts.mkdir(parents=True)
        self.leases = self.root / "leases"
        self.leases.mkdir()
        self.cgroup_file = self.root / "self.cgroup"
        self.cgroup_file.write_text("0::/omc-managed-" + RESERVATION + ".scope\n")
        (self.leases / (RESERVATION + ".json")).write_text(json.dumps({
            "id": RESERVATION, "child_pid": os.getpid(), "scope_unit": "omc-managed-" + RESERVATION + ".scope",
            "ram_limit_bytes": 3 * 1024**3, "swap_limit_bytes": 0}))
        self.write(peak=1024, high=2, maximum=3, oom=0, oom_kill=0, some=10, full=4)

    def tearDown(self):
        self.temp.cleanup()

    def write(self, *, peak, high, maximum, oom, oom_kill, some, full):
        (self.scope / "memory.max").write_text(str(3 * 1024**3))
        (self.scope / "memory.peak").write_text(str(peak))
        (self.scope / "memory.events.local").write_text(
            f"low 0\nhigh {high}\nmax {maximum}\noom {oom}\noom_kill {oom_kill}\n")
        (self.scope / "memory.pressure").write_text(
            f"some avg10=0.00 avg60=0.00 avg300=0.00 total={some}\n"
            f"full avg10=0.00 avg60=0.00 avg300=0.00 total={full}\n")

    def capture(self, at=1):
        return memory.capture(RUN_ID, artifact_dir=self.artifacts, lease_root=self.leases,
                              cgroup_root=self.cgroup_root, cgroup_file=self.cgroup_file,
                              platform_name="Linux", captured_at=at)

    def test_bound_start_and_finish_report_peak_events_and_psi_deltas(self):
        start = self.capture(10)
        self.write(peak=2048, high=5, maximum=8, oom=1, oom_kill=1, some=22, full=9)
        finish = self.capture(20)
        result = memory.delta(start, finish)
        self.assertEqual((start["status"], finish["status"], result["status"]), ("OBSERVED", "OBSERVED", "OBSERVED"))
        self.assertEqual(result["memory_max_bytes"], 3 * 1024**3)
        self.assertEqual((result["memory_peak_start_bytes"], result["memory_peak_finish_bytes"]), (1024, 2048))
        self.assertEqual(result["events_local_delta"], {"high": 3, "max": 5, "oom": 1, "oom_kill": 1})
        self.assertEqual(result["pressure_total_usec_delta"], {"some": 12, "full": 5})

    def test_wrong_scope_non_linux_and_missing_files_are_unknown(self):
        self.cgroup_file.write_text("0::/outside.scope\n")
        self.assertEqual(self.capture()["status"], "UNKNOWN")
        self.cgroup_file.write_text("0::/omc-managed-" + RESERVATION + ".scope\n")
        self.assertEqual(memory.capture(RUN_ID, artifact_dir=self.artifacts, lease_root=self.leases,
                                        cgroup_root=self.cgroup_root, cgroup_file=self.cgroup_file,
                                        platform_name="Darwin", captured_at=1)["reason"], "CGROUP_V2_LINUX_REQUIRED")
        (self.scope / "memory.pressure").unlink()
        self.assertEqual(self.capture()["status"], "UNKNOWN")

    def test_counter_rollback_and_changed_lease_never_become_zero_delta(self):
        start = self.capture(10)
        self.write(peak=900, high=1, maximum=3, oom=0, oom_kill=0, some=9, full=4)
        rollback = memory.delta(start, self.capture(20))
        self.assertEqual((rollback["status"], rollback["reason"]), ("UNKNOWN", "COUNTER_ROLLBACK:events_local:high"))
        self.write(peak=2048, high=5, maximum=8, oom=1, oom_kill=1, some=22, full=9)
        finish = self.capture(20)
        finish["reservation_id"] = "b" * 32
        self.assertEqual(memory.delta(start, finish)["reason"], "CGROUP_OR_LEASE_BINDING_CHANGED")


if __name__ == "__main__":
    unittest.main()
