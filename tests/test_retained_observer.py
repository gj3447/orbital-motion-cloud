import hashlib
import json
import fcntl
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from deploy import retained_observer as observer


class RetainedObserverTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.owner_root = self.root / "owner"
        self.owner_root.mkdir()
        (self.owner_root / "runs").mkdir()
        (self.owner_root / "payload").write_bytes(b"payload")
        self.runner = self.root / "old-runner.py"
        self.runner.write_text("old pinned runner\n")
        self.config = self.root / "owner.json"
        self.policy = {
            "schema": "omc-cluster-owner/1",
            "enabled": True,
            "authority": "Dimension Walker",
            "host_uid": "host:windows-metahumo-wsl",
            "root": str(self.owner_root),
            "runner": str(self.runner),
            "python": sys.executable,
            "python_sha256": hashlib.sha256(Path(sys.executable).read_bytes()).hexdigest(),
            "max_retained_bytes": 1024 * 1024,
        }
        self.config.write_text(json.dumps(self.policy, sort_keys=True))
        self.generated = self.root / "retained-observer.py"
        self.generated.write_bytes(observer.build_observer(observer.SOURCE.read_bytes()))
        self.observer_sha = hashlib.sha256(self.generated.read_bytes()).hexdigest()

    def expected(self, **changes):
        current = {
            "host_uid": self.policy["host_uid"],
            "policy_sha256": hashlib.sha256(self.config.read_bytes()).hexdigest(),
            "runner_sha256": hashlib.sha256(self.runner.read_bytes()).hexdigest(),
            "python_sha256": self.policy["python_sha256"],
            "observer_sha256": self.observer_sha,
        }
        return {**current, **changes}

    def call(self, expected=None):
        result = subprocess.run(
            [sys.executable, str(self.generated), "--config", str(self.config),
             "refresh-retained", "--expected", json.dumps(expected or self.expected(), sort_keys=True)],
            capture_output=True, text=True, timeout=10)
        return result, json.loads(result.stdout)

    def census_approval(self, **changes):
        current = self.expected()
        approval = {
            "schema": "omc-retained-census-approval/1",
            "id": "wsl-retained-bootstrap-20261129",
            "host_uid": current["host_uid"],
            "policy_sha256": current["policy_sha256"],
            "runner_sha256": current["runner_sha256"],
            "python_sha256": current["python_sha256"],
            "max_seconds": 60,
            "max_entries": 1000000,
        }
        return {**approval, **changes}

    def census(self, action="census-retained", expected=None, approval=None):
        result = subprocess.run(
            [sys.executable, str(self.generated), "--config", str(self.config), action,
             "--expected", json.dumps(expected or self.expected(), sort_keys=True),
             "--approval", json.dumps(approval or self.census_approval(), sort_keys=True)],
            capture_output=True, text=True, timeout=70)
        return result, json.loads(result.stdout)

    def test_build_is_deterministic_and_whitelisted(self):
        first = observer.build_observer(observer.SOURCE.read_bytes())
        self.assertEqual(first, observer.build_observer(observer.SOURCE.read_bytes()))
        self.assertIn(b"def bounded_tree_bytes", first)
        self.assertIn(b"def guarded_refresh", first)
        self.assertNotIn(b"def run(p, request)", first)
        self.assertIn(b"def refresh_retained(p, expected)", first)
        self.assertIn(b"RETAINED_REFRESH_MAX_SECONDS = 15", first)
        compiled = compile(first, "retained-observer.py", "exec")
        self.assertIsNotNone(compiled)

    def test_refresh_uses_original_owner_identity_and_shared_cache(self):
        result, value = self.call()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(value["status"], "REFRESHED")
        self.assertEqual(value["source"], "OWNER_SCAN")
        self.assertEqual(value["runner_sha256"], self.expected()["runner_sha256"])
        self.assertEqual(value["observer_sha256"], self.observer_sha)
        self.assertGreaterEqual(value["retained_bytes"], len(b"payload"))
        cache = json.loads((self.owner_root / "storage-accounting.json").read_text())
        self.assertEqual(cache["bytes"], value["retained_bytes"])
        self.assertEqual(cache["policy_sha256"], value["policy_sha256"])
        second, cached = self.call()
        self.assertEqual(second.returncode, 0)
        self.assertEqual(cached["source"], "FRESH_CACHE")
        self.assertEqual(cached["retained_bytes"], value["retained_bytes"])

    def test_guard_rejects_original_runner_and_observer_substitution(self):
        for field, replacement in (("runner_sha256", "0" * 64), ("observer_sha256", "1" * 64)):
            with self.subTest(field=field):
                result, value = self.call(self.expected(**{field: replacement}))
                self.assertEqual(result.returncode, 2)
                self.assertEqual(value["status"], "REJECTED")
                self.assertIn("identity changed", value["reason"])
        self.assertFalse((self.owner_root / "storage-accounting.json").exists())

    def test_original_runner_and_observer_bytes_are_both_pinned(self):
        expected = self.expected()
        self.runner.write_text("different runner bytes\n")
        result, value = self.call(expected)
        self.assertEqual((result.returncode, value["status"]), (2, "REJECTED"))
        self.assertIn("identity changed", value["reason"])
        self.runner.write_text("old pinned runner\n")
        self.generated.write_bytes(self.generated.read_bytes() + b"\n# changed after pin\n")
        result, value = self.call(expected)
        self.assertEqual((result.returncode, value["status"]), (2, "REJECTED"))
        self.assertIn("identity changed", value["reason"])

    def test_active_owner_preserves_prior_cache(self):
        cache = self.owner_root / "storage-accounting.json"
        cache.write_text(json.dumps({
            "bytes": 9,
            "observed_at_epoch": 0,
            "policy_sha256": self.expected()["policy_sha256"],
        }))
        active = self.owner_root / "runs" / "active"
        active.mkdir()
        (active / "run.json").write_text(json.dumps({"status": "RUNNING"}))
        result, value = self.call()
        self.assertEqual(result.returncode, 0)
        self.assertEqual((value["status"], value["reason"]), ("INCOMPLETE", "ACTIVE_OWNER_RUN"))
        self.assertEqual(json.loads(cache.read_text())["bytes"], 9)

    def test_busy_owner_lock_returns_incomplete_without_cache_write(self):
        lock_path = self.owner_root / "owner.lock"
        with lock_path.open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            result, value = self.call()
        self.assertEqual(result.returncode, 0)
        self.assertEqual((value["status"], value["reason"]), ("INCOMPLETE", "OWNER_OR_STAGE_BUSY"))
        self.assertFalse((self.owner_root / "storage-accounting.json").exists())

    def test_census_is_one_approved_scan_and_never_replaces_refresh_cache(self):
        cache = self.owner_root / "storage-accounting.json"
        cache.write_text(json.dumps({"bytes": 9, "observed_at_epoch": 0,
                                     "policy_sha256": self.expected()["policy_sha256"]}))
        (self.owner_root / "payload-two").write_bytes(b"two")
        first, value = self.census()
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertEqual(value["status"], "COMPLETE")
        self.assertEqual(value["approval"], self.census_approval())
        self.assertGreaterEqual(value["entries_scanned"], 1)
        self.assertEqual(json.loads(cache.read_text())["bytes"], value["retained_bytes"])
        receipt = self.owner_root / "retained-census-wsl-retained-bootstrap-20261129.json"
        self.assertTrue(receipt.is_file())
        (self.owner_root / "payload-three").write_bytes(b"three")
        second, replay = self.census()
        self.assertEqual(second.returncode, 0)
        self.assertEqual(replay, value)
        shown, readback = self.census("show-retained-census")
        self.assertEqual((shown.returncode, readback), (0, value))

    def test_census_refuses_changed_approval_and_never_restarts_a_crashed_intent(self):
        approval = self.census_approval()
        for changed in ({"id": "wsl-retained-bootstrap-20261129-again"}, {"max_entries": 200000}):
            with self.subTest(changed=changed):
                result, value = self.census(approval={**approval, **changed})
                self.assertEqual((result.returncode, value["status"]), (2, "REJECTED"))
        intent = {
            "schema": "omc-retained-census/1",
            "approval": approval,
            "status": "START_INTENT",
            **{name: approval[name] for name in ("host_uid", "policy_sha256", "runner_sha256", "python_sha256")},
        }
        path = self.owner_root / "retained-census-wsl-retained-bootstrap-20261129.json"
        path.write_text(json.dumps(intent))
        (self.owner_root / "would-be-counted").write_bytes(b"no second scan")
        result, replay = self.census()
        self.assertEqual((result.returncode, replay["status"]), (0, "START_INTENT"))
        self.assertNotIn("retained_bytes", replay)

    def test_followup_census_has_its_own_budget_and_cannot_reopen_bootstrap(self):
        _, bootstrap = self.census()
        followup = self.census_approval(id="wsl-retained-complete-20261204", max_entries=3_000_000)
        for invalid in (dict(followup, max_entries=3_000_001), dict(followup, max_seconds=61),
                        self.census_approval(max_entries=3_000_000)):
            rejected, result = self.census(approval=invalid)
            self.assertEqual((rejected.returncode, result["status"]), (2, "REJECTED"))
        completed, value = self.census(approval=followup)
        self.assertEqual((completed.returncode, value["status"]), (0, "COMPLETE"))
        self.assertEqual(value["approval"], followup)
        (self.owner_root / "after-followup").write_bytes(b"must not count on replay")
        self.assertEqual(self.census(approval=followup)[1], value)
        self.assertEqual(self.census("show-retained-census")[1], bootstrap)

    def test_census_active_or_busy_owner_does_not_publish_a_complete_measurement(self):
        active = self.owner_root / "runs" / "active"
        active.mkdir()
        (active / "run.json").write_text(json.dumps({"status": "RUNNING"}))
        result, value = self.census()
        self.assertEqual((result.returncode, value["status"], value["reason"]), (0, "INCOMPLETE", "ACTIVE_OWNER_RUN"))


if __name__ == "__main__":
    unittest.main()
