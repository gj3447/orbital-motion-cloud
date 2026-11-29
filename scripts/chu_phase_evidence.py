"""CHU producer phase evidence and its read-only consumer boundary."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re

from . import async_phase_evidence as phase
from . import chu_ci_worker
from . import owner_receipt
from . import program_launch as launch


SCHEMA = "omc-chu-phase-evidence/1"
SAMPLE_SCHEMA = "omc-chu-async-timing-sample/1"
EVIDENCE_FILE = "async-phases.json"
METADATA_FILE = "async-phase-metadata.json"
STAGE_FILE = "stage-archive.tar"
VALIDATOR_FILE = "validator-receipt.json"
COLLECTOR_FILE = "collected-artifacts.json"
MAX_STAGE_BYTES = 256 * 1024**2
MAX_RECORD_BYTES = 1024 * 1024
MAX_ARTIFACT_BYTES = 8 * 1024**2
CHU_MEMORY_BYTES = 4 * 1024**3
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}\Z")
CHU_ARTIFACT_NAMES = tuple(target for _, target in chu_ci_worker.ARTIFACTS)
_require = launch.require
_require(len(CHU_ARTIFACT_NAMES) == 2 and len(set(CHU_ARTIFACT_NAMES)) == 2 and
         all(NAME.fullmatch(name) for name in CHU_ARTIFACT_NAMES), "CHU worker artifact contract")


def _canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def _directory(path, label):
    path = Path(path).absolute()
    _require(path.is_dir() and not path.is_symlink() and path.resolve() == path, label + " root")
    return path


def _child(root, name, label):
    _require(isinstance(name, str) and NAME.fullmatch(name), label + " name")
    path = root / name
    _require(path.parent == root and not path.is_symlink(), label + " path")
    return path


def _read(path, label, limit):
    path = Path(path)
    _require(path.is_file() and not path.is_symlink(), label + " must be a regular file")
    before = path.stat()
    _require(0 <= before.st_size <= limit, label + " size")
    raw = path.read_bytes()
    after = path.stat()
    _require((before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns) ==
             (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns) and len(raw) == before.st_size,
             label + " changed while reading")
    return raw


def _json(path, label, limit):
    raw = _read(path, label, limit)
    try:
        value = json.loads(raw)
    except json.JSONDecodeError as error:
        raise ValueError(label + " is not JSON") from error
    _require(isinstance(value, dict), label + " must be an object")
    return raw, value


def _artifact(name, raw):
    _require(NAME.fullmatch(name), "Artifact name")
    return {"name": name, "sha256": launch.sha(raw), "bytes": len(raw)}


def write_artifact(path, raw, label, *, replace=False):
    path = Path(path)
    _require(path.parent.is_dir() and not path.parent.is_symlink() and path.parent.resolve() == path.parent,
             label + " parent")
    if not replace and path.exists():
        _require(_read(path, label, MAX_STAGE_BYTES) == raw, label + " differs")
        return
    temporary = path.with_name("." + path.name + "." + os.urandom(16).hex() + ".writing")
    try:
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        if replace:
            os.replace(temporary, path)
        else:
            try:
                os.link(temporary, path)
            except FileExistsError:
                _require(_read(path, label, MAX_STAGE_BYTES) == raw, label + " differs")
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        temporary.unlink(missing_ok=True)


def _attempt_id(run_id, program_sha256, input_sha256, binding):
    _require(launch.NAME.fullmatch(run_id) and all(launch.SHA.fullmatch(value)
             for value in (program_sha256, input_sha256, binding)), "CHU attempt identity")
    return "attempt-" + launch.sha(_canonical({
        "run_id": run_id,
        "program_sha256": program_sha256,
        "input_sha256": input_sha256,
        "execution_binding_sha256": binding,
    }))[:32]


def _paths(local):
    local = _directory(local, "CHU local evidence")
    return local, {
        "evidence": _child(local, EVIDENCE_FILE, "Phase evidence"),
        "metadata": _child(local, METADATA_FILE, "Phase metadata"),
        "stage": _child(local, STAGE_FILE, "Stage archive"),
        "validator": _child(local, VALIDATOR_FILE, "Validator receipt"),
        "collector": _child(local, COLLECTOR_FILE, "Collector manifest"),
        "input": _child(local, "input.json", "Request input"),
    }


def artifact_path(local, name):
    """Return one allowlisted local artifact path without following a link."""
    local, _ = _paths(local)
    return _child(local, name, "Collected artifact")


def read_run_record_bytes(path):
    """Read the immutable coordinator run record referenced by phase evidence."""
    return _read(path, "Launch run record", MAX_RECORD_BYTES)


def start(local, *, run_id, program_sha256, request_body, stage_bytes, stage_result,
          stage_started_at, stage_finished_at):
    """Record stage only after the actual request body and owner stage digest exist."""
    local, paths = _paths(local)
    _require(isinstance(request_body, bytes) and request_body, "Actual request body")
    _require(isinstance(stage_bytes, bytes) and 0 < len(stage_bytes) <= MAX_STAGE_BYTES,
             "Stage bytes")
    _require(isinstance(stage_result, dict) and stage_result.get("sha256") == launch.sha(stage_bytes) and
             stage_result.get("bytes") == len(stage_bytes) and type(stage_result.get("reused")) is bool,
             "Stage receipt differs from bytes")
    write_artifact(paths["input"], request_body, "Request input")
    write_artifact(paths["stage"], stage_bytes, "Stage archive")
    return {
        "local": local,
        "paths": paths,
        "run_id": run_id,
        "program_sha256": program_sha256,
        "input": _artifact("input.json", request_body),
        "stage": _artifact(STAGE_FILE, stage_bytes),
        "stage_reused": stage_result["reused"],
        "stage_started_at": stage_started_at,
        "stage_finished_at": stage_finished_at,
    }


def bind_launch(context, result):
    """Bind one staged payload to the request that launch actually constructed."""
    request = result.get("request") if isinstance(result, dict) else None
    _require(result.get("run_id") == context["run_id"] and isinstance(request, dict) and
             request.get("program_sha256") == context["program_sha256"] and
             request.get("input_sha256") == context["input"]["sha256"] and
             request.get("program") == "chu-ci-check" and request.get("memory") == CHU_MEMORY_BYTES and
             isinstance(request.get("execution_binding_sha256"), str) and launch.SHA.fullmatch(request["execution_binding_sha256"]),
             "Launch request differs from staged CHU input")
    context = {**context, "attempt_id": _attempt_id(
        context["run_id"], context["program_sha256"], context["input"]["sha256"],
        request["execution_binding_sha256"],
    )}
    metadata = {
        "schema": SCHEMA,
        "run_id": context["run_id"],
        "attempt_id": context["attempt_id"],
        "program_sha256": context["program_sha256"],
        "input_artifact": context["input"],
        "archive_artifact": context["stage"],
        "stage_reused": context["stage_reused"],
        "execution_binding_sha256": request["execution_binding_sha256"],
        "memory_bytes": CHU_MEMORY_BYTES,
        "validator_artifact": None,
        "collector_artifact": None,
    }
    path = context["paths"]["metadata"]
    if path.exists():
        _, prior = _json(path, "Phase metadata", MAX_RECORD_BYTES)
        _require(prior == metadata, "Phase metadata differs from replay")
    else:
        launch.atomic(path, metadata)
    phase.record_phase(
        context["paths"]["evidence"],
        run_id=context["run_id"], attempt_id=context["attempt_id"],
        program_sha256=context["program_sha256"], input_sha256=context["input"]["sha256"],
        phase_name="archive_stage", status="SUCCEEDED",
        input_artifact=context["input"], output_artifact=context["stage"],
        started_at=context["stage_started_at"], finished_at=context["stage_finished_at"],
    )
    return context


def record_verifier(context, *, status, started_at, finished_at, receipt=None):
    _require(status in phase.TERMINAL, "Verifier status")
    _, metadata = _json(context["paths"]["metadata"], "Phase metadata", MAX_RECORD_BYTES)
    output = None
    if status == "SUCCEEDED":
        _require(isinstance(receipt, dict), "Successful verifier receipt")
        raw = _canonical(receipt)
        write_artifact(context["paths"]["validator"], raw, "Validator receipt")
        output = _artifact(VALIDATOR_FILE, raw)
        metadata["validator_artifact"] = output
        launch.atomic(context["paths"]["metadata"], metadata)
    else:
        _require(receipt is None, "Failed verifier cannot have a receipt artifact")
    phase.record_phase(
        context["paths"]["evidence"],
        run_id=context["run_id"], attempt_id=context["attempt_id"],
        program_sha256=context["program_sha256"], input_sha256=context["input"]["sha256"],
        phase_name="verifier", status=status, input_artifact=context["stage"],
        output_artifact=output, started_at=started_at, finished_at=finished_at,
    )
    return output


def record_collector(context, *, status, started_at, finished_at, artifacts=None):
    _require(status in phase.TERMINAL, "Collector status")
    _, metadata = _json(context["paths"]["metadata"], "Phase metadata", MAX_RECORD_BYTES)
    validator = metadata["validator_artifact"]
    _require(isinstance(validator, dict), "Collector requires verifier output")
    output = None
    if status == "SUCCEEDED":
        _require(isinstance(artifacts, list) and len(artifacts) <= 64, "Collector artifacts")
        rows = sorted(artifacts, key=lambda row: row["name"])
        _require([row.get("name") if isinstance(row, dict) else None for row in rows] == sorted(CHU_ARTIFACT_NAMES),
                 "CHU worker artifact set")
        raw = _canonical({"artifacts": rows})
        write_artifact(context["paths"]["collector"], raw, "Collector manifest")
        output = _artifact(COLLECTOR_FILE, raw)
        metadata["collector_artifact"] = output
        launch.atomic(context["paths"]["metadata"], metadata)
    else:
        _require(artifacts is None, "Failed collector cannot have output")
    phase.record_phase(
        context["paths"]["evidence"],
        run_id=context["run_id"], attempt_id=context["attempt_id"],
        program_sha256=context["program_sha256"], input_sha256=context["input"]["sha256"],
        phase_name="collector", status=status, input_artifact=validator,
        output_artifact=output, started_at=started_at, finished_at=finished_at,
    )
    return output


def reference(context, launch_run_raw):
    metadata = _read(context["paths"]["metadata"], "Phase metadata", MAX_RECORD_BYTES)
    evidence = _read(context["paths"]["evidence"], "Phase evidence", MAX_RECORD_BYTES)
    return {
        "schema": SCHEMA,
        "attempt_id": context["attempt_id"],
        "evidence_sha256": launch.sha(evidence),
        "metadata_sha256": launch.sha(metadata),
        "launch_run_sha256": launch.sha(launch_run_raw),
    }


def _held(record, reason):
    return {
        "schema": SAMPLE_SCHEMA,
        "status": "HELD",
        "run_id": record.get("runId"),
        "attempt_id": None,
        "program_sha256": None,
        "input_sha256": None,
        "archive_sha256": None,
        "revision": None,
        "host_uid": None,
        "execution_binding_sha256": None,
        "memory_bytes": None,
        "stage_reused": None,
        "phases": [],
        "audit": None,
        "hold_reasons": [reason],
    }


def read_chu_timing_sample(record_path, *, runs_root, expected_program_sha256, expected_input_sha256, now):
    """Read a completed producer record. It never submits or replays a run."""
    _require(isinstance(now, (int, float)) and now >= 0, "Consumer clock")
    record = {}
    try:
        _, record = _json(record_path, "CHU producer record", MAX_RECORD_BYTES)
        local, paths = _paths(Path(record_path).parent)
        _require(record.get("schema") == "omc-chu-ci-run/1" and record.get("status") == "SUCCEEDED" and
                 record.get("taskState") == "success", "CHU record is not a success")
        _require(local.name == record["runId"], "CHU local evidence path differs from run")
        reference = record.get("phaseEvidence")
        _require(isinstance(reference, dict) and set(reference) == {
            "schema", "attempt_id", "evidence_sha256", "metadata_sha256", "launch_run_sha256"
        } and reference["schema"] == SCHEMA, "CHU phase evidence is unavailable")
        metadata_raw, metadata = _json(paths["metadata"], "Phase metadata", MAX_RECORD_BYTES)
        evidence_raw, evidence = _json(paths["evidence"], "Phase evidence", MAX_RECORD_BYTES)
        _require(launch.sha(metadata_raw) == reference["metadata_sha256"] and
                 launch.sha(evidence_raw) == reference["evidence_sha256"] and
                 metadata.get("schema") == SCHEMA and metadata.get("run_id") == record["runId"] and
                 metadata.get("attempt_id") == reference["attempt_id"] and
                 metadata.get("program_sha256") == expected_program_sha256 and
                 metadata.get("input_artifact", {}).get("sha256") == expected_input_sha256,
                 "CHU phase evidence changed or differs from expected input")
        runs_root = _directory(runs_root, "Launch run")
        run_dir = _directory(_child(runs_root, record["runId"], "Launch run"), "Launch run")
        run_raw, run = _json(run_dir / "run.json", "Launch run record", MAX_RECORD_BYTES)
        request, receipt = run.get("request", {}), run.get("owner_receipt", {})
        started_at, finished_at = receipt.get("started_at_epoch"), receipt.get("finished_at_epoch")
        _require(launch.sha(run_raw) == reference["launch_run_sha256"] and
                 run.get("schema") == "omc-program-run/1" and run.get("run_id") == record["runId"] and
                 run.get("status") == "SUCCEEDED" and run.get("returncode") == 0 and
                 request.get("program_sha256") == expected_program_sha256 and
                 request.get("input_sha256") == expected_input_sha256 and
                 request.get("program") == "chu-ci-check" and request.get("memory") == CHU_MEMORY_BYTES and
                 isinstance(request.get("execution_binding_sha256"), str) and
                 launch.SHA.fullmatch(request["execution_binding_sha256"]) and
                 run.get("execution_host_uid") == receipt.get("host_uid") and
                 receipt.get("key") == record["runId"] and receipt.get("status") == "SUCCEEDED" and
                 receipt.get("returncode") == 0 and receipt.get("task") == "chu-check" and
                 receipt.get("memory_bytes") == CHU_MEMORY_BYTES and
                 type(started_at) in (int, float) and type(finished_at) in (int, float) and
                 started_at <= finished_at <= now and now - finished_at <= phase.MAX_NATIVE_SAMPLE_AGE_SECONDS,
                 "Native CHU receipt does not bind this success")
        binding = owner_receipt.from_record(run, "cluster-job", run_dir)
        owner_receipt.verify(receipt, binding)
        plan = run.get("plan", {})
        candidates = [row for row in plan.get("candidates", []) if isinstance(row, dict) and row.get("node") == run.get("node")]
        _require(plan.get("status") == "READY" and plan.get("selected") == run.get("node") and len(candidates) == 1 and
                 candidates[0].get("eligible") is True and candidates[0].get("host_uid") == run["execution_host_uid"],
                 "Launch plan selected a different route")
        observation = candidates[0].get("observation", {})
        _require(type(observation.get("at")) in (int, float) and type(observation.get("ttl")) is int and
                 1 <= observation["ttl"] <= 30 and observation["at"] <= started_at <= observation["at"] + observation["ttl"],
                 "Owner observation is stale for the native CHU start")
        input_raw = _read(paths["input"], "Request input", MAX_RECORD_BYTES)
        stage_raw = _read(paths["stage"], "Stage archive", MAX_STAGE_BYTES)
        try:
            input_value = json.loads(input_raw)
        except json.JSONDecodeError as error:
            raise ValueError("CHU request input is not JSON") from error
        _require(isinstance(input_value, dict) and set(input_value) == {"archive_sha256", "revision"} and
                 input_value["archive_sha256"] == record.get("archiveSha256") and
                 input_value["revision"] == record.get("revision") and
                 launch.sha(input_raw) == expected_input_sha256 and
                 launch.sha(stage_raw) == record.get("archiveSha256") == metadata["archive_artifact"]["sha256"] and
                 len(stage_raw) == metadata["archive_artifact"]["bytes"] and
                 type(metadata.get("stage_reused")) is bool and
                 record.get("stageReused") == metadata["stage_reused"], "Stage bytes differ")
        validator_raw = _read(paths["validator"], "Validator receipt", MAX_RECORD_BYTES)
        _require(metadata.get("validator_artifact") == _artifact(VALIDATOR_FILE, validator_raw) and
                 validator_raw == _canonical(receipt), "Validator receipt differs")
        manifest_raw, manifest = _json(paths["collector"], "Collector manifest", MAX_RECORD_BYTES)
        task = receipt.get("task_result", {})
        expected_artifacts = sorted(task.get("artifacts", []), key=lambda row: row.get("name", ""))
        _require(metadata.get("collector_artifact") == _artifact(COLLECTOR_FILE, manifest_raw) and
                 manifest_raw == _canonical(manifest) and manifest.get("artifacts") == expected_artifacts and
                 [row.get("name") if isinstance(row, dict) else None for row in expected_artifacts] ==
                 sorted(CHU_ARTIFACT_NAMES) and
                 task.get("schema") == "omc-chu-check/1" and task.get("state") == "success" and
                 task.get("archiveSha256") == record["archiveSha256"] and
                 task.get("repository") == record["repository"] and task.get("revision") == record["revision"] and
                 task.get("node") == run["execution_host_uid"], "Collector manifest differs")
        for row in manifest["artifacts"]:
            _require(isinstance(row, dict) and set(row) == {"name", "sha256", "bytes"}, "Artifact fields")
            raw = _read(_child(local, row["name"], "Collected artifact"), "Collected artifact", MAX_ARTIFACT_BYTES)
            _require(_artifact(row["name"], raw) == row, "Collected artifact bytes differ")
        attempt = next((item for item in evidence["attempts"]
                        if item.get("run_id") == record["runId"] and item.get("attempt_id") == reference["attempt_id"]), None)
        _require(attempt is not None, "CHU attempt unavailable")
        evidence_audit = phase.audit_set(evidence)
        audit = next((item for item in evidence_audit["eligible_attempts"] + evidence_audit["held_attempts"]
                      if item["run_id"] == record["runId"] and item["attempt_id"] == reference["attempt_id"]), None)
        _require(audit is not None, "CHU attempt audit unavailable")
        _require(audit["eligible_for_next_selection"], "CHU phases are incomplete")
        archive_phase, verifier_phase, collector_phase = attempt["phases"]
        _require(archive_phase["input_artifact"] == metadata["input_artifact"] and
                 archive_phase["output_artifact"] == metadata["archive_artifact"] and
                 verifier_phase["input_artifact"] == metadata["archive_artifact"] and
                 verifier_phase["output_artifact"] == metadata["validator_artifact"] and
                 collector_phase["input_artifact"] == metadata["validator_artifact"] and
                 collector_phase["output_artifact"] == metadata["collector_artifact"],
                 "CHU phase artifacts differ from their persisted metadata")
        _require(archive_phase["finished_at_epoch"] <= started_at + phase.RECEIPT_CLOCK_SLOP_SECONDS and
                 verifier_phase["started_at_epoch"] - phase.RECEIPT_CLOCK_SLOP_SECONDS <= started_at and
                 finished_at <= verifier_phase["finished_at_epoch"] + phase.RECEIPT_CLOCK_SLOP_SECONDS,
                 "CHU coordinator phases do not contain native execution")
        return {
            "schema": SAMPLE_SCHEMA,
            "status": "ELIGIBLE",
            "run_id": record["runId"],
            "attempt_id": metadata["attempt_id"],
            "program_sha256": expected_program_sha256,
            "input_sha256": expected_input_sha256,
            "archive_sha256": record["archiveSha256"],
            "revision": record["revision"],
            "host_uid": run["execution_host_uid"],
            "execution_binding_sha256": request["execution_binding_sha256"],
            "memory_bytes": CHU_MEMORY_BYTES,
            "stage_reused": metadata["stage_reused"],
            "phases": attempt["phases"],
            "audit": audit,
            "hold_reasons": [],
        }
    except (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError) as error:
        return _held(record, str(error)[:240])
