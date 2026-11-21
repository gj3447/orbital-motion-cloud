import copy
import hashlib
import json
from pathlib import Path
import tempfile
import unittest

from scripts import feedback_evidence as evidence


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
            "node": "host:fixture", "startedAt": 1.0, "finishedAt": 2.0, "artifacts": self.declared, "focusedTests": "PASS", "typecheck": "PASS", "browserChecks": len(checks)}
        (self.artifacts / "result.json").write_text(json.dumps(result))
        task = copy.deepcopy(result)
        input_raw = json.dumps({"archive_sha256": result["archiveSha256"], "revision": result["baseCommit"]}).encode()
        receipt = {"schema": "omc-cluster-run/1", "key": self.run_id, "task": "feedback-browser", "status": "SUCCEEDED", "returncode": 0,
                   "host_uid": "host:fixture", "elapsed_seconds": 1.0, "input_sha256": sha(input_raw), "archive_sha256": result["archiveSha256"],
                   "revision": result["baseCommit"], "task_result": task}
        run = {"schema": "omc-program-run/1", "execution_owner": "cluster-job", "node": "fixture", "run_id": self.run_id, "status": "SUCCEEDED", "returncode": 0,
               "transport_error": None, "request": {"program": "hoh-feedback-browser", "on": "fixture", "input_sha256": sha(input_raw)},
               "plan": {"selected": "fixture", "candidates": [{"eligible": True, "node": "fixture", "host_uid": "host:fixture"}]}, "owner_receipt": receipt}
        (self.run_dir / "run.json").write_text(json.dumps(run))
        (self.run_dir / "input").write_bytes(input_raw)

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
