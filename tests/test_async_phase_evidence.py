import copy
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from scripts import async_phase_evidence as evidence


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
