import copy
import hashlib
import json
from pathlib import Path
import tempfile
import unittest

from scripts import feedback_evidence as evidence, owner_receipt


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


class FeedbackEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name)
        self.run_dir, self.artifacts = root / "feedback-browser-verify-20261111-03", root / "artifacts"
        self.run_dir.mkdir(); self.artifacts.mkdir()
        self.run_id = self.run_dir.name
        checks = self.checks = ["fixture check one", "fixture check two"]
        self.original_check_digest = evidence.EXPECTED_CHECKS_SHA256
        evidence.EXPECTED_CHECKS_SHA256 = sha(json.dumps(sorted(checks), separators=(",", ":")).encode())
        source_hashes = {"backend/ts/scripts/verify-feedback.mjs": evidence.VERIFIER_SHA256, "ui/feedback-view.js": "b" * 64}
        artifact_bytes = {name: name.encode() for name in evidence.ARTIFACT_NAMES}
        artifact_bytes["feedback-trace.zip"] = b"trace"
        trace = sha(artifact_bytes["feedback-trace.zip"])
        artifact_bytes["feedback-browser.json"] = json.dumps({"scope": "REAL_UI_AND_FILESTORE_SYNTHETIC_PROFILE_NO_MODEL", "status": "PASS", "errors": [], "checks": checks, "traceSha256": trace, "sourceHashes": source_hashes}).encode()
        self.declared = []
        for name, raw in artifact_bytes.items():
            (self.artifacts / name).write_bytes(raw)
            self.declared.append({"name": name, "bytes": len(raw), "sha256": sha(raw)})
        result = {"schema": "hoh-feedback-cluster-result/1", "mode": "verify", "state": "PASS", "baseCommit": "c" * 40,
            "sourceScope": "BASE_COMMIT_PLUS_ISOLATED_OWNED_PATCH_NOT_CLEAN_COMMIT", "candidateDigest": "d" * 64, "archiveSha256": "e" * 64,
            "runtimeLockSha256": "1" * 64, "browserSha256": "2" * 64, "nodeSha256": "3" * 64,
            "workerSha256": "4" * 64,
            "node": "host:fixture", "startedAt": 1.0, "finishedAt": 2.0, "artifacts": self.declared, "focusedTests": "PASS", "typecheck": "PASS", "browserChecks": len(checks)}
        (self.artifacts / "result.json").write_text(json.dumps(result))
        task = copy.deepcopy(result)
        input_raw = json.dumps({"archive_sha256": result["archiveSha256"], "revision": result["baseCommit"]}).encode()
        native_request = {
            "key": self.run_id, "task": "feedback-browser", "policy_sha256": "5" * 64,
            "runner_sha256": "6" * 64, "archive_sha256": result["archiveSha256"],
            "revision": result["baseCommit"], "memory_bytes": 3 * 1024**3,
            "disk_bytes": 2 * 1024**3, "timeout_seconds": 1200,
        }
        binding = owner_receipt.bind({"uid": "host:fixture", "python_sha256": "7" * 64},
                                     native_request, sha(input_raw), "cluster-job")
        receipt = {"schema": "omc-cluster-run/1", "key": self.run_id, "task": "feedback-browser", "status": "SUCCEEDED", "returncode": 0,
                   "host_uid": "host:fixture", "elapsed_seconds": 1.0, "input_sha256": sha(input_raw), "archive_sha256": result["archiveSha256"],
                   "revision": result["baseCommit"], "started_at_epoch": 1.0, "finished_at_epoch": 2.0, "task_result": task,
                   "policy_sha256": "5" * 64, "runner_sha256": "6" * 64, "python_sha256": "7" * 64,
                   "memory_bytes": 3 * 1024**3, "disk_bytes": 2 * 1024**3, "timeout_seconds": 1200,
                   "request_sha256": binding["expected"]["request_sha256"]}
        receipt["termination"] = {"confirmed": True, "cgroup_empty": True, "unit": {"LoadState": "not-found"}}
        run = {"schema": "omc-program-run/1", "execution_owner": "cluster-job", "node": "fixture",
               "execution_host_uid": "host:fixture", "run_id": self.run_id, "status": "SUCCEEDED", "returncode": 0,
               "transport_error": None,
               "request": {"binding_schema": "omc-launch-intent/2", "program": "hoh-feedback-browser", "on": "fixture",
                           "input_present": True, "input_sha256": sha(input_raw), "memory": 3 * 1024**3,
                           "program_sha256": "8" * 64, "execution_binding_sha256": "9" * 64},
               "plan": {"selected": "fixture", "candidates": [{"eligible": True, "node": "fixture", "host_uid": "host:fixture",
                        "observation": {"owner_identity": {"host_uid": "host:fixture", "policy_sha256": "5" * 64,
                                                            "runner_sha256": "6" * 64, "python_sha256": "7" * 64}}}]},
               "native_request_binding": binding, "owner_receipt": receipt}
        (self.run_dir / "run.json").write_text(json.dumps(run))
        (self.run_dir / "input").write_bytes(input_raw)
        owner_receipt.persist(self.run_dir, binding)

    def tearDown(self):
        evidence.EXPECTED_CHECKS_SHA256 = self.original_check_digest
        self.temp.cleanup()

    def audit(self):
        return evidence.audit(self.run_dir, self.artifacts)

    def read(self, name):
        return json.loads((self.artifacts / name).read_text())

    def write(self, name, value):
        (self.artifacts / name).write_text(json.dumps(value))

    def sync_task(self, result):
        run = json.loads((self.run_dir / "run.json").read_text())
        run["owner_receipt"]["task_result"] = copy.deepcopy(result)
        (self.run_dir / "run.json").write_text(json.dumps(run))

    def test_valid_historical_sample_has_no_raw_contents(self):
        value = self.audit()
        self.assertEqual(value["status"], "HISTORICAL_VERIFIED")
        self.assertEqual(value["run_id"], self.run_id)
        self.assertEqual(value["sample_kind"], "NATIVE_SINGLE_RUN_NOT_PAIRED_COORDINATOR_MEASUREMENT")
        self.assertNotIn("checks", value)
        self.assertEqual(value["check_count"], len(self.checks))
        self.assertEqual(value["native_elapsed_seconds"], 1.0)
        self.assertNotIn("sourceHashes", value)

    def test_comparison_profile_binds_owner_workload_and_resource_identity(self):
        value = self.audit()
        profile = value["execution_profile"]
        self.assertEqual(profile["host_uid"], "host:fixture")
        self.assertIsNone(profile["physical_host_uid"])
        self.assertEqual(profile["runner_sha256"], "6" * 64)
        self.assertEqual({key: profile[key] for key in ("memory_bytes", "disk_bytes", "timeout_seconds")},
                         {"memory_bytes": 3 * 1024**3, "disk_bytes": 2 * 1024**3, "timeout_seconds": 1200})
        self.assertEqual(profile["input_sha256"], sha((self.run_dir / "input").read_bytes()))
        self.assertEqual(profile["candidate_sha256"], "d" * 64)
        self.assertEqual(len(value["native_request_binding_sha256"]), 64)
        self.assertEqual(len(value["native_request_sha256"]), 64)

    def test_legacy_evidence_stays_verified_but_has_no_comparison_profile(self):
        run = json.loads((self.run_dir / "run.json").read_text())
        run["owner_receipt"].pop("policy_sha256")
        (self.run_dir / "run.json").write_text(json.dumps(run))
        value = self.audit()
        self.assertEqual(value["status"], "HISTORICAL_VERIFIED")
        self.assertIsNone(value["execution_profile"])
        self.assertIn("policy_sha256", value["execution_profile_reason"])

    def test_comparison_profile_requires_the_embedded_and_persisted_native_binding(self):
        run = json.loads((self.run_dir / "run.json").read_text())
        binding = run.pop("native_request_binding")
        (self.run_dir / "run.json").write_text(json.dumps(run))
        self.assertIsNone(self.audit()["execution_profile"])
        run["native_request_binding"] = binding
        (self.run_dir / "run.json").write_text(json.dumps(run))
        native = next(self.run_dir.glob("native-request-*.json"))
        value = json.loads(native.read_text())
        value["output_limit"] = 1
        native.write_text(json.dumps(value))
        self.assertIsNone(self.audit()["execution_profile"])

    def test_comparison_profile_requires_the_complete_native_request_field_set(self):
        run = json.loads((self.run_dir / "run.json").read_text())
        run["native_request_binding"]["expected"].pop("timeout_seconds")
        (self.run_dir / "run.json").write_text(json.dumps(run))
        self.assertIsNone(self.audit()["execution_profile"])

    def test_reserved_test_credit_binding_is_returned_only_when_owner_result_matches(self):
        binding = {"schema": "mhc-hoh-test-credit-binding/1", "job_id": self.run_id, "terms_digest": "f" * 64}
        input_value = {"archive_sha256": "e" * 64, "revision": "c" * 40, "settlement_binding": binding}
        raw = json.dumps(input_value, separators=(",", ":")).encode()
        (self.run_dir / "input").write_bytes(raw)
        run = json.loads((self.run_dir / "run.json").read_text())
        run["owner_receipt"]["settlement_binding"] = binding
        run["request"]["input_sha256"] = run["owner_receipt"]["input_sha256"] = sha(raw)
        (self.run_dir / "run.json").write_text(json.dumps(run))
        result = self.read("result.json"); result["settlementBinding"] = binding
        self.write("result.json", result); self.sync_task(result)
        value = self.audit()
        self.assertEqual(value["settlement_binding"], binding)
        result["settlementBinding"] = {**binding, "job_id": "another"}
        self.write("result.json", result); self.sync_task(result)
        with self.assertRaisesRegex(evidence.Refused, "settlement binding"):
            self.audit()

    def test_unconfirmed_owner_termination_cannot_be_used_for_settlement(self):
        binding = {"schema": "mhc-hoh-test-credit-binding/1", "job_id": self.run_id, "terms_digest": "f" * 64}
        raw = json.dumps({"archive_sha256": "e" * 64, "revision": "c" * 40, "settlement_binding": binding}, separators=(",", ":")).encode()
        (self.run_dir / "input").write_bytes(raw)
        run = json.loads((self.run_dir / "run.json").read_text())
        run["owner_receipt"]["settlement_binding"] = binding
        run["request"]["input_sha256"] = run["owner_receipt"]["input_sha256"] = sha(raw)
        run["owner_receipt"]["termination"] = {"confirmed": False, "cgroup_empty": False, "unit": {}}
        (self.run_dir / "run.json").write_text(json.dumps(run))
        result = self.read("result.json"); result["settlementBinding"] = binding
        self.write("result.json", result); self.sync_task(result)
        with self.assertRaisesRegex(evidence.Refused, "release"):
            self.audit()

    def test_legacy_feedback_evidence_needs_no_settlement_only_fields(self):
        result = self.read("result.json"); result.pop("workerSha256")
        self.write("result.json", result); self.sync_task(result)
        run = json.loads((self.run_dir / "run.json").read_text()); run["owner_receipt"].pop("termination")
        (self.run_dir / "run.json").write_text(json.dumps(run))
        self.assertEqual(self.audit()["status"], "HISTORICAL_VERIFIED")

    def test_rejects_run_identity_and_historical_pin_mutations(self):
        run = json.loads((self.run_dir / "run.json").read_text()); run["owner_receipt"]["key"] = "other"; (self.run_dir / "run.json").write_text(json.dumps(run))
        with self.assertRaisesRegex(evidence.Refused, "bind run"):
            self.audit()
        run["owner_receipt"]["key"] = self.run_id; (self.run_dir / "run.json").write_text(json.dumps(run))
        (self.run_dir / "input").write_text(json.dumps({"archive_sha256": "0" * 64, "revision": "c" * 40}))
        with self.assertRaisesRegex(evidence.Refused, "Archive"):
            self.audit()

    def test_rejects_input_byte_digest_and_plan_host_mismatch(self):
        raw = (self.run_dir / "input").read_bytes() + b" \n"
        (self.run_dir / "input").write_bytes(raw)
        with self.assertRaisesRegex(evidence.Refused, "Input byte digest"):
            self.audit()
        input_value = {"archive_sha256": "e" * 64, "revision": "c" * 40}
        (self.run_dir / "input").write_bytes(json.dumps(input_value).encode())
        digest = sha((self.run_dir / "input").read_bytes())
        run = json.loads((self.run_dir / "run.json").read_text())
        run["request"]["input_sha256"] = run["owner_receipt"]["input_sha256"] = digest
        run["plan"]["candidates"][0]["host_uid"] = "host:other"
        (self.run_dir / "run.json").write_text(json.dumps(run))
        with self.assertRaisesRegex(evidence.Refused, "host identity"):
            self.audit()

    def test_rejects_wrong_mode_duplicate_checks_and_transplanted_result(self):
        result = self.read("result.json"); result["mode"] = "prepare"; self.write("result.json", result)
        with self.assertRaisesRegex(evidence.Refused, "identity/status"):
            self.audit()
        result["mode"] = "verify"; self.write("result.json", result); self.sync_task(result)
        report = self.read("feedback-browser.json"); report["checks"].append(report["checks"][0]); raw = json.dumps(report).encode(); (self.artifacts / "feedback-browser.json").write_bytes(raw)
        result["artifacts"] = [{**item, "bytes": len(raw), "sha256": sha(raw)} if item["name"] == "feedback-browser.json" else item for item in result["artifacts"]]; self.write("result.json", result); self.sync_task(result)
        with self.assertRaisesRegex(evidence.Refused, "unique"):
            self.audit()
        report["checks"] = sorted(self.checks); raw = json.dumps(report).encode(); (self.artifacts / "feedback-browser.json").write_bytes(raw)
        result["artifacts"] = [{**item, "bytes": len(raw), "sha256": sha(raw)} if item["name"] == "feedback-browser.json" else item for item in self.declared]
        self.write("result.json", result); self.sync_task(result)
        run = json.loads((self.run_dir / "run.json").read_text())
        run["owner_receipt"]["task_result"]["artifacts"][0]["sha256"] = "0" * 64
        (self.run_dir / "run.json").write_text(json.dumps(run))
        with self.assertRaisesRegex(evidence.Refused, "identity/status"):
            self.audit()

    def test_rejects_artifact_name_traversal_and_trace_mismatch(self):
        result = self.read("result.json"); result["artifacts"][0]["name"] = "../run.json"; self.write("result.json", result); self.sync_task(result)
        with self.assertRaisesRegex(evidence.Refused, "artifact"):
            self.audit()
        result["artifacts"] = self.declared; self.write("result.json", result); self.sync_task(result)
        report = self.read("feedback-browser.json"); report["traceSha256"] = "0" * 64; raw = json.dumps(report).encode(); (self.artifacts / "feedback-browser.json").write_bytes(raw)
        result["artifacts"] = [{**item, "bytes": len(raw), "sha256": sha(raw)} if item["name"] == "feedback-browser.json" else item for item in self.declared]; self.write("result.json", result); self.sync_task(result)
        with self.assertRaisesRegex(evidence.Refused, "Trace"):
            self.audit()
