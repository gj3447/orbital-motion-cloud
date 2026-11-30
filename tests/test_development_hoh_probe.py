import json
import subprocess
from pathlib import Path
import tempfile
import unittest

from scripts import development_hoh_probe as probe


class DeadlineWorkerProbeTests(unittest.TestCase):
    def owner(self, folder, *, candidate=b"candidate", main=None, origin=probe.EXPECTED_ORIGIN):
        root = Path(folder) / "HOH"
        (root / "scripts").mkdir(parents=True)
        subprocess.run(["git", "init", "-q", "-b", "main", str(root)], check=True)
        subprocess.run(["git", "-C", str(root), "config", "user.name", "test"], check=True)
        subprocess.run(["git", "-C", str(root), "config", "user.email", "test@example.invalid"], check=True)
        subprocess.run(["git", "-C", str(root), "remote", "add", "origin", origin], check=True)
        worker = root / probe.WORKER_PATH
        worker.write_bytes(candidate)
        subprocess.run(["git", "-C", str(root), "add", probe.WORKER_PATH], check=True)
        subprocess.run(["git", "-C", str(root), "commit", "-qm", "candidate"], check=True)
        candidate_revision = subprocess.check_output(
            ["git", "-C", str(root), "rev-parse", "HEAD"], text=True
        ).strip()
        worker.write_bytes(candidate if main is None else main)
        if main is not None:
            subprocess.run(["git", "-C", str(root), "add", probe.WORKER_PATH], check=True)
            subprocess.run(["git", "-C", str(root), "commit", "-qm", "main worker"], check=True)
        return root, candidate_revision

    def observe(self, root, revision, candidate):
        import hashlib
        return probe.observe(
            owner_root=root,
            candidate_revision=revision,
            candidate_worker_sha256=hashlib.sha256(candidate).hexdigest(),
        )

    def issue(self, root, revision, candidate, *, count=1, valid=True):
        import hashlib
        ids = list(probe.RUN_IDS)
        value = {"schema": "hoh-feedback-execution/1", "parent": "hoh-feedback-mobility-" + probe.DEADLINE_BUDGET,
                 "fixedNode": "dev-01", "fixedMemoryBytes": 3 * probe.GIB, "fixedRunId": None,
                 "fixedRunIds": ids, "maxVerifyAttempts": 2, "maxVerifySeconds": 2400,
                 "maxAttemptsPerNode": 2, "archiveSha256": "4f6aea7a8c108ae19c791e7175c08dacdd785803abdacc18baf45a9106de66e5",
                 "fixedWorkerRevision": revision, "fixedWorkerSha256": hashlib.sha256(candidate).hexdigest(),
                 "verifyAttempts": [{"runId": run_id, "archiveSha256": "4f6aea7a8c108ae19c791e7175c08dacdd785803abdacc18baf45a9106de66e5",
                                     "node": "dev-01", "timeoutSeconds": 1200} for run_id in ids[:count]]}
        if not valid:
            value["fixedMemoryBytes"] = 1
        path = root / probe.CAMPAIGN_LEDGER
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps(value, sort_keys=True))
        return path

    def test_main_git_object_matching_candidate_is_review_signal(self):
        with tempfile.TemporaryDirectory() as folder:
            root, revision = self.owner(folder)
            (root / probe.WORKER_PATH).write_bytes(b"uncommitted change")
            value = self.observe(root, revision, b"candidate")
        self.assertEqual((value["status"], value["reason"]), ("MATCH", "GLOBAL_WORKER_OBJECT_ONLY"))
        self.assertEqual(value["candidate"]["sha256"], value["main"]["sha256"])
        self.assertTrue(value["global_worker_match"])
        self.assertEqual(value["next_action"], "OWNER_RECORDS_DEADLINE_STAGE_CAP_AND_CAMPAIGN_CONTRACT")

    def test_candidate_object_without_main_selection_waits(self):
        with tempfile.TemporaryDirectory() as folder:
            root, revision = self.owner(folder, main=b"later main worker")
            value = self.observe(root, revision, b"candidate")
        self.assertEqual((value["status"], value["reason"]), ("WAITING", "CANDIDATE_NOT_ADOPTED_OR_CAMPAIGN_UNAVAILABLE"))
        self.assertEqual(value["next_action"], "OWNER_ADOPTS_CANDIDATE_OR_RECORDS_A_SUCCESSOR_CONTRACT")

    def test_remote_identity_mismatch_is_unknown(self):
        with tempfile.TemporaryDirectory() as folder:
            root, revision = self.owner(folder, origin="https://example.invalid/HOH.git")
            value = self.observe(root, revision, b"candidate")
        self.assertEqual((value["status"], value["reason"]), ("UNKNOWN", "OWNER_REMOTE_IDENTITY_MISMATCH"))

    def test_wrong_candidate_digest_is_unknown(self):
        with tempfile.TemporaryDirectory() as folder:
            root, revision = self.owner(folder)
            value = self.observe(root, revision, b"other")
        self.assertEqual((value["status"], value["reason"]), ("UNKNOWN", "CANDIDATE_WORKER_SHA_MISMATCH"))

    def test_missing_candidate_object_is_unknown(self):
        with tempfile.TemporaryDirectory() as folder:
            root, _ = self.owner(folder)
            value = self.observe(root, "a" * 40, b"candidate")
        self.assertEqual(value["status"], "UNKNOWN")
        self.assertEqual(value["reason"], "GIT_READ_UNAVAILABLE")

    def test_unissued_or_invalid_scoped_campaign_waits_when_global_worker_differs(self):
        with tempfile.TemporaryDirectory() as folder:
            root, revision = self.owner(folder, main=b"different main worker")
            self.issue(root, revision, b"candidate", valid=False)
            value = self.observe(root, revision, b"candidate")
        self.assertEqual((value["status"], value["reason"]), ("UNKNOWN", "DEADLINE_CAMPAIGN_LEDGER_INVALID"))
        self.assertEqual(value["scoped_campaign_error"], "DEADLINE_CAMPAIGN_LEDGER_INVALID")

    def test_unused_and_renamed_ids_do_not_establish_issuance(self):
        with tempfile.TemporaryDirectory() as folder:
            root, revision = self.owner(folder, main=b"global worker differs")
            path = self.issue(root, revision, b"candidate", count=0)
            self.assertEqual(self.observe(root, revision, b"candidate")["status"], "WAITING")
            value = json.loads(path.read_bytes())
            value["fixedRunIds"][0] = "other-campaign"
            value["verifyAttempts"] = [{"runId": "other-campaign", "archiveSha256": value["archiveSha256"],
                                        "node": "dev-01", "timeoutSeconds": 1200}]
            path.write_text(json.dumps(value))
            self.assertEqual(self.observe(root, revision, b"candidate")["status"], "UNKNOWN")

    def test_issued_campaign_signature_changes_with_ledger_pin(self):
        with tempfile.TemporaryDirectory() as folder:
            root, revision = self.owner(folder, main=b"global worker differs")
            path = self.issue(root, revision, b"candidate")
            first = self.observe(root, revision, b"candidate")
            value = json.loads(path.read_text()); value["verifyAttempts"].append({"runId": probe.RUN_IDS[1], "archiveSha256": value["archiveSha256"], "node": "dev-01", "timeoutSeconds": 1200})
            path.write_text(json.dumps(value, sort_keys=True))
            second = self.observe(root, revision, b"candidate")
        self.assertNotEqual(first["scoped_campaign"]["ledger_sha256"], second["scoped_campaign"]["ledger_sha256"])
        self.assertEqual(second["scoped_campaign"]["issued_run_ids"][-1], probe.RUN_IDS[1])

    def test_issued_campaign_matches_even_when_main_worker_is_different(self):
        with tempfile.TemporaryDirectory() as folder:
            root, revision = self.owner(folder, main=b"global worker differs")
            self.issue(root, revision, b"candidate")
            value = self.observe(root, revision, b"candidate")
        self.assertEqual((value["status"], value["reason"]), ("MATCH", "SCOPED_CAMPAIGN_RULE_MATCHES_CANDIDATE"))
        self.assertFalse(value["global_worker_match"])
        self.assertEqual(value["scoped_campaign"]["memory_bytes"], 3 * probe.GIB)


if __name__ == "__main__":
    unittest.main()
