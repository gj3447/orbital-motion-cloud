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
        if main is not None:
            worker.write_bytes(main)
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

    def test_main_git_object_matching_candidate_is_review_signal(self):
        with tempfile.TemporaryDirectory() as folder:
            root, revision = self.owner(folder)
            (root / probe.WORKER_PATH).write_bytes(b"uncommitted change")
            value = self.observe(root, revision, b"candidate")
        self.assertEqual((value["status"], value["reason"]), ("MATCH", "MAIN_WORKER_MATCHES_CANDIDATE"))
        self.assertEqual(value["candidate"]["sha256"], value["main"]["sha256"])
        self.assertEqual(value["next_action"], "OWNER_RECORDS_DEADLINE_STAGE_CAP_AND_CAMPAIGN_CONTRACT")

    def test_candidate_object_without_main_selection_waits(self):
        with tempfile.TemporaryDirectory() as folder:
            root, revision = self.owner(folder, main=b"later main worker")
            value = self.observe(root, revision, b"candidate")
        self.assertEqual((value["status"], value["reason"]), ("WAITING", "CANDIDATE_WORKER_NOT_ADOPTED"))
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


if __name__ == "__main__":
    unittest.main()
