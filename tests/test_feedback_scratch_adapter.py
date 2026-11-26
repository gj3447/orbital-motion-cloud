import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import os
import subprocess
import sys
from types import SimpleNamespace

from scripts import feedback_scratch_adapter as adapter


def sha(raw): return hashlib.sha256(raw).hexdigest()


class ScratchFeedbackAdapterTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.state = self.root / "state"; self.state.mkdir(mode=0o700)
        self.worker = self.root / "worker.py"
        self.worker.write_text('''import json,os,pathlib,hashlib\nsource=pathlib.Path(os.environ["OMC_CLUSTER_SOURCE"]);workspace=source.parent;out=workspace/"artifacts";out.mkdir(exist_ok=True)\nrequest=json.loads(pathlib.Path(os.environ["OMC_CLUSTER_REQUEST"]).read_text()); data=b"fixture"; (out/"feedback-browser.json").write_bytes(data)\nrow={"name":"feedback-browser.json","bytes":len(data),"sha256":hashlib.sha256(data).hexdigest()}\nresult={"schema":"hoh-feedback-cluster-result/1","state":"PASS","archiveSha256":request["archive_sha256"],"baseCommit":request["revision"],"node":os.environ["OMC_CLUSTER_NODE"],"settlementBinding":request.get("settlement_binding"),"artifacts":[row]}\npathlib.Path(os.environ["OMC_CLUSTER_RESULT"]).write_text(json.dumps(result))\n''')
        self.worker.chmod(0o700)
        self.run_id = "scratch-feedback-fixture-01"
        self.metadata = {"baseCommit": "a" * 40, "candidateDigest": "b" * 64,
                         "transport": {"format": "gzip-tar", "sha256": "c" * 64, "members": 2}}

    def tearDown(self): self.temp.cleanup()

    def emit(self, output):
        import io, tarfile
        with tarfile.open(fileobj=output, mode="w|") as archive:
            for name, raw in {"candidate.tar.gz": b"candidate", "feedback-input.json": b"metadata"}.items():
                item = tarfile.TarInfo(name); item.size = len(raw); archive.addfile(item, io.BytesIO(raw))

    def request(self, stage):
        raw = {"archive_sha256": stage["archive_sha256"], "revision": "a" * 40, "key": self.run_id,
               "task": "feedback-browser", "memory_bytes": 3 * 1024**3, "timeout_seconds": 1200,
               "input_sha256": "", "policy_sha256": "d" * 64, "runner_sha256": "e" * 64, "disk_bytes": 2 * 1024**3}
        raw["input_sha256"] = sha(adapter.encoded({"archive_sha256": raw["archive_sha256"], "revision": raw["revision"]}))
        path = self.root / "request.json"; path.write_text(json.dumps(raw)); return path

    def test_sealed_stage_runs_worker_and_collects_declared_artifact(self):
        stage = adapter.package_stage(self.state, self.run_id, self.metadata, self.emit, self.worker)
        sealed = adapter.seal_request(self.state, self.run_id, self.request(stage))
        self.assertFalse(sealed["settlement_bound"])
        result = adapter.run_stage(self.state, self.run_id, node="host:fixture", managed=False)
        self.assertEqual(result["status"], "SUCCEEDED")
        self.assertEqual(result["artifacts"][0]["name"], "feedback-browser.json")

    def test_request_or_worker_mutation_is_rejected_before_execution(self):
        stage = adapter.package_stage(self.state, self.run_id, self.metadata, self.emit, self.worker)
        request = json.loads(self.request(stage).read_text()); request["revision"] = "0" * 40
        bad = self.root / "bad.json"; bad.write_text(json.dumps(request))
        with self.assertRaisesRegex(ValueError, "does not bind"):
            adapter.seal_request(self.state, self.run_id, bad)
        adapter.seal_request(self.state, self.run_id, self.request(stage))
        self.worker.write_text("changed")
        with self.assertRaisesRegex(ValueError, "worker changed"):
            adapter.run_stage(self.state, self.run_id, node="host:fixture", managed=False)

    def test_settlement_binding_is_preserved_through_the_worker_result(self):
        stage = adapter.package_stage(self.state, self.run_id, self.metadata, self.emit, self.worker)
        path = self.request(stage); request = json.loads(path.read_text())
        binding = {"schema": "mhc-hoh-test-credit-binding/1", "job_id": self.run_id, "terms_digest": "f" * 64}
        request["settlement_binding"] = binding
        request["input_sha256"] = sha(adapter.encoded({"archive_sha256": request["archive_sha256"],
                                                       "revision": request["revision"], "settlement_binding": binding}))
        path.write_text(json.dumps(request))
        adapter.seal_request(self.state, self.run_id, path)
        self.assertEqual(adapter.run_stage(self.state, self.run_id, node="host:fixture", managed=False)["status"], "SUCCEEDED")

    def test_managed_execution_requires_the_scratch_owner_lease(self):
        stage = adapter.package_stage(self.state, self.run_id, self.metadata, self.emit, self.worker)
        adapter.seal_request(self.state, self.run_id, self.request(stage))
        with self.assertRaisesRegex(ValueError, "managed scratch reservation"):
            adapter.run_stage(self.state, self.run_id, node="host:fixture")

    def test_live_entry_refuses_execution_without_a_hoh_campaign_binding(self):
        raw = adapter.encoded({"schema": "omc-feedback-scratch-input/1", "run_id": self.run_id})
        with patch.object(adapter, "managed_scratch_state", return_value=self.state):
            with self.assertRaisesRegex(ValueError, "Scratch input"):
                adapter.run_live(self.root, self.run_id, "host:fixture", raw, 1200)

    def test_live_entry_runs_only_after_a_bound_campaign_issues_the_exact_attempt(self):
        class Controller:
            def package(controller_self, mode):
                self.assertEqual(mode, "verify")
                return self.metadata, {}, self.emit
        first_state = self.root / "first-stage"; first_state.mkdir()
        first = adapter.package_stage(first_state, self.run_id, self.metadata, self.emit, self.worker)
        rule = {"archive": first["archive_sha256"], "seconds": 2400, "attempts": 2}
        campaign = {"schema": "hoh-feedback-scratch-campaign/1", "budget": "d01-scratch-memory-20261126",
                    "run_id": self.run_id, "archive_sha256": first["archive_sha256"], "node": "host:fixture",
                    "memory_bytes": 3 * 1024**3, "timeout_seconds": 1200}
        raw = adapter.encoded({"schema": "omc-feedback-scratch-input/1", "run_id": self.run_id, "campaign": campaign})
        cache = self.root / "managed-cache"; cache.mkdir()
        hoh_root = self.root / "hoh"; (hoh_root / "scripts").mkdir(parents=True)
        (hoh_root / "scripts" / "feedback-cluster-worker.py").write_bytes(self.worker.read_bytes())
        with patch.object(adapter, "managed_scratch_state", return_value=self.state), \
                patch.object(adapter, "campaign_binding", return_value=(Controller(), rule)), \
                patch.object(adapter, "runtime_preflight", return_value={"status": "READY"}), \
                patch.dict(os.environ, {"STORAGE_PROJECT_CACHE": str(cache)}, clear=False):
            value = adapter.run_live(hoh_root, self.run_id, "host:fixture", raw, 1200, fixture=True)
        self.assertEqual(value["status"], "SUCCEEDED")
        second = self.root / "second-reservation"; second.mkdir()
        with patch.object(adapter, "managed_scratch_state", return_value=second), \
                patch.object(adapter, "campaign_binding", return_value=(Controller(), rule)), \
                patch.dict(os.environ, {"STORAGE_PROJECT_CACHE": str(cache)}, clear=False):
            replay = adapter.run_live(hoh_root, self.run_id, "host:fixture", raw, 1200, fixture=True)
            self.assertTrue(replay["replayed"])
            altered = adapter.encoded({"schema": "omc-feedback-scratch-input/1", "run_id": self.run_id,
                "campaign": campaign, "settlement_binding": {"schema": "mhc-hoh-test-credit-binding/1",
                "job_id": self.run_id, "terms_digest": "f" * 64}})
            with self.assertRaisesRegex(ValueError, "another input"):
                adapter.run_live(hoh_root, self.run_id, "host:fixture", altered, 1200, fixture=True)

    def test_real_hoh_worker_offline_mode_stops_before_runtime_download(self):
        worker = Path(__file__).resolve().parents[2] / "HOH" / "scripts" / "feedback-cluster-worker.py"
        if not worker.is_file():
            self.skipTest("HOH worker checkout is unavailable")
        source, cache = self.root / "source", self.root / "cache"
        source.mkdir(); cache.mkdir()
        metadata = {"schema": "hoh-feedback-cluster-input/1", "mode": "prepare", "baseCommit": "c" * 40,
                    "sourceScope": "FIXTURE", "candidateDigest": "d" * 64, "files": {}}
        (source / "feedback-input.json").write_text(json.dumps(metadata))
        request = {"archive_sha256": "e" * 64, "revision": "c" * 40, "key": self.run_id,
                   "task": "feedback-browser", "memory_bytes": 3 * 1024**3, "timeout_seconds": 1200,
                   "input_sha256": "f" * 64, "policy_sha256": "1" * 64, "runner_sha256": "2" * 64}
        request_path, result_path = self.root / "request.json", self.root / "result.json"
        request_path.write_text(json.dumps(request))
        env = {**os.environ, "OMC_CLUSTER_SOURCE": str(source), "OMC_CLUSTER_CACHE": str(cache),
               "OMC_CLUSTER_RESULT": str(result_path), "OMC_CLUSTER_REQUEST": str(request_path),
               "OMC_CLUSTER_NODE": "host:fixture", "OMC_FEEDBACK_OFFLINE": "1"}
        value = subprocess.run([sys.executable, str(worker)], cwd=self.root, env=env, capture_output=True, text=True)
        self.assertNotEqual(value.returncode, 0)
        self.assertIn("Offline runtime requires pinned Node", value.stderr)
        self.assertEqual(json.loads(result_path.read_text())["state"], "FAIL")
        self.assertFalse((self.root / "node.tar.xz").exists())
        self.assertFalse((self.root / "deb").exists())


if __name__ == "__main__": unittest.main()
