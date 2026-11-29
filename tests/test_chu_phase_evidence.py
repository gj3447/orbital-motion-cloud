import hashlib
import json
from pathlib import Path
import tempfile
import unittest

from scripts import chu_phase_evidence as evidence
from scripts import async_phase_evidence as phase
from scripts import owner_receipt


def _sha(raw):
    return hashlib.sha256(raw).hexdigest()


class ChuPhaseEvidenceTests(unittest.TestCase):
    def _fixture(self, root):
        local = Path(root) / "chu" / "run-1"; local.mkdir(parents=True)
        runs = Path(root) / "runs"; run_dir = runs / "run-1"; run_dir.mkdir(parents=True)
        archive = b"fixed archive bytes"
        archive_sha = _sha(archive)
        revision = "a" * 40
        body = json.dumps({"archive_sha256": archive_sha, "revision": revision},
                          sort_keys=True, separators=(",", ":")).encode()
        input_sha = _sha(body); program_sha = "b" * 64
        native_request = {
            "key": "run-1", "task": "chu-check", "memory_bytes": evidence.CHU_MEMORY_BYTES,
            "timeout_seconds": 3600, "policy_sha256": "c" * 64, "runner_sha256": "d" * 64,
            "archive_sha256": archive_sha, "revision": revision, "input_sha256": input_sha,
        }
        node = {"uid": "host:dgx", "python_sha256": "e" * 64,
                "policy_sha256": native_request["policy_sha256"],
                "runner_sha256": native_request["runner_sha256"]}
        binding = owner_receipt.bind(node, native_request, input_sha, "cluster-job")
        artifact_bytes = {"chu-report.json": b"checked", "chu-evidence.ttl": b"evidence"}
        artifacts = [{"name": name, "sha256": _sha(raw), "bytes": len(raw)}
                     for name, raw in sorted(artifact_bytes.items())]
        receipt = {**binding["expected"], "status": "SUCCEEDED", "returncode": 0,
                   "started_at_epoch": 110.0, "finished_at_epoch": 120.0,
                   "task_result": {"schema": "omc-chu-check/1", "state": "success",
                                   "archiveSha256": archive_sha, "repository": "gj3447/CHU",
                                   "revision": revision, "node": "host:dgx", "artifacts": artifacts}}
        request = {"program": "chu-ci-check", "program_sha256": program_sha, "catalog_sha256": "f" * 64,
                   "input_sha256": input_sha, "memory": evidence.CHU_MEMORY_BYTES, "on": "dgx",
                   "prefer": "auto", "binding_schema": "omc-launch-intent/2",
                   "execution_binding_sha256": "1" * 64}
        result = {"run_id": "run-1", "status": "SUCCEEDED", "returncode": 0,
                  "execution_host_uid": "host:dgx", "request": request, "owner_receipt": receipt}
        context = evidence.start(local, run_id="run-1", program_sha256=program_sha, request_body=body,
                                 stage_bytes=archive,
                                 stage_result={"sha256": archive_sha, "bytes": len(archive), "reused": False},
                                 stage_started_at=100.0, stage_finished_at=101.0)
        context = evidence.bind_launch(context, result)
        evidence.record_verifier(context, status="SUCCEEDED", started_at=110.0, finished_at=120.0, receipt=receipt)
        for name, raw in artifact_bytes.items():
            evidence.artifact_path(local, name).write_bytes(raw)
        evidence.record_collector(context, status="SUCCEEDED", started_at=121.0, finished_at=122.0,
                                  artifacts=artifacts)
        run = {"schema": "omc-program-run/1", "run_id": "run-1", "status": "SUCCEEDED", "returncode": 0,
               "node": "dgx", "execution_host_uid": "host:dgx", "request": request,
               "native_request_binding": binding, "owner_receipt": receipt,
               "plan": {"status": "READY", "selected": "dgx", "candidates": [{"node": "dgx", "eligible": True,
                   "host_uid": "host:dgx", "observation": {"at": 100.0, "ttl": 30}}]}}
        run_raw = json.dumps(run, sort_keys=True, separators=(",", ":")).encode(); (run_dir / "run.json").write_bytes(run_raw)
        reference = evidence.reference(context, run_raw)
        record = {"schema": "omc-chu-ci-run/1", "runId": "run-1", "repository": "gj3447/CHU",
                  "revision": revision, "archiveSha256": archive_sha, "stageReused": False,
                  "status": "SUCCEEDED", "taskState": "success", "phaseEvidence": reference}
        record_path = local / "record.json"; record_path.write_text(json.dumps(record, sort_keys=True))
        return record_path, runs, program_sha, input_sha, run_dir, record

    def _read(self, fixture):
        record_path, runs, program_sha, input_sha, *_ = fixture
        return evidence.read_chu_timing_sample(record_path, runs_root=runs,
                                                expected_program_sha256=program_sha,
                                                expected_input_sha256=input_sha, now=130.0)

    def test_complete_bound_sample_is_eligible(self):
        with tempfile.TemporaryDirectory() as folder:
            value = self._read(self._fixture(folder))
        self.assertEqual(value["status"], "ELIGIBLE")
        self.assertEqual(value["memory_bytes"], evidence.CHU_MEMORY_BYTES)
        self.assertFalse(value["stage_reused"])

    def test_stage_tamper_is_held(self):
        with tempfile.TemporaryDirectory() as folder:
            fixture = self._fixture(folder)
            (fixture[0].parent / evidence.STAGE_FILE).write_bytes(b"tampered")
            value = self._read(fixture)
        self.assertEqual(value["status"], "HELD")

    def test_stale_owner_observation_is_held(self):
        with tempfile.TemporaryDirectory() as folder:
            fixture = self._fixture(folder); record_path, _, _, _, run_dir, record = fixture
            run = json.loads((run_dir / "run.json").read_text())
            run["owner_receipt"]["started_at_epoch"] = 131.0
            run["owner_receipt"]["finished_at_epoch"] = 132.0
            raw = json.dumps(run, sort_keys=True, separators=(",", ":")).encode(); (run_dir / "run.json").write_bytes(raw)
            record["phaseEvidence"]["launch_run_sha256"] = _sha(raw); record_path.write_text(json.dumps(record, sort_keys=True))
            value = self._read(fixture)
        self.assertEqual(value["status"], "HELD")

    def test_non_successful_record_never_becomes_a_sample(self):
        with tempfile.TemporaryDirectory() as folder:
            fixture = self._fixture(folder); record = json.loads(fixture[0].read_text())
            record["taskState"] = "failure"; fixture[0].write_text(json.dumps(record, sort_keys=True))
            value = self._read(fixture)
        self.assertEqual(value["status"], "HELD")

    def test_missing_worker_artifact_is_held(self):
        with tempfile.TemporaryDirectory() as folder:
            fixture = self._fixture(folder)
            (fixture[0].parent / "chu-evidence.ttl").unlink()
            value = self._read(fixture)
        self.assertEqual(value["status"], "HELD")

    def test_stale_sample_is_held(self):
        with tempfile.TemporaryDirectory() as folder:
            fixture = self._fixture(folder)
            record_path, runs, program_sha, input_sha, *_ = fixture
            value = evidence.read_chu_timing_sample(
                record_path, runs_root=runs, expected_program_sha256=program_sha,
                expected_input_sha256=input_sha,
                now=120.0 + phase.MAX_NATIVE_SAMPLE_AGE_SECONDS + 1)
        self.assertEqual(value["status"], "HELD")

    def test_phase_window_that_misses_native_execution_is_held(self):
        with tempfile.TemporaryDirectory() as folder:
            fixture = self._fixture(folder); record_path, *_rest, record = fixture
            evidence_path = record_path.parent / evidence.EVIDENCE_FILE
            value = json.loads(evidence_path.read_text())
            value["attempts"][0]["phases"][1].update(started_at_epoch=121.0, finished_at_epoch=122.0)
            value["attempts"][0]["phases"][2].update(started_at_epoch=123.0, finished_at_epoch=124.0)
            raw = json.dumps(value, sort_keys=True, separators=(",", ":")).encode(); evidence_path.write_bytes(raw)
            record["phaseEvidence"]["evidence_sha256"] = _sha(raw)
            record_path.write_text(json.dumps(record, sort_keys=True))
            sample = self._read(fixture)
        self.assertEqual(sample["status"], "HELD")

    def test_fixture_has_one_nonduplicated_attempt(self):
        with tempfile.TemporaryDirectory() as folder:
            fixture = self._fixture(folder)
            raw = json.loads((fixture[0].parent / evidence.EVIDENCE_FILE).read_text())
        self.assertEqual(len(raw["attempts"]), 1)
        self.assertEqual([item["name"] for item in raw["attempts"][0]["phases"]],
                         ["archive_stage", "verifier", "collector"])


if __name__ == "__main__":
    unittest.main()
