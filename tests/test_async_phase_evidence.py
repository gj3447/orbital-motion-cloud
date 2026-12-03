import copy
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import time
import unittest
from datetime import datetime, timezone
from unittest.mock import patch

from scripts import async_phase_evidence as evidence
from scripts import feedback_scratch_adapter as scratch


INPUT = "a" * 64
ARCHIVE = "b" * 64


def artifact(name, digest):
    return {"name": name, "sha256": digest, "bytes": 12}


def phase(name, start, finish, status="SUCCEEDED", attempt_id="attempt-one"):
    incoming = INPUT if name == "archive_stage" else ARCHIVE
    outgoing = ARCHIVE if status == "SUCCEEDED" else None
    return {"name": name, "status": status, "run_id": "run-one", "attempt_id": attempt_id,
            "started_at_epoch": start, "finished_at_epoch": finish,
            "input_artifact": artifact("input" if name == "archive_stage" else "archive", incoming),
            "output_artifact": artifact("archive", outgoing) if outgoing else None}


def attempt():
    return {"schema": evidence.ATTEMPT_SCHEMA, "run_id": "run-one", "attempt_id": "attempt-one",
            "program_sha256": INPUT, "input_sha256": INPUT, "clock": "COORDINATOR_EPOCH_SECONDS",
            "phases": [phase("archive_stage", 1, 2), phase("verifier", 2, 3), phase("collector", 3, 4)]}


