import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from scripts import chu_phase_evidence, chu_timing
from scripts import program_launch as launch


SHA = "a" * 64
REVISION = "b" * 40
HOST = "host:dgx"


def sample(run_id, attempt_id, *, archive=SHA, stage_reused=False, phase_seconds=None, elapsed=7.0):
    phases = phase_seconds or {"archive_stage": 1.0, "verifier": 2.0, "collector": 3.0}
    return {
        "schema": chu_timing.SAMPLE_SCHEMA, "status": "ELIGIBLE", "run_id": run_id,
        "attempt_id": attempt_id, "program_sha256": SHA, "input_sha256": SHA,
        "archive_sha256": archive, "revision": REVISION, "host_uid": HOST, "memory_bytes": 4 * 1024**3,
        "execution_binding_sha256": SHA, "stage_reused": stage_reused, "phases": [],
        "audit": {"eligible_for_next_selection": True, "phase_seconds": phases,
                  "coordinator_elapsed_seconds": elapsed}, "hold_reasons": [],
    }


class ChuTimingTests(unittest.TestCase):
    def call(self, rows, records):
        def read(record_path, **_kwargs):
            return rows[Path(record_path).parent.name]
        with patch.object(chu_phase_evidence, "read_chu_timing_sample", side_effect=read):
            return chu_timing.next_chu_timing(
                [{"record_path": str(Path("/evidence") / record / "record.json")} for record in records],
                runs_root=Path("/runs"), expected_program_sha256=SHA, expected_input_sha256=SHA,
                expected_archive_sha256=SHA, expected_revision=REVISION, expected_host_uid=HOST,
                expected_execution_binding_sha256=SHA, expected_memory_bytes=4 * 1024**3, now=100.0)

    def test_matching_owner_samples_expose_stage_medians_without_cold_warm_claims(self):
        result = self.call({
            "one": sample("run-one", "attempt-one", stage_reused=False),
            "two": sample("run-two", "attempt-two", stage_reused=True,
                          phase_seconds={"archive_stage": 3.0, "verifier": 4.0, "collector": 5.0}, elapsed=16.0),
        }, ["one", "two"])
        self.assertEqual(result["status"], "READY_FOR_LATER_TIMING_PREDICTION")
        self.assertEqual(result["phase_seconds_median"], {"archive_stage": 2.0, "verifier": 3.0, "collector": 4.0})
        self.assertEqual(result["coordinator_phase_gap_seconds_median"], 2.5)
        self.assertEqual(result["stage_reused_values"], [False, True])
        self.assertEqual(result["stage_reuse_scope"], "OBSERVED_STAGE_RECEIPT_VALUES_ONLY")

    def test_held_mismatched_and_duplicate_records_never_create_an_estimate(self):
        held = dict(sample("old", "attempt-old"), status="HELD", hold_reasons=["LEGACY_PHASE_EVIDENCE_MISSING"])
        mismatch = sample("other", "attempt-other", archive="c" * 64)
        valid = sample("valid", "attempt-valid")
        duplicate = sample("valid", "attempt-retry")
        result = self.call({"held": held, "mismatch": mismatch, "valid": valid, "duplicate": duplicate},
                           ["held", "mismatch", "valid", "duplicate"])
        self.assertEqual(result["status"], "INSUFFICIENT_SAMPLES")
        self.assertEqual([row["run_id"] for row in result["eligible_samples"]], ["valid"])
        self.assertEqual(len(result["held_samples"]), 3)
        self.assertEqual(result["held_samples"][-1]["reason"], "DUPLICATE_CHU_SAMPLE")
        self.assertNotIn("coordinator_elapsed_seconds_median", result)

    def test_program_plan_reads_only_chu_records_and_never_changes_selection(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            target = root / "input.json"
            target.write_text(json.dumps({"archive_sha256": SHA, "revision": REVISION},
                                         sort_keys=True, separators=(",", ":")))
            catalog = {
                "authority": "OWNER_LOCAL_CONFIGURATION",
                "nodes": {"dgx": {"uid": HOST, "adapter": "cluster-job", "authority": "Dimension Walker",
                                  "python": "/usr/bin/python3", "runner": "/bin/true", "config": "/tmp/config",
                                  "state_root": "/tmp/state", "ssh": ["dgx"], "reserve_bytes": 4 * launch.GIB,
                                  "max_job_bytes": 8 * launch.GIB, "source_ref": "test:dgx",
                                  "policy_sha256": SHA, "runner_sha256": SHA, "python_sha256": SHA}},
                "programs": {"chu-ci-check": {"kind": "batch", "stdin": "workload-data",
                    "memory_bytes": 4 * launch.GIB, "timeout_seconds": 3600, "max_output_bytes": 1024,
                    "max_disk_bytes": 1024**2, "source_ref": "test:chu",
                    "profiles": {"dgx": {"argv": ["/usr/bin/python3", "/bin/true", "--task", "chu-check"],
                                          "cwd": "/tmp/state", "executable_sha256": SHA}}}},
                "source_refs": ["test:catalog"],
            }
            def ready(*_args, **_kwargs):
                return {"schema": "omc-program-plan/1", "program": "chu-ci-check", "memory_bytes": 4 * launch.GIB,
                        "status": "READY", "selected": "dgx", "candidates": [], "reservation_created": False}
            called = {}
            def aggregate(rows, **kwargs):
                called.update(rows=rows, kwargs=kwargs)
                return {"schema": chu_timing.NEXT_SCHEMA, "status": "READY_FOR_LATER_TIMING_PREDICTION",
                        "coordinator_elapsed_seconds_median": 10.0,
                        "phase_seconds_median": {"archive_stage": 1.0, "verifier": 2.0, "collector": 3.0},
                        "coordinator_phase_gap_seconds_median": 4.0}
            with patch.object(launch, "plan", side_effect=ready), \
                    patch.object(launch, "CHU_TIMING_AREA", root / "chu-ci"), \
                    patch.object(chu_timing, "next_chu_timing", side_effect=aggregate):
                value = launch.plan_with_timing(catalog, "chu-ci-check", root / "runs", (), target,
                                                 on="dgx", chu_timing_runs=("new-one", "new-two"))
            self.assertEqual(value["selected"], "dgx")
            self.assertFalse(value["reservation_created"])
            self.assertEqual(value["estimated_external_phase_seconds"], 10.0)
            self.assertEqual([Path(row["record_path"]).parent.name for row in called["rows"]], ["new-one", "new-two"])
            self.assertEqual(called["kwargs"]["expected_archive_sha256"], SHA)
            self.assertEqual(called["kwargs"]["expected_revision"], REVISION)
            self.assertEqual(called["kwargs"]["expected_memory_bytes"], 4 * launch.GIB)

    def test_memory_or_generic_stdout_override_holds_without_calling_owner_reader(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            target = root / "input.json"
            target.write_text(json.dumps({"archive_sha256": SHA, "revision": REVISION},
                                         sort_keys=True, separators=(",", ":")))
            catalog = {
                "authority": "OWNER_LOCAL_CONFIGURATION",
                "nodes": {"dgx": {"uid": HOST, "adapter": "cluster-job", "authority": "Dimension Walker",
                                  "python": "/usr/bin/python3", "runner": "/bin/true", "config": "/tmp/config",
                                  "state_root": "/tmp/state", "ssh": ["dgx"], "reserve_bytes": 4 * launch.GIB,
                                  "max_job_bytes": 8 * launch.GIB, "source_ref": "test:dgx",
                                  "policy_sha256": SHA, "runner_sha256": SHA, "python_sha256": SHA}},
                "programs": {"chu-ci-check": {"kind": "batch", "stdin": "workload-data",
                    "memory_bytes": 4 * launch.GIB, "timeout_seconds": 3600, "max_output_bytes": 1024,
                    "max_disk_bytes": 1024**2, "source_ref": "test:chu",
                    "profiles": {"dgx": {"argv": ["/usr/bin/python3", "/bin/true", "--task", "chu-check"],
                                          "cwd": "/tmp/state", "executable_sha256": SHA}}}},
                "source_refs": ["test:catalog"],
            }
            def ready(*args, **_kwargs):
                memory = args[2] if len(args) > 2 else None
                return {"schema": "omc-program-plan/1", "program": "chu-ci-check", "memory_bytes": memory,
                        "status": "READY", "selected": "dgx", "candidates": [], "reservation_created": False}
            with patch.object(launch, "plan", side_effect=ready), \
                    patch.object(chu_timing, "next_chu_timing", side_effect=AssertionError("reader called")):
                memory_hold = launch.plan_with_timing(catalog, "chu-ci-check", root / "runs", (), target,
                                                       memory=launch.GIB, on="dgx", chu_timing_runs=("one", "two"))
                stdout_hold = launch.plan_with_timing(catalog, "chu-ci-check", root / "runs", (), target,
                                                       on="dgx", chu_timing_runs=("one", "two"),
                                                       expected_stdout_sha256=SHA)
            self.assertEqual(memory_hold["chu_timing"]["status"], "HOLD_CHU_MEMORY_CONTRACT_MISMATCH")
            self.assertEqual(stdout_hold["chu_timing"]["status"], "HOLD_CHU_OUTPUT_CONTRACT_UNSUPPORTED")
            self.assertEqual(memory_hold["selected"], "dgx")


if __name__ == "__main__":
    unittest.main()
