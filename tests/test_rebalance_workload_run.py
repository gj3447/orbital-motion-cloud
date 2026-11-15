import tempfile
import unittest
from contextlib import nullcontext
from pathlib import Path

from scripts import rebalance_workload as workload
from scripts.placement import Refused


def bundle():
    return {
        "schema": "omc-rebalance-workload-bundle/1",
        "workload_uid": "work:corpus-canary",
        "template": workload.TEMPLATE,
        "data_mode": "stream",
        "input": {"path": "/mnt/development/METAHUMOTONIC_SHARED/omc/corpus.jsonl",
                  "sha256": "a" * 64, "size_bytes": 128},
        "semantic_context": {"native": "preserved"},
        "semantic_context_digest": "sha256:" + "b" * 64,
        "expected_result": {"schema": "research-corpus-audit/1", "documents_verified": 1,
                            "unique_source_digests": 1, "characters": 1, "text_bytes": 1,
                            "coverage_sha256": "e" * 64, "scope": "Pinned source byte integrity and corpus coverage, not semantic truth"},
        "source_documents": [{"uid": "source:one", "source_uri": "file:one", "sha256": "c" * 64,
                              "size_bytes": 12}],
        "bundle_digest": "sha256:" + "d" * 64,
    }


class WorkloadRunTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name) / "owner"
        for name in (*workload.pins(self._make_owner()).keys(), *workload.EXTRA_OWNER_FILES):
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            if not path.exists():
                path.write_text(name + "\n")
        self.operation = Path(self.temp.name) / "ops" / "workload.json"
        self.original = (workload.validate_bundle, workload.verify_shared_owner, workload.locked,
                         workload._input_pin, workload._job_matches_bundle)
        workload.validate_bundle = lambda value: None
        workload.verify_shared_owner = lambda root: None
        workload.locked = lambda path: nullcontext()
        workload._input_pin = lambda value: None
        workload._job_matches_bundle = lambda job, value: None

    def _make_owner(self):
        # First build all `pins()` files in the temporary Dashboard checkout.
        root = Path(self.temp.name) / "owner"
        for name in workload.pins.__globals__["OWNER_FILES"]:
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(name + "\n")
        return root

    def tearDown(self):
        (workload.validate_bundle, workload.verify_shared_owner, workload.locked,
         workload._input_pin, workload._job_matches_bundle) = self.original
        self.temp.cleanup()

    def test_lost_dispatch_reply_resumes_same_submitted_job(self):
        calls = []

        def owner(root, *argv):
            calls.append(argv)
            if argv[0] == "submit":
                return {"job_id": "job-1", "state": "QUEUED", "revision": 1}
            if argv[0] == "dispatch":
                raise Refused("lost response")
            if argv[0] == "show":
                return {"job_id": "job-1", "state": "UNKNOWN", "revision": 2,
                        "reservation_id": "reservation-1", "run_id": "run-1", "reservation_active": True}
            if argv[0] == "reconcile":
                return {"job_id": "job-1", "state": "UNKNOWN", "revision": 2,
                        "reservation_id": "reservation-1", "run_id": "run-1", "reservation_active": True}
            raise AssertionError(argv)

        first = workload.run(self.root, self.operation, bundle(), "workload-1", call=owner)
        second = workload.run(self.root, self.operation, bundle(), "workload-1", call=owner)
        self.assertEqual(first["next_action"], "RECONCILE_SAME_JOB")
        self.assertEqual(second["job"]["job_id"], "job-1")
        self.assertEqual(sum(row[0] == "submit" for row in calls), 1)
        self.assertFalse(first["placement_executed"])

    def test_call_observation_keeps_dispatch_error_separate_from_elapsed(self):
        ticks = iter((0, 10, 20, 30, 40, 50, 60, 70))

        def owner(root, *argv):
            if argv[0] == "submit":
                return {"job_id": "job-1", "state": "QUEUED", "revision": 1}
            if argv[0] == "dispatch":
                raise Refused("lost response")
            if argv[0] == "show":
                return {"job_id": "job-1", "state": "UNKNOWN", "revision": 2,
                        "reservation_id": "reservation-1", "run_id": "run-1", "reservation_active": True}
            raise AssertionError(argv)

        result = workload.run(self.root, self.operation, bundle(), "workload-clock", call=owner,
                              clock_ns=lambda: next(ticks))
        self.assertEqual(result["coordinator_calls"], {
            "submit": {"count": 1, "elapsed_ns": 10, "errors": 0},
            "dispatch": {"count": 1, "elapsed_ns": 10, "errors": 1},
            "show": {"count": 1, "elapsed_ns": 10, "errors": 0},
        })
        # This is a whole caller pass, so it is intentionally not the sum of
        # individual owner commands and carries no queue/runtime meaning.
        self.assertEqual(result["controller_pass_elapsed_ms"], 0.00007)

    def test_clock_rollback_marks_elapsed_unavailable_without_masking_owner_call(self):
        ticks = iter((100, 110, 90, 120, 130, 80))

        def owner(root, *argv):
            if argv[0] == "submit":
                return {"job_id": "job-1", "state": "QUEUED", "revision": 1}
            if argv[0] == "dispatch":
                return {"job_id": "job-1", "state": "UNKNOWN", "revision": 2,
                        "reservation_id": "reservation-1", "run_id": "run-1", "reservation_active": True}
            raise AssertionError(argv)

        result = workload.run(self.root, self.operation, bundle(), "workload-backward-clock", call=owner,
                              clock_ns=lambda: next(ticks))
        self.assertIsNone(result["coordinator_calls"]["submit"]["elapsed_ns"])
        self.assertEqual(result["coordinator_calls"]["dispatch"]["elapsed_ns"], 10)
        self.assertIsNone(result["controller_pass_elapsed_ms"])

        repeated, measurements = workload._timed_owner_call(
            lambda root, *argv: {"ok": True}, iter((5, 4, 10, 20)).__next__)
        repeated(self.root, "show", "job-1")
        repeated(self.root, "show", "job-1")
        self.assertIsNone(measurements["show"]["elapsed_ns"])

    def test_owner_change_blocks_resume_without_another_submit(self):
        calls = []

        def owner(root, *argv):
            calls.append(argv)
            if argv[0] == "submit":
                return {"job_id": "job-1", "state": "QUEUED", "revision": 1}
            if argv[0] == "dispatch":
                return {"job_id": "job-1", "state": "UNKNOWN", "revision": 2,
                        "reservation_id": "reservation-1", "run_id": "run-1", "reservation_active": True}
            raise AssertionError(argv)

        workload.run(self.root, self.operation, bundle(), "workload-2", call=owner)
        (self.root / "graph/resource-policy.json").write_text("changed\n")
        with self.assertRaisesRegex(Refused, "Owner code/policy changed"):
            workload.run(self.root, self.operation, bundle(), "workload-2", call=owner)
        self.assertEqual(sum(row[0] == "submit" for row in calls), 1)

    def test_terminal_failure_is_not_consumable_success(self):
        def owner(root, *argv):
            if argv[0] == "submit":
                return {"job_id": "job-1", "state": "QUEUED", "revision": 1}
            if argv[0] == "dispatch":
                return {"job_id": "job-1", "state": "FAILED", "revision": 2,
                        "reservation_id": "reservation-1", "run_id": "run-1", "reservation_active": False}
            raise AssertionError(argv)

        result = workload.run(self.root, self.operation, bundle(), "workload-3", call=owner)
        self.assertEqual(result["next_action"], "INSPECT_FAILURE")
        self.assertEqual(result["job"]["state"], "FAILED")

    def test_submit_timeout_leaves_context_bound_intent(self):
        def owner(root, *argv):
            if argv[0] == "submit":
                raise TimeoutError("submit reply lost")
            raise AssertionError(argv)

        with self.assertRaises(TimeoutError):
            workload.run(self.root, self.operation, bundle(), "workload-4", call=owner)
        changed = bundle()
        changed["bundle_digest"] = "sha256:" + "f" * 64
        with self.assertRaisesRegex(Refused, "Operation key/context conflict"):
            workload.run(self.root, self.operation, changed, "workload-4", call=owner)

    def test_mismatched_submitted_spec_is_never_dispatched(self):
        workload._job_matches_bundle = self.original[4]
        calls = []

        def owner(root, *argv):
            calls.append(argv)
            if argv[0] == "submit":
                return {"job_id": "job-1", "state": "QUEUED", "revision": 1,
                        "spec": {"template": "cpu-hash-audit/v1", "data_mode": "stream", "input": {},
                                 "code_sha256": "code", "module_sha256": {"x": "y"}}}
            raise AssertionError(argv)

        with self.assertRaisesRegex(Refused, "template/data mode mismatch"):
            workload.run(self.root, self.operation, bundle(), "workload-5", call=owner)
        self.assertEqual(sum(row[0] == "dispatch" for row in calls), 0)

    def test_consume_rejects_untrusted_success_snapshot_before_import(self):
        supplied = {"job_id": "job-1", "state": "SUCCEEDED", "reservation_active": False,
                    "run_id": "run-1", "reservation_id": "reservation-1"}

        def owner(root, *argv):
            self.assertEqual(argv, ("show", "job-1"))
            return {**supplied, "run_id": "different-run"}

        with self.assertRaisesRegex(Refused, "untrusted"):
            workload.consume(bundle(), supplied, self.root, call=owner)

    def test_consume_reports_only_its_owner_show_observation(self):
        supplied = {"job_id": "job-1", "state": "SUCCEEDED", "reservation_active": False,
                    "run_id": "run-1", "reservation_id": "reservation-1"}
        original_consume = workload.consume_evidence
        workload.consume_evidence = lambda received_bundle, live, root: {"status": "ok"}
        try:
            result = workload.consume(bundle(), supplied, self.root,
                                      call=lambda root, *argv: supplied,
                                      clock_ns=iter((100, 145)).__next__)
        finally:
            workload.consume_evidence = original_consume
        self.assertEqual(result["coordinator_calls"], {
            "show": {"count": 1, "elapsed_ns": 45, "errors": 0},
        })