class AsyncPhaseEvidenceTests(unittest.TestCase):
    def adapter_native_sample(self, directory, *, run_id):
        directory = Path(directory).resolve()
        receipt_id = hashlib.md5(run_id.encode()).hexdigest()
        project = directory / "adapter-project"
        work = project / "runs" / ("omc-" + run_id + "-" + receipt_id)
        state = work / "artifacts" / "feedback-scratch"
        state.mkdir(parents=True)
        worker = directory / (run_id + "-worker.py")
        worker.write_text(
            '''import hashlib,json,os,pathlib
source=pathlib.Path(os.environ["OMC_CLUSTER_SOURCE"])
workspace=source.parent
artifacts=workspace/"artifacts"
artifacts.mkdir(exist_ok=True)
request=json.loads(pathlib.Path(os.environ["OMC_CLUSTER_REQUEST"]).read_text())
raw=b"fixture"
(artifacts/"feedback-browser.json").write_bytes(raw)
item={"name":"feedback-browser.json","bytes":len(raw),"sha256":hashlib.sha256(raw).hexdigest()}
result={"schema":"hoh-feedback-cluster-result/1","state":"PASS","archiveSha256":request["archive_sha256"],
"baseCommit":request["revision"],"node":os.environ["OMC_CLUSTER_NODE"],
"settlementBinding":request.get("settlement_binding"),"artifacts":[item]}
pathlib.Path(os.environ["OMC_CLUSTER_RESULT"]).write_text(json.dumps(result))
''')
        worker.chmod(0o700)
        metadata = {
            "baseCommit": "a" * 40, "candidateDigest": "b" * 64,
            "transport": {"format": "gzip-tar", "sha256": "c" * 64, "members": 2},
        }
        def emit(output):
            with tarfile.open(fileobj=output, mode="w|") as archive:
                for name, raw in {"candidate.tar.gz": b"candidate", "feedback-input.json": b"metadata"}.items():
                    entry = tarfile.TarInfo(name)
                    entry.size = len(raw)
                    archive.addfile(entry, io.BytesIO(raw))
        manifest = scratch.package_stage(state, run_id, metadata, emit, worker)
        campaign = {
            "schema": "hoh-feedback-scratch-campaign/1", "budget": "d01-scratch-memory-20261126",
            "run_id": run_id, "archive_sha256": manifest["archive_sha256"], "node": "host:dev-01",
            "memory_bytes": 3 * 1024**3, "timeout_seconds": 1200,
        }
        envelope = {"schema": "omc-feedback-scratch-input/1", "run_id": run_id, "campaign": campaign}
        raw_input = scratch.encoded(envelope)
        request = {
            "archive_sha256": manifest["archive_sha256"], "revision": manifest["revision"], "key": run_id,
            "task": "feedback-browser", "memory_bytes": 3 * 1024**3, "timeout_seconds": 1200,
            "input_sha256": hashlib.sha256(raw_input).hexdigest(),
            "policy_sha256": "d" * 64, "runner_sha256": "e" * 64, "disk_bytes": 2 * 1024**3,
        }
        request_path = directory / (run_id + "-request.json")
        request_path.write_text(json.dumps(request))
        scratch.seal_request(state, run_id, request_path, input_raw=raw_input)
        expected_attempt = "attempt-" + hashlib.sha256(
            (run_id + "\0reservation:" + receipt_id).encode()).hexdigest()[:32]
        task = scratch.run_stage(state, run_id, node="host:dev-01", managed=False, attempt_id=expected_attempt)
        self.assertEqual(task["status"], "SUCCEEDED")
        launch_root = directory / "adapter-launch"
        run = launch_root / "runs" / run_id
        run.mkdir(parents=True)
        (run / "input").write_bytes(raw_input)
        stdout = json.dumps(task, ensure_ascii=False, sort_keys=True).encode()
        (run / "stdout").write_bytes(stdout)
        finished = datetime.now(timezone.utc)
        now = finished.timestamp()
        receipt = {
            "schema": "storage-job-receipt/v1", "id": receipt_id,
            "label": "omc-" + run_id, "exit_code": 0, "reason": "command completed",
            "ram_limit_bytes": 3 * 1024**3, "swap_limit_bytes": 0,
            "started_at": datetime.fromtimestamp(now - 20, timezone.utc).isoformat(),
            "finished_at": finished.isoformat(),
            "work_dir": str(work), "project": "adapter-project",
        }
        (run / "stderr").write_text(json.dumps(receipt) + "\n")
        record = {
            "schema": "omc-program-run/1", "run_id": run_id, "status": "SUCCEEDED",
            "returncode": 0, "transport_error": None, "execution_owner": "scratch",
            "execution_host_uid": "host:dev-01", "node": "dev-01",
            "request": {"on": "dev-01", "memory": 3 * 1024**3,
                        "input_sha256": hashlib.sha256(raw_input).hexdigest(),
                        "program": "feedback-browser", "program_sha256": "d" * 64,
                        "execution_binding_sha256": "e" * 64},
            "plan": {"selected": "dev-01", "memory_bytes": 3 * 1024**3},
            "stdout_sha256": hashlib.sha256(stdout).hexdigest(),
        }
        record_path = run / "run.json"
        record_path.write_text(json.dumps(record))
        receipts = directory / "receipts"
        receipts.mkdir(exist_ok=True)
        (receipts / (receipt["id"] + ".json")).write_text(json.dumps(receipt))
        effect = {**task,
            "schema": "omc-feedback-scratch-effect/1", "run_id": run_id, "status": "SUCCEEDED",
            "input_sha256": hashlib.sha256(raw_input).hexdigest(), "campaign_sha256": hashlib.sha256(
                scratch.encoded(campaign)).hexdigest(), "worker_sha256": manifest["worker_sha256"],
        }
        effects = project / "cache" / "feedback-scratch-effects"
        effects.mkdir(parents=True, exist_ok=True)
        (effects / (run_id + ".json")).write_text(json.dumps(effect))
        return {"run_record": record_path, "archive_sha256": manifest["archive_sha256"],
                "worker_sha256": manifest["worker_sha256"], "host_uid": "host:dev-01",
                "now": now, "receipts": receipts, "launch_default": launch_root / "catalog.json"}

    def native_sample(self, directory, *, run_id, attempt_id=None, archive_sha256=None,
                      worker_sha256=INPUT, host_uid="host:dev-01", receipt_id=None):
        directory = Path(directory).resolve()
        now = time.time()
        receipt_id = receipt_id or hashlib.md5(run_id.encode()).hexdigest()
        project = directory / "project"
        work = project / "runs" / ("omc-" + run_id + "-" + receipt_id)
        stage = work / "artifacts" / "feedback-scratch" / run_id
        stage.mkdir(parents=True)
        stage_archive = stage / "stage.tar"
        stage_archive.write_bytes(("stage-" + run_id).encode())
        archive_sha256 = archive_sha256 or hashlib.sha256(stage_archive.read_bytes()).hexdigest()
        campaign = {
            "schema": "hoh-feedback-scratch-campaign/1", "budget": "d01-scratch-memory-20261126",
            "run_id": run_id, "archive_sha256": archive_sha256, "node": "host:dev-01",
            "memory_bytes": 3 * 1024**3, "timeout_seconds": 1200,
        }
        envelope = {"schema": "omc-feedback-scratch-input/1", "run_id": run_id, "campaign": campaign}
        input_raw = json.dumps(envelope, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
        input_sha256 = hashlib.sha256(input_raw).hexdigest()
        (stage / "input.json").write_bytes(input_raw)
        (stage / "stage.json").write_text(json.dumps({
            "schema": "omc-feedback-scratch-stage/1", "run_id": run_id,
            "archive_sha256": archive_sha256, "worker_sha256": worker_sha256,
            "revision": "a" * 40,
        }))
        verifier_result = stage / "result.json"
        artifact_digest = hashlib.sha256(b"x").hexdigest()
        verifier_result.write_text(json.dumps({
            "schema": "hoh-feedback-cluster-result/1", "state": "PASS",
            "archiveSha256": archive_sha256, "baseCommit": "a" * 40,
            "artifacts": [{"name": "feedback-browser.json", "bytes": 1, "sha256": artifact_digest}],
        }))
        artifacts = [{"name": "feedback-browser.json", "bytes": 1, "sha256": artifact_digest}]
        artifact_directory = stage / "artifacts"
        artifact_directory.mkdir()
        (artifact_directory / "feedback-browser.json").write_bytes(b"x")
        collected_raw = json.dumps({"artifacts": artifacts}, ensure_ascii=False,
                                   sort_keys=True, separators=(",", ":")).encode()
        expected_attempt = attempt_id or ("attempt-" + hashlib.sha256(
            (run_id + "\0reservation:" + receipt_id).encode()).hexdigest()[:32])
        evidence_row = {
            "schema": evidence.ATTEMPT_SCHEMA, "run_id": run_id,
            "attempt_id": expected_attempt,
            "program_sha256": worker_sha256, "input_sha256": input_sha256,
            "clock": "COORDINATOR_EPOCH_SECONDS",
            "phases": [
                {"name": "archive_stage", "status": "SUCCEEDED", "run_id": run_id, "attempt_id": expected_attempt,
                 "started_at_epoch": now - 2.9, "finished_at_epoch": now - 2.8,
                 "input_artifact": {"name": "input.json", "sha256": input_sha256, "bytes": len(input_raw)},
                 "output_artifact": {"name": "stage.tar", "sha256": archive_sha256, "bytes": stage_archive.stat().st_size}},
                {"name": "verifier", "status": "SUCCEEDED", "run_id": run_id, "attempt_id": expected_attempt,
                 "started_at_epoch": now - 2.8, "finished_at_epoch": now - 2.7,
                 "input_artifact": {"name": "stage.tar", "sha256": archive_sha256, "bytes": stage_archive.stat().st_size},
                 "output_artifact": {"name": "result.json", "sha256": hashlib.sha256(verifier_result.read_bytes()).hexdigest(),
                                     "bytes": verifier_result.stat().st_size}},
                {"name": "collector", "status": "SUCCEEDED", "run_id": run_id, "attempt_id": expected_attempt,
                 "started_at_epoch": now - 2.7, "finished_at_epoch": now - 2.6,
                 "input_artifact": {"name": "result.json", "sha256": hashlib.sha256(verifier_result.read_bytes()).hexdigest(),
                                    "bytes": verifier_result.stat().st_size},
                 "output_artifact": {"name": "collected-artifacts.json", "sha256": hashlib.sha256(collected_raw).hexdigest(),
                                     "bytes": len(collected_raw)}},
            ],
        }
        audit = evidence.audit_attempt(evidence_row)
        result = {
            "schema": "omc-feedback-scratch-result/1", "run_id": run_id,
            "status": "SUCCEEDED", "returncode": 0, "artifacts": artifacts,
            "task_result_sha256": hashlib.sha256(json.dumps(
                json.loads(verifier_result.read_text()), ensure_ascii=False,
                sort_keys=True, separators=(",", ":")).encode()).hexdigest(),
            "async_phase_evidence": evidence_row, "async_phase_audit": audit,
        }
        launch_root = directory / "launch"
        run = launch_root / "runs" / run_id
        run.mkdir(parents=True)
        (run / "input").write_bytes(input_raw)
        stdout = json.dumps(result, ensure_ascii=False, sort_keys=True).encode()
        (run / "stdout").write_bytes(stdout)
        receipt = {
            "schema": "storage-job-receipt/v1",
            "id": receipt_id,
            "label": "omc-" + run_id, "exit_code": 0, "reason": "command completed",
            "ram_limit_bytes": 3 * 1024**3, "swap_limit_bytes": 0,
            "started_at": datetime.fromtimestamp(now - 3, timezone.utc).isoformat(),
            "finished_at": datetime.fromtimestamp(now - 2, timezone.utc).isoformat(),
            "work_dir": str(work), "project": "project",
        }
        (run / "stderr").write_text(json.dumps(receipt) + "\n")
        record = {
            "schema": "omc-program-run/1", "run_id": run_id,
            "status": "SUCCEEDED", "returncode": 0, "transport_error": None,
            "execution_owner": "scratch", "execution_host_uid": host_uid, "node": "dev-01",
            "request": {"on": "dev-01", "memory": 3 * 1024**3, "input_sha256": input_sha256,
                        "program": "feedback-browser", "program_sha256": "d" * 64,
                        "execution_binding_sha256": "e" * 64},
            "plan": {"selected": "dev-01", "memory_bytes": 3 * 1024**3},
            "stdout_sha256": hashlib.sha256(stdout).hexdigest(),
        }
        record_path = run / "run.json"
        record_path.write_text(json.dumps(record))
        receipts = directory / "receipts"
        receipts.mkdir(exist_ok=True)
        receipt_path = receipts / (receipt["id"] + ".json")
        receipt_path.write_text(json.dumps(receipt))
        effect = {**result,
            "schema": "omc-feedback-scratch-effect/1", "run_id": run_id, "status": "SUCCEEDED",
            "input_sha256": input_sha256, "campaign_sha256": hashlib.sha256(
                json.dumps(campaign, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest(),
            "worker_sha256": worker_sha256,
        }
        effects = project / "cache" / "feedback-scratch-effects"
        effects.mkdir(parents=True, exist_ok=True)
        (effects / (run_id + ".json")).write_text(json.dumps(effect))
        return {"run_record": record_path, "archive_sha256": archive_sha256,
                "worker_sha256": worker_sha256, "host_uid": host_uid, "now": now,
                "receipts": receipts, "launch_default": launch_root / "catalog.json"}

    def test_complete_sequential_attempt_is_eligible(self):
        result = evidence.audit_set({"schema": evidence.SET_SCHEMA, "attempts": [attempt()]})
        self.assertTrue(result["read_only"])
        self.assertEqual(result["automatic_route_selection"], "NOT_PERFORMED")
        self.assertEqual(result["held_attempts"], [])
        self.assertEqual(result["eligible_attempts"][0]["artifact_sha256"], ARCHIVE)
        self.assertEqual(result["eligible_attempts"][0]["phase_seconds"],
                         {"archive_stage": 1, "verifier": 1, "collector": 1})
        self.assertEqual(result["eligible_attempts"][0]["coordinator_elapsed_seconds"], 3)

    def test_failed_phase_can_be_recorded_without_an_output_artifact(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "evidence.json"
            common = dict(run_id="run-one", attempt_id="attempt-one", program_sha256=INPUT, input_sha256=INPUT)
            evidence.record_phase(path, phase_name="archive_stage", status="SUCCEEDED", started_at=1, finished_at=2,
                                  input_artifact=artifact("input", INPUT), output_artifact=artifact("archive", ARCHIVE), **common)
            evidence.record_phase(path, phase_name="verifier", status="UNKNOWN", started_at=2, finished_at=3,
                                  input_artifact=artifact("archive", ARCHIVE), output_artifact=None, **common)
            result = evidence.audit_set(json.loads(path.read_text()))
            self.assertEqual(result["eligible_attempts"], [])
            self.assertIn("PHASE_VERIFIER_UNKNOWN", result["held_attempts"][0]["hold_reasons"])

    def test_failed_or_unknown_phase_is_held_without_inventing_duration(self):
        for status in ("FAILED", "UNKNOWN"):
            with self.subTest(status=status):
                value = attempt(); value["phases"][1]["status"] = status
                value["phases"][1]["output_artifact"] = None
                value["phases"] = value["phases"][:2]
                held = evidence.audit_set({"schema": evidence.SET_SCHEMA, "attempts": [value]})["held_attempts"][0]
                self.assertIn("PHASE_VERIFIER_" + status, held["hold_reasons"])
                self.assertNotIn("elapsed_seconds", held)

    def test_overlap_cross_attempt_and_changed_artifact_are_not_eligible(self):
        value = attempt(); value["phases"][1]["started_at_epoch"] = 1.5
        self.assertIn("OVERLAPPING_COORDINATOR_PHASES", evidence.audit_set({"schema": evidence.SET_SCHEMA, "attempts": [value]})["held_attempts"][0]["hold_reasons"])
        foreign = attempt(); foreign["phases"][1]["attempt_id"] = "attempt-two"
        with self.assertRaisesRegex(ValueError, "different run or attempt"):
            evidence.audit_set({"schema": evidence.SET_SCHEMA, "attempts": [foreign]})
        changed = attempt(); changed["phases"][2]["input_artifact"]["sha256"] = "c" * 64
        with self.assertRaisesRegex(ValueError, "bound predecessor"):
            evidence.audit_set({"schema": evidence.SET_SCHEMA, "attempts": [changed]})

    def test_missing_phases_hold_one_attempt_without_rejecting_a_complete_attempt(self):
        partial = attempt(); partial["attempt_id"] = "attempt-two"; partial["phases"] = partial["phases"][:1]
        for row in partial["phases"]:
            row["attempt_id"] = "attempt-two"
        result = evidence.audit_set({"schema": evidence.SET_SCHEMA, "attempts": [attempt(), partial]})
        self.assertEqual(len(result["eligible_attempts"]), 1)
        self.assertEqual(result["held_attempts"][0]["hold_reasons"],
                         ["MISSING_PHASE_VERIFIER", "MISSING_PHASE_COLLECTOR"])

    def test_producer_records_each_phase_and_cli_audit_consumes_its_file(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "evidence.json"
            input_file = Path(directory) / "input"; input_file.write_bytes(b"input")
            archive_file = Path(directory) / "archive"; archive_file.write_bytes(b"archive")
            verified_file = Path(directory) / "verified"; verified_file.write_bytes(b"verified")
            collected_file = Path(directory) / "collected"; collected_file.write_bytes(b"collected")
            input_sha = hashlib.sha256(input_file.read_bytes()).hexdigest()
            common = dict(run_id="run-one", attempt_id="attempt-one", program_sha256=INPUT, input_sha256=input_sha)
            cli = [sys.executable, "-B", "cli.py", "async-evidence", "record-phase", "--evidence", str(path),
                   "--run-id", common["run_id"], "--attempt-id", common["attempt_id"],
                   "--program-sha256", INPUT, "--input-sha256", input_sha, "--status", "SUCCEEDED"]
            calls = [
                ["--phase", "archive_stage", "--input-file", str(input_file), "--output-file", str(archive_file),
                 "--started-at", "1", "--finished-at", "2"],
                ["--phase", "verifier", "--input-file", str(archive_file), "--output-file", str(verified_file),
                 "--started-at", "2", "--finished-at", "3"],
                ["--phase", "collector", "--input-file", str(verified_file), "--output-file", str(collected_file),
                 "--started-at", "3", "--finished-at", "4"],
            ]
            for command in calls:
                result = subprocess.run(cli + command, cwd=Path(__file__).parents[1], capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, result.stderr)
            audit = subprocess.run([sys.executable, "-B", "cli.py", "async-evidence", "audit", "--evidence",
                                    str(path), "--require-complete"], cwd=Path(__file__).parents[1],
                                   capture_output=True, text=True)
            self.assertEqual(audit.returncode, 0, audit.stderr)
            self.assertEqual(len(json.loads(audit.stdout)["eligible_attempts"]), 1)
            self.assertTrue(json.loads(path.read_text())["attempts"])
            repeated = subprocess.run(cli + calls[-1], cwd=Path(__file__).parents[1], capture_output=True, text=True)
            self.assertEqual(repeated.returncode, 0, repeated.stderr)
            with self.assertRaisesRegex(ValueError, "differs from retry"):
                evidence.record_phase(path, phase_name="collector", status="SUCCEEDED", started_at=4, finished_at=5,
                                      input_artifact=evidence._artifact_file(verified_file, "input"),
                                      output_artifact=evidence._artifact_file(collected_file, "output"), **common)

    def test_record_cannot_overwrite_a_native_result_file(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "result.json"
            original = {"schema": "omc-feedback-scratch-result/1", "run_id": "run-one",
                        "async_phase_evidence": attempt()}
            path.write_text(json.dumps(original))
            with self.assertRaisesRegex(ValueError, "only be read"):
                evidence.record_phase(path, run_id="run-two", attempt_id="attempt-two", program_sha256=INPUT,
                                      input_sha256=INPUT, phase_name="archive_stage", status="SUCCEEDED",
                                      input_artifact=artifact("input", INPUT), output_artifact=artifact("archive", ARCHIVE),
                                      started_at=1, finished_at=2)
            self.assertEqual(json.loads(path.read_text()), original)

    def test_native_scratch_receipt_admits_only_matching_result_and_next_plan_is_read_only(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            first = self.native_sample(directory, run_id="scratch-one")
            second = self.native_sample(directory, run_id="scratch-two",
                                        archive_sha256=first["archive_sha256"], receipt_id="b" * 32)
            with patch.object(evidence, "SCRATCH_RECEIPTS_ROOT", first["receipts"]), \
                    patch.object(evidence.launch, "DEFAULT", first["launch_default"]):
                sample = evidence.native_scratch_timing_sample(
                    first["run_record"], archive_sha256=first["archive_sha256"],
                    worker_sha256=first["worker_sha256"], host_uid=first["host_uid"], now=first["now"])
                self.assertEqual(sample["status"], "ELIGIBLE")
                self.assertEqual(sample["eligibility_scope"], "SETTLED_NATIVE_SCRATCH_RECEIPT_AND_STAGE_BYTES")
                pair = [{key: value for key, value in row.items() if key == "run_record"}
                        for row in (first, second)]
                plan = evidence.next_native_scratch_timing(
                    pair, archive_sha256=first["archive_sha256"], worker_sha256=first["worker_sha256"],
                    host_uid=first["host_uid"], now=first["now"])
                expected_binding = {
                    "program": "feedback-browser", "program_sha256": "d" * 64,
                    "execution_binding_sha256": "e" * 64,
                }
                bound = evidence.next_native_scratch_timing(
                    pair, archive_sha256=first["archive_sha256"], worker_sha256=first["worker_sha256"],
                    host_uid=first["host_uid"], now=first["now"], program_binding=expected_binding)
                changed = json.loads(second["run_record"].read_text())
                changed["request"]["program_sha256"] = "f" * 64
                second["run_record"].write_text(json.dumps(changed))
                held = evidence.next_native_scratch_timing(
                    pair, archive_sha256=first["archive_sha256"], worker_sha256=first["worker_sha256"],
                    host_uid=first["host_uid"], now=first["now"], program_binding=expected_binding)
            self.assertEqual(plan["status"], "READY_FOR_LATER_TIMING_PREDICTION")
            self.assertEqual(plan["automatic_route_selection"], "NOT_PERFORMED")
            self.assertEqual(len(plan["eligible_samples"]), 2)
            self.assertEqual(plan["phase_seconds_median"],
                             {"archive_stage": 0.1, "verifier": 0.1, "collector": 0.1})
            self.assertEqual(plan["coordinator_phase_gap_seconds_median"], 0.0)
            self.assertEqual(bound["status"], "READY_FOR_LATER_TIMING_PREDICTION")
            self.assertEqual(held["status"], "INSUFFICIENT_SAMPLES")
            self.assertEqual(held["held_samples"][0]["reason"], "PROGRAM_BINDING_CHANGED")

    def test_phase_timing_summary_keeps_unattributed_gap_distinct_from_phase_medians(self):
        phase_medians, gap = evidence.phase_timing_summary([
            {"phase_seconds": {"archive_stage": 1.0, "verifier": 2.0, "collector": 3.0},
             "coordinator_elapsed_seconds": 7.0},
            {"phase_seconds": {"archive_stage": 3.0, "verifier": 4.0, "collector": 5.0},
             "coordinator_elapsed_seconds": 16.0},
        ])
        self.assertEqual(phase_medians, {"archive_stage": 2.0, "verifier": 3.0, "collector": 4.0})
        self.assertEqual(gap, 2.5)
        with self.assertRaisesRegex(ValueError, "overlaps"):
            evidence.phase_timing_summary([
                {"phase_seconds": {"archive_stage": 1.0, "verifier": 1.0, "collector": 1.0},
                 "coordinator_elapsed_seconds": 2.0},
            ])

    def test_component_medians_are_not_added_to_predict_total(self):
        samples = [{"phase_seconds": dict(zip(evidence.PHASES, values)),
                    "coordinator_elapsed_seconds": 9.0} for values in [(7, 1, 1), (1, 7, 1), (1, 1, 7)]]
        components, gap = evidence.phase_timing_summary(samples)
        self.assertEqual((sum(components.values()), gap), (3.0, 0.0))
        self.assertEqual(evidence.statistics.median(s["coordinator_elapsed_seconds"] for s in samples), 9.0)

    def test_native_timing_reader_accepts_an_actual_adapter_stage_result(self):
        with tempfile.TemporaryDirectory() as temporary:
            sample = self.adapter_native_sample(Path(temporary), run_id="adapter-one")
            with patch.object(evidence, "SCRATCH_RECEIPTS_ROOT", sample["receipts"]), \
                    patch.object(evidence.launch, "DEFAULT", sample["launch_default"]):
                value = evidence.native_scratch_timing_sample(
                    sample["run_record"], archive_sha256=sample["archive_sha256"],
                    worker_sha256=sample["worker_sha256"], host_uid=sample["host_uid"], now=sample["now"])
            self.assertTrue(value["attempt_id"].startswith("attempt-"))

    def test_native_timing_reader_rechecks_collected_artifact_bytes(self):
        with tempfile.TemporaryDirectory() as temporary:
            sample = self.native_sample(Path(temporary), run_id="artifact-check")
            record = json.loads(sample["run_record"].read_text())
            work = Path(json.loads((sample["run_record"].parent / "stderr").read_text())["work_dir"])
            artifact = work / "artifacts" / "feedback-scratch" / "artifact-check" / "artifacts" / "feedback-browser.json"
            artifact.write_bytes(b"changed")
            with patch.object(evidence, "SCRATCH_RECEIPTS_ROOT", sample["receipts"]), \
                    patch.object(evidence.launch, "DEFAULT", sample["launch_default"]):
                with self.assertRaisesRegex(ValueError, "Worker artifact bytes differ"):
                    evidence.native_scratch_timing_sample(
                        sample["run_record"], archive_sha256=sample["archive_sha256"],
                        worker_sha256=sample["worker_sha256"], host_uid=sample["host_uid"], now=sample["now"])

    def test_plan_with_timing_consumes_only_two_matching_native_scratch_samples(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary).resolve()
            first = self.adapter_native_sample(directory, run_id="adapter-first")
            second = self.adapter_native_sample(directory, run_id="adapter-second")
            catalog = {
                "authority": "OWNER_LOCAL_CONFIGURATION",
                "nodes": {"dev-01": {"uid": "host:dev-01", "adapter": "scratch",
                                     "authority": "Dimension Walker", "max_job_bytes": 4 * 1024**3}},
                "programs": {"feedback-browser": {
                    "kind": "batch", "stdin": "workload-data", "memory_bytes": 3 * 1024**3,
                    "timeout_seconds": 1200, "max_output_bytes": 1024**2, "max_disk_bytes": 2 * 1024**3,
                    "profiles": {"dev-01": {"argv": [sys.executable], "cwd": str(directory),
                                              "executable_sha256": "a" * 64}},
                }},
            }
            binding = {
                "program": "feedback-browser",
                "program_sha256": evidence.launch.digest(catalog["programs"]["feedback-browser"]),
                "execution_binding_sha256": evidence.launch.execution_binding(catalog, "feedback-browser", "dev-01"),
            }
            for sample in (first, second):
                record = json.loads(sample["run_record"].read_text())
                record["request"].update(binding)
                sample["run_record"].write_text(json.dumps(record))
            target = directory / "target-input.json"
            target.write_text(json.dumps({
                "schema": "omc-feedback-scratch-input/1", "run_id": "target-run",
                "campaign": {"schema": "hoh-feedback-scratch-campaign/1",
                             "run_id": "target-run", "archive_sha256": first["archive_sha256"],
                             "node": "host:dev-01", "memory_bytes": 3 * 1024**3,
                             "timeout_seconds": 1200},
            }))
            hoh = directory / "HOH"
            worker = hoh / "scripts" / "feedback-cluster-worker.py"
            worker.parent.mkdir(parents=True)
            worker.write_bytes((directory / "adapter-first-worker.py").read_bytes())
            def fresh_decision(*_args, **_kwargs):
                return {"schema": "omc-program-plan/1", "program": "feedback-browser",
                        "memory_bytes": 3 * 1024**3, "status": "READY", "selected": "dev-01",
                        "candidates": [], "reservation_created": False}
            root = first["launch_default"].parent / "runs"
            with patch.object(evidence, "SCRATCH_RECEIPTS_ROOT", first["receipts"]), \
                    patch.object(evidence.launch, "DEFAULT", first["launch_default"]), \
                    patch.object(evidence, "HOH_OWNER_ROOT", hoh), \
                    patch.object(evidence.launch, "plan", side_effect=fresh_decision):
                value = evidence.launch.plan_with_timing(
                    catalog, "feedback-browser", root, (), target, on="dev-01",
                    scratch_timing_runs=("adapter-first", "adapter-second"))
                self.assertEqual(value["scratch_timing"]["status"], "READY_FOR_LATER_TIMING_PREDICTION",
                                 value["scratch_timing"])
                self.assertEqual(len(value["scratch_timing"]["eligible_samples"]), 2)
                self.assertIn("estimated_external_phase_seconds", value)
                self.assertEqual(value["estimated_external_phase_breakdown_seconds"],
                                 value["scratch_timing"]["phase_seconds_median"])
                self.assertEqual(value["estimated_external_phase_gap_seconds"],
                                 value["scratch_timing"]["coordinator_phase_gap_seconds_median"])
                changed = json.loads(second["run_record"].read_text())
                changed["request"]["execution_binding_sha256"] = "f" * 64
                second["run_record"].write_text(json.dumps(changed))
                held = evidence.launch.plan_with_timing(
                    catalog, "feedback-browser", root, (), target, on="dev-01",
                    scratch_timing_runs=("adapter-first", "adapter-second"))
            self.assertEqual(held["scratch_timing"]["status"], "INSUFFICIENT_SAMPLES")
            self.assertEqual(held["scratch_timing"]["held_samples"][0]["reason"], "PROGRAM_BINDING_CHANGED")
            self.assertNotIn("estimated_external_phase_seconds", held)
            self.assertNotIn("estimated_external_phase_breakdown_seconds", held)
            self.assertNotIn("estimated_external_phase_gap_seconds", held)

    def test_deadline_timing_worker_uses_the_owner_registry_and_pinned_adapter(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary).resolve()
            hoh = directory / "HOH"; scripts = hoh / "scripts"; scripts.mkdir(parents=True)
            worker = scripts / "feedback-cluster-worker.py"
            adopted = b'print("deadline worker")\n'
            worker.write_bytes(adopted)
            for argv in (["git", "init", str(hoh)], ["git", "-C", str(hoh), "config", "user.email", "fixture@example.test"],
                         ["git", "-C", str(hoh), "config", "user.name", "fixture"],
                         ["git", "-C", str(hoh), "add", "scripts/feedback-cluster-worker.py"],
                         ["git", "-C", str(hoh), "commit", "-m", "deadline"]):
                subprocess.run(argv, check=True, capture_output=True)
            revision = subprocess.check_output(["git", "-C", str(hoh), "rev-parse", "HEAD"], text=True).strip()
            worker_sha = hashlib.sha256(adopted).hexdigest()
            run_ids = ["deadline-timing-01", "deadline-timing-02"]
            rule = {"file": "deadline.json", "attempts": 2, "seconds": 2400, "perNode": 2,
                    "archive": "a" * 64, "node": "dev-01", "runIds": run_ids,
                    "memoryBytes": 3 * 1024**3, "workerRevision": revision, "workerSha256": worker_sha}
            controller = scripts / "feedback-cluster.py"
            registry = {"d01-scratch-memory-20261126": {"archive":rule["archive"], "file":"original.json",
                                                        "runIds":["original-one", "original-two"]},
                        evidence.DEADLINE_SCRATCH_BUDGET: rule}
            text = "BUDGETS = " + repr(registry) + "\n"
            controller.write_text(text)
            campaign = {"schema": "hoh-feedback-scratch-campaign/1", "budget": evidence.DEADLINE_SCRATCH_BUDGET,
                        "run_id": run_ids[0], "archive_sha256": rule["archive"], "node": "host:dev-01",
                        "memory_bytes": 3 * 1024**3, "timeout_seconds": 1200}
            adapter = directory / "adapter.py"
            adapter.write_text(f"DEV01_OFFLINE_DEADLINE_WORKER_REVISION = {revision!r}\n"
                               f"DEV01_OFFLINE_DEADLINE_WORKER_SHA256 = {worker_sha!r}\n")
            profile = {"argv": [str(adapter), "run-live-dev01-offline-deadline", "--id-from-input"],
                       "executable_sha256": hashlib.sha256(adapter.read_bytes()).hexdigest()}
            with patch.object(scratch, "DEFAULT_HOH_ROOT", hoh):
                worker.write_bytes(b"shared checkout uses another revision")
                binding = evidence.scratch_timing_worker_binding(profile, campaign, owner_root=hoh)
                self.assertEqual(binding, {"mode": "DEADLINE_GIT_OBJECT", "worker_sha256": worker_sha,
                                           "worker_revision": revision, "adapter_executable_sha256": profile["executable_sha256"],
                                           "owner_controller_sha256": hashlib.sha256(controller.read_bytes()).hexdigest()})
                with self.assertRaisesRegex(ValueError, "adapter bytes changed"):
                    evidence.scratch_timing_worker_binding({**profile, "executable_sha256":"b"*64}, campaign, owner_root=hoh)
                controller.write_text(text + "BUDGETS.pop(" + repr(evidence.DEADLINE_SCRATCH_BUDGET) + ")\n")
                with self.assertRaisesRegex(ValueError, "unavailable"):
                    evidence.scratch_timing_worker_binding(profile, campaign, owner_root=hoh)
                controller.write_text("BUDGETS = {}\n")
                with self.assertRaisesRegex(ValueError, "unavailable"):
                    evidence.scratch_timing_worker_binding(profile, campaign, owner_root=hoh)
            worker.write_bytes(adopted)
            legacy = {"argv": ["adapter", "run-live", "--worker-sha256", worker_sha],
                      "executable_sha256": "a" * 64}
            self.assertEqual(evidence.scratch_timing_worker_binding(
                legacy, {"schema": "hoh-feedback-scratch-campaign/1"}, owner_root=hoh),
                {"mode": "CHECKOUT_WORKER", "worker_sha256": worker_sha})
            with self.assertRaisesRegex(ValueError, "Legacy scratch profile worker pin"):
                evidence.scratch_timing_worker_binding(
                    {**legacy, "argv": ["adapter", "run-live", "--worker-sha256", "0" * 64]},
                    {"schema": "hoh-feedback-scratch-campaign/1"}, owner_root=hoh)

    def test_owner_tmpfs_profile_requires_the_separate_issued_budget_and_different_execution_binding(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary).resolve()
            hoh = directory / "HOH"; scripts = hoh / "scripts"; scripts.mkdir(parents=True)
            worker = scripts / "feedback-cluster-worker.py"; worker.write_bytes(b"tmpfs worker\n")
            for argv in (("git", "init", str(hoh)), ("git", "-C", str(hoh), "config", "user.email", "fixture@example.test"),
                         ("git", "-C", str(hoh), "config", "user.name", "fixture"),
                         ("git", "-C", str(hoh), "add", "scripts/feedback-cluster-worker.py"),
                         ("git", "-C", str(hoh), "commit", "-m", "tmpfs worker")):
                subprocess.run(argv, check=True, capture_output=True)
            revision = subprocess.check_output(["git", "-C", str(hoh), "rev-parse", "HEAD"], text=True).strip()
            worker_sha = hashlib.sha256(worker.read_bytes()).hexdigest()
            archive = "a" * 64; old_ids = ["old-one", "old-two"]; deadline_ids = ["deadline-one", "deadline-two"]
            tmpfs_ids = ["tmpfs-one", "tmpfs-two"]
            def rule(file, ids):
                return {"file": file, "attempts": 2, "seconds": 2400, "perNode": 2, "archive": archive,
                        "node": "dev-01", "runIds": ids, "memoryBytes": 3 * 1024**3,
                        "workerRevision": revision, "workerSha256": worker_sha}
            registry = {"d01-scratch-memory-20261126": rule("old.json", old_ids),
                        evidence.DEADLINE_SCRATCH_BUDGET: rule("deadline.json", deadline_ids),
                        evidence.OWNER_TMPFS_SCRATCH_BUDGET: rule("tmpfs.json", tmpfs_ids)}
            area = directory / "area"; (area / "remote").mkdir(parents=True)
            controller = scripts / "feedback-cluster.py"; controller.write_text("AREA = " + repr(str(area)) + "\nBUDGETS = " + repr(registry) + "\n")
            ledger = {"schema": "hoh-feedback-execution/1", "parent": "hoh-feedback-mobility-" + evidence.OWNER_TMPFS_SCRATCH_BUDGET,
                      "maxVerifyAttempts": 2, "maxVerifySeconds": 2400, "maxAttemptsPerNode": 2,
                      "archiveSha256": archive, "fixedNode": "dev-01", "fixedRunIds": tmpfs_ids,
                      "fixedMemoryBytes": 3 * 1024**3, "fixedWorkerRevision": revision, "fixedWorkerSha256": worker_sha,
                      "verifyAttempts": [{"runId": run_id, "archiveSha256": archive, "node": "dev-01", "timeoutSeconds": 1200}
                                         for run_id in tmpfs_ids]}
            (area / "remote" / "tmpfs.json").write_text(json.dumps(ledger))
            adapter = directory / "adapter.py"; adapter.write_text(
                f"DEV01_OFFLINE_DEADLINE_WORKER_REVISION = {revision!r}\nDEV01_OFFLINE_DEADLINE_WORKER_SHA256 = {worker_sha!r}\n")
            profile = {"argv": [str(adapter), "run-live-dev01-offline-deadline", "--id-from-input", "--owner-tmpfs"],
                       "executable_sha256": hashlib.sha256(adapter.read_bytes()).hexdigest(),
                       "scratch_tmpfs_bytes": evidence.OWNER_TMPFS_BYTES}
            campaign = {"schema": "hoh-feedback-scratch-campaign/1", "budget": evidence.OWNER_TMPFS_SCRATCH_BUDGET,
                        "run_id": tmpfs_ids[1], "archive_sha256": archive, "node": "host:dev-01",
                        "memory_bytes": 3 * 1024**3, "timeout_seconds": 1200}
            with patch.object(scratch, "DEFAULT_HOH_ROOT", hoh):
                binding = evidence.scratch_timing_worker_binding(profile, campaign, owner_root=hoh)
            self.assertEqual(binding["mode"], "DEADLINE_OWNER_TMPFS_GIT_OBJECT")
            self.assertEqual(binding["owner_tmpfs_bytes"], 64 * 1024**2)
            self.assertEqual(binding["campaign_issued_run_ids"], tmpfs_ids)
            bulk = {"argv": [str(adapter), "run-live-dev01-offline-deadline", "--id-from-input", "--owner-bulk-control"],
                    "executable_sha256": profile["executable_sha256"]}
            with patch.object(scratch, "DEFAULT_HOH_ROOT", hoh):
                bulk_binding = evidence.scratch_timing_worker_binding(
                    bulk, {**campaign, "run_id": tmpfs_ids[0]}, owner_root=hoh)
            self.assertEqual(bulk_binding["mode"], "DEADLINE_OWNER_BULK_CONTROL_GIT_OBJECT")
            self.assertTrue(bulk_binding["owner_bulk_control"])
            self.assertNotIn("owner_tmpfs_bytes", bulk_binding)
            with patch.object(scratch, "DEFAULT_HOH_ROOT", hoh):
                with self.assertRaisesRegex(ValueError, "placement mode"):
                    evidence.scratch_timing_worker_binding(profile, {**campaign, "run_id": tmpfs_ids[0]}, owner_root=hoh)
                with self.assertRaisesRegex(ValueError, "fixed 64MiB"):
                    evidence.scratch_timing_worker_binding({**profile, "scratch_tmpfs_bytes": 1}, campaign, owner_root=hoh)
                with self.assertRaisesRegex(ValueError, "placement mode"):
                    evidence.scratch_timing_worker_binding(bulk, campaign, owner_root=hoh)

    def test_release_pinned_owner_profile_reads_only_the_canonical_issued_ledger(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary).resolve()
            canonical = directory / "HOH"; scripts = canonical / "scripts"; scripts.mkdir(parents=True)
            worker = scripts / "feedback-cluster-worker.py"; worker.write_bytes(b"candidate worker\n")
            for command in (("git", "init", "-q", "-b", "main", str(canonical)),
                            ("git", "-C", str(canonical), "config", "user.email", "fixture@example.test"),
                            ("git", "-C", str(canonical), "config", "user.name", "fixture"),
                            ("git", "-C", str(canonical), "remote", "add", "origin", evidence.HOH_ORIGIN),
                            ("git", "-C", str(canonical), "add", "scripts/feedback-cluster-worker.py"),
                            ("git", "-C", str(canonical), "commit", "-qm", "candidate")):
                subprocess.run(command, check=True)
            candidate_revision = subprocess.check_output(
                ["git", "-C", str(canonical), "rev-parse", "HEAD"], text=True).strip()
            worker_sha = hashlib.sha256(worker.read_bytes()).hexdigest()
            release = directory / "release"
            subprocess.run(["git", "-C", str(canonical), "worktree", "add", "-q", "-b", "release", str(release)], check=True)
            ids = ["release-bulk", "release-tmpfs"]
            archive = "a" * 64
            rule = {"file": "placement.json", "attempts": 2, "seconds": 2400, "perNode": 2,
                    "archive": archive, "node": "dev-01", "runIds": ids, "memoryBytes": 3 * 1024**3,
                    "workerRevision": candidate_revision, "workerSha256": worker_sha}
            old = {"file": "old.json", "archive": archive, "runIds": ["old-one", "old-two"]}
            deadline = {"file": "deadline.json", "archive": archive, "runIds": ["deadline-one", "deadline-two"]}
            controller = release / "scripts/feedback-cluster.py"
            controller.write_text("OWNER_ROOT = None\nAREA = OWNER_ROOT / \".usl/local/feedback-20261110\"\n"
                                  "BUDGETS = " + repr({"d01-scratch-memory-20261126": old,
                                                      evidence.DEADLINE_SCRATCH_BUDGET: deadline,
                                                      evidence.OWNER_TMPFS_SCRATCH_BUDGET: rule}) + "\n")
            subprocess.run(["git", "-C", str(release), "add", "scripts/feedback-cluster.py"], check=True)
            subprocess.run(["git", "-C", str(release), "commit", "-qm", "release"], check=True)
            release_revision = subprocess.check_output(
                ["git", "-C", str(release), "rev-parse", "HEAD"], text=True).strip()
            controller_sha = hashlib.sha256(controller.read_bytes()).hexdigest()
            area = canonical / ".usl/local/feedback-20261110/remote"; area.mkdir(parents=True)
            ledger = {"schema": "hoh-feedback-execution/1",
                      "parent": "hoh-feedback-mobility-" + evidence.OWNER_TMPFS_SCRATCH_BUDGET,
                      "maxVerifyAttempts": 2, "maxVerifySeconds": 2400, "maxAttemptsPerNode": 2,
                      "archiveSha256": archive, "fixedNode": "dev-01", "fixedRunIds": ids,
                      "fixedMemoryBytes": 3 * 1024**3, "fixedWorkerRevision": candidate_revision,
                      "fixedWorkerSha256": worker_sha,
                      "verifyAttempts": [{"runId": ids[0], "archiveSha256": archive,
                                          "node": "dev-01", "timeoutSeconds": 1200}]}
            (area / rule["file"]).write_text(json.dumps(ledger))
            adapter = directory / "adapter.py"
            adapter.write_text(f"DEV01_OFFLINE_DEADLINE_WORKER_REVISION = {candidate_revision!r}\n"
                               f"DEV01_OFFLINE_DEADLINE_WORKER_SHA256 = {worker_sha!r}\n")
            profile = {"argv": [str(adapter), "run-live-dev01-offline-deadline", "--id-from-input",
                                 "--owner-bulk-control", "--owner-controller-root", str(release),
                                 "--owner-controller-revision", release_revision,
                                 "--owner-controller-sha256", controller_sha],
                       "executable_sha256": hashlib.sha256(adapter.read_bytes()).hexdigest()}
            campaign = {"schema": "hoh-feedback-scratch-campaign/1",
                        "budget": evidence.OWNER_TMPFS_SCRATCH_BUDGET, "run_id": ids[0],
                        "archive_sha256": archive, "node": "host:dev-01",
                        "memory_bytes": 3 * 1024**3, "timeout_seconds": 1200}
            with patch.object(evidence, "HOH_OWNER_ROOT", canonical):
                binding = evidence.scratch_timing_worker_binding(profile, campaign)
            self.assertEqual(binding["mode"], "DEADLINE_OWNER_BULK_CONTROL_GIT_OBJECT")
            self.assertEqual(binding["owner_release_revision"], release_revision)
            self.assertEqual(binding["owner_release_controller_sha256"], controller_sha)
            self.assertEqual(binding["campaign_issued_run_ids"], [ids[0]])
            with patch.object(evidence, "HOH_OWNER_ROOT", canonical):
                with self.assertRaisesRegex(ValueError, "argument order differs"):
                    evidence.scratch_timing_worker_binding(
                        {**profile, "argv": profile["argv"][:-1]}, campaign)
                source = release / "scripts" / "feedback-cluster.py"
                source.write_bytes(source.read_bytes() + b"\n# uncommitted change\n")
                altered = {**profile, "argv": [*profile["argv"][:-1], hashlib.sha256(source.read_bytes()).hexdigest()]}
                with self.assertRaisesRegex(ValueError, "differs from Git revision"):
                    evidence.scratch_timing_worker_binding(altered, campaign)

    def test_deadline_profile_holds_plan_when_owner_rule_is_not_registered(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary).resolve()
            catalog = {
                "authority": "OWNER_LOCAL_CONFIGURATION",
                "nodes": {"dev-01": {"uid": "host:dev-01", "adapter": "scratch",
                                     "authority": "Dimension Walker", "max_job_bytes": 4 * 1024**3}},
                "programs": {"feedback-browser": {
                    "kind": "batch", "stdin": "workload-data", "memory_bytes": 3 * 1024**3,
                    "timeout_seconds": 1200, "max_output_bytes": 1024**2, "max_disk_bytes": 2 * 1024**3,
                    "profiles": {"dev-01": {"argv": ["adapter", "run-live-dev01-offline-deadline", "--id-from-input"],
                                              "cwd": str(directory), "executable_sha256": "a" * 64}},
                }},
            }
            hoh = directory / "HOH"; scripts = hoh / "scripts"; scripts.mkdir(parents=True)
            (scripts / "feedback-cluster.py").write_text("BUDGETS = {}\n")
            target = directory / "deadline-input.json"
            target.write_text(json.dumps({
                "schema": "omc-feedback-scratch-input/1", "run_id": "deadline-target",
                "campaign": {"schema": "hoh-feedback-scratch-campaign/1",
                             "budget": evidence.DEADLINE_SCRATCH_BUDGET, "run_id": "deadline-target",
                             "archive_sha256": "a" * 64, "node": "host:dev-01",
                             "memory_bytes": 3 * 1024**3, "timeout_seconds": 1200},
            }))
            def fresh_decision(*_args, **_kwargs):
                return {"schema": "omc-program-plan/1", "program": "feedback-browser",
                        "memory_bytes": 3 * 1024**3, "status": "READY", "selected": "dev-01",
                        "candidates": [], "reservation_created": False}
            with patch.object(scratch, "DEFAULT_HOH_ROOT", hoh), patch.object(evidence, "HOH_OWNER_ROOT", hoh), \
                    patch.object(evidence.launch, "plan", side_effect=fresh_decision):
                value = evidence.launch.plan_with_timing(
                    catalog, "feedback-browser", directory / "runs", (), target, on="dev-01",
                    scratch_timing_runs=("old-a", "old-b"))
            self.assertEqual(value["status"], "READY")
            self.assertEqual(value["scratch_timing"]["status"], "HOLD_WORKER_PIN_UNAVAILABLE")
            self.assertIn("unavailable", value["scratch_timing"]["reason"])
            self.assertNotIn("estimated_external_phase_seconds", value)

    def test_owner_tmpfs_profile_holds_when_the_separate_owner_budget_is_not_registered(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary).resolve()
            catalog = {"authority": "OWNER_LOCAL_CONFIGURATION",
                       "nodes": {"dev-01": {"uid": "host:dev-01", "adapter": "scratch",
                                            "authority": "Dimension Walker", "max_job_bytes": 4 * 1024**3}},
                       "programs": {"feedback-browser": {"kind": "batch", "stdin": "workload-data",
                           "memory_bytes": 3 * 1024**3, "timeout_seconds": 1200, "max_output_bytes": 1024**2,
                           "max_disk_bytes": 2 * 1024**3, "profiles": {"dev-01": {
                               "argv": ["adapter", "run-live-dev01-offline-deadline", "--id-from-input", "--owner-tmpfs"],
                               "cwd": str(directory), "executable_sha256": "a" * 64,
                               "scratch_tmpfs_bytes": evidence.OWNER_TMPFS_BYTES}}}}}
            hoh = directory / "HOH"; scripts = hoh / "scripts"; scripts.mkdir(parents=True)
            (scripts / "feedback-cluster.py").write_text("BUDGETS = {}\n")
            target = directory / "tmpfs-input.json"
            target.write_text(json.dumps({"schema": "omc-feedback-scratch-input/1", "run_id": "tmpfs-target",
                "campaign": {"schema": "hoh-feedback-scratch-campaign/1", "budget": evidence.OWNER_TMPFS_SCRATCH_BUDGET,
                             "run_id": "tmpfs-target", "archive_sha256": "a" * 64, "node": "host:dev-01",
                             "memory_bytes": 3 * 1024**3, "timeout_seconds": 1200}}))
            ready = lambda *_args, **_kwargs: {"schema": "omc-program-plan/1", "program": "feedback-browser",
                                                "memory_bytes": 3 * 1024**3, "status": "READY", "selected": "dev-01",
                                                "candidates": [], "reservation_created": False}
            with patch.object(scratch, "DEFAULT_HOH_ROOT", hoh), patch.object(evidence, "HOH_OWNER_ROOT", hoh), \
                    patch.object(evidence.launch, "plan", side_effect=ready):
                value = evidence.launch.plan_with_timing(catalog, "feedback-browser", directory / "runs", (), target,
                                                         on="dev-01", scratch_timing_runs=("old-a", "old-b"))
            self.assertEqual(value["scratch_timing"]["status"], "HOLD_WORKER_PIN_UNAVAILABLE")
            self.assertIn("Owner tmpfs campaign rule is unavailable", value["scratch_timing"]["reason"])
            self.assertNotIn("estimated_external_phase_seconds", value)

    def test_native_timing_cli_reports_empty_cohort_without_dispatch(self):
        command = [
            sys.executable, "-B", "cli.py", "async-evidence", "next-native-scratch-timing",
            "--archive-sha256", "a" * 64, "--worker-sha256", "b" * 64,
            "--host-uid", "host:dev-01", "--now", str(time.time()),
        ]
        result = subprocess.run(command, cwd=Path(__file__).parents[1], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        value = json.loads(result.stdout)
        self.assertEqual(value["status"], "INSUFFICIENT_SAMPLES")
        self.assertEqual(value["eligible_samples"], [])
        self.assertEqual(value["automatic_route_selection"], "NOT_PERFORMED")

    def test_native_scratch_receipt_rejects_foreign_result_and_mismatched_host_or_input(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            sample = self.native_sample(directory, run_id="scratch-one")
            with patch.object(evidence, "SCRATCH_RECEIPTS_ROOT", sample["receipts"]), \
                    patch.object(evidence.launch, "DEFAULT", sample["launch_default"]):
                with self.assertRaisesRegex(ValueError, "native scratch execution"):
                    evidence.native_scratch_timing_sample(
                        sample["run_record"], archive_sha256=sample["archive_sha256"],
                        worker_sha256=sample["worker_sha256"], host_uid="host:other", now=sample["now"])
                record = json.loads(sample["run_record"].read_text())
                record["request"]["input_sha256"] = "f" * 64
                sample["run_record"].write_text(json.dumps(record))
                with self.assertRaisesRegex(ValueError, "input digest"):
                    evidence.native_scratch_timing_sample(
                        sample["run_record"], archive_sha256=sample["archive_sha256"],
                        worker_sha256=sample["worker_sha256"], host_uid=sample["host_uid"], now=sample["now"])
                record["request"]["input_sha256"] = hashlib.sha256(
                    (sample["run_record"].parent / "input").read_bytes()).hexdigest()
                sample["run_record"].write_text(json.dumps(record))
                stage = Path(json.loads((sample["run_record"].parent / "stderr").read_text())["work_dir"]) / "artifacts" / "feedback-scratch" / "scratch-one" / "stage.json"
                value = json.loads(stage.read_text())
                value["worker_sha256"] = "f" * 64
                stage.write_text(json.dumps(value))
                with self.assertRaisesRegex(ValueError, "does not bind"):
                    evidence.native_scratch_timing_sample(
                        sample["run_record"], archive_sha256=sample["archive_sha256"],
                        worker_sha256=sample["worker_sha256"], host_uid=sample["host_uid"], now=sample["now"])
