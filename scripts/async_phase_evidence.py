"""Produce and audit local evidence for external asynchronous phases.

These commands only maintain a local phase-evidence file.  They neither submit
work nor contact the archive, verifier, or collector named by the evidence.
"""
from __future__ import annotations

import argparse
import json
import math
from pathlib import Path

from . import program_launch as launch


SET_SCHEMA = "omc-async-phase-evidence-set/1"
AUDIT_SCHEMA = "omc-async-phase-audit/1"
ATTEMPT_SCHEMA = "omc-async-phase-evidence/1"
PHASES = ("archive_stage", "verifier", "collector")
TERMINAL = {"SUCCEEDED", "FAILED", "UNKNOWN"}


def _digest(value, label):
    launch.require(isinstance(value, str) and launch.SHA.fullmatch(value), label + " must be SHA-256")


def _name(value, label):
    launch.require(isinstance(value, str) and launch.NAME.fullmatch(value), label + " is invalid")


def _time(value, label):
    launch.require(type(value) in (int, float) and math.isfinite(value) and value >= 0, label + " is invalid")


def _artifact(value, label, *, allow_none=False):
    if value is None and allow_none:
        return
    launch.require(isinstance(value, dict) and set(value) == {"name", "sha256", "bytes"}, label + " shape")
    launch.require(isinstance(value["name"], str) and value["name"], label + " name")
    _digest(value["sha256"], label + " digest")
    launch.require(type(value["bytes"]) is int and value["bytes"] >= 0, label + " size")


def _same_artifact(left, right):
    return left["sha256"] == right["sha256"] and left["bytes"] == right["bytes"]


def _phase(value, name, *, run_id, attempt_id, input_sha256, predecessor):
    required = {"name", "status", "run_id", "attempt_id", "started_at_epoch", "finished_at_epoch",
                "input_artifact", "output_artifact"}
    launch.require(isinstance(value, dict) and set(value) == required, name + " phase fields")
    launch.require(value["name"] == name, "Unexpected phase")
    launch.require(value["status"] in TERMINAL, name + " status")
    launch.require(value["run_id"] == run_id and value["attempt_id"] == attempt_id,
                   name + " binds a different run or attempt")
    _time(value["started_at_epoch"], name + " start")
    _time(value["finished_at_epoch"], name + " finish")
    launch.require(value["finished_at_epoch"] >= value["started_at_epoch"], name + " clock reverses")
    _artifact(value["input_artifact"], name + " input")
    _artifact(value["output_artifact"], name + " output", allow_none=True)
    if value["status"] == "SUCCEEDED":
        _artifact(value["output_artifact"], name + " successful output")
    else:
        launch.require(value["output_artifact"] is None, name + " unsuccessful output must be unknown")
    if name == "archive_stage":
        launch.require(value["input_artifact"]["sha256"] == input_sha256,
                       "Archive input differs from request input")
    elif predecessor is not None:
        launch.require(predecessor["output_artifact"] is not None, name + " predecessor has no output")
        launch.require(_same_artifact(value["input_artifact"], predecessor["output_artifact"]),
                       name + " input artifact differs from its bound predecessor")


def audit_attempt(value):
    required = {"schema", "run_id", "attempt_id", "program_sha256", "input_sha256", "clock", "phases"}
    launch.require(isinstance(value, dict) and set(value) == required, "Async attempt fields")
    launch.require(value["schema"] == ATTEMPT_SCHEMA, "Async attempt schema")
    _name(value["run_id"], "Run ID")
    _name(value["attempt_id"], "Attempt ID")
    _digest(value["program_sha256"], "Program digest")
    _digest(value["input_sha256"], "Input digest")
    launch.require(value["clock"] == "COORDINATOR_EPOCH_SECONDS", "Coordinator clock is required")
    phases = value["phases"]
    launch.require(isinstance(phases, list) and len(phases) <= len(PHASES), "Async phase count")
    names = [row.get("name") if isinstance(row, dict) else None for row in phases]
    launch.require(names == list(PHASES[:len(phases)]), "Async phase order")
    predecessor = None
    for name, phase in zip(PHASES, phases):
        _phase(phase, name, run_id=value["run_id"], attempt_id=value["attempt_id"],
               input_sha256=value["input_sha256"], predecessor=predecessor)
        predecessor = phase
    reasons = []
    for before, after in zip(phases, phases[1:]):
        if after["started_at_epoch"] < before["finished_at_epoch"]:
            reasons.append("OVERLAPPING_COORDINATOR_PHASES")
            break
    for phase in phases:
        if phase["status"] != "SUCCEEDED":
            reasons.append("PHASE_" + phase["name"].upper() + "_" + phase["status"])
    for name in PHASES[len(phases):]:
        reasons.append("MISSING_PHASE_" + name.upper())
    result = {"run_id": value["run_id"], "attempt_id": value["attempt_id"],
            "program_sha256": value["program_sha256"], "input_sha256": value["input_sha256"],
            "artifact_sha256": (phases[-1]["output_artifact"]["sha256"]
                                  if phases and phases[-1]["output_artifact"] is not None else None),
            "eligible_for_next_selection": not reasons,
            "eligibility_scope": "STRUCTURAL_COORDINATOR_EVIDENCE_ONLY",
            "hold_reasons": reasons}
    if not reasons:
        result["phase_seconds"] = {phase["name"]: round(phase["finished_at_epoch"] - phase["started_at_epoch"], 6)
                                   for phase in phases}
        result["coordinator_elapsed_seconds"] = round(
            phases[-1]["finished_at_epoch"] - phases[0]["started_at_epoch"], 6)
    return result


def audit_set(value):
    launch.require(isinstance(value, dict) and set(value) == {"schema", "attempts"}, "Async evidence set fields")
    launch.require(value["schema"] == SET_SCHEMA, "Async evidence set schema")
    launch.require(isinstance(value["attempts"], list) and 0 < len(value["attempts"]) <= 64,
                   "Async evidence set size")
    attempts = [audit_attempt(row) for row in value["attempts"]]
    identities = [(row["run_id"], row["attempt_id"]) for row in attempts]
    launch.require(len(set(identities)) == len(identities), "Duplicate asynchronous attempt")
    return {"schema": AUDIT_SCHEMA, "read_only": True,
            "automatic_route_selection": "NOT_PERFORMED",
            "eligible_attempts": [row for row in attempts if row["eligible_for_next_selection"]],
            "held_attempts": [row for row in attempts if not row["eligible_for_next_selection"]]}


def _load(path, *, allow_native_result=False):
    if not path.exists():
        launch.require(not allow_native_result, "Async evidence file does not exist")
        return {"schema": SET_SCHEMA, "attempts": []}
    launch.require(path.is_file() and not path.is_symlink() and path.stat().st_size <= 1024 * 1024,
                   "Async evidence input must be a bounded regular non-symlink file")
    value = launch.load(path)
    if isinstance(value, dict) and "async_phase_evidence" in value:
        launch.require(allow_native_result and value.get("schema") == "omc-feedback-scratch-result/1",
                       "Native result may only be read by async evidence audit")
        evidence = value.get("async_phase_evidence")
        launch.require(isinstance(evidence, dict) and evidence.get("run_id") == value.get("run_id"),
                       "Native result and async evidence run IDs differ")
        return {"schema": SET_SCHEMA, "attempts": [evidence]}
    return value


def _save(path, value):
    launch.atomic(path, value)


def _find_or_create(value, *, run_id, attempt_id, program_sha256, input_sha256):
    launch.require(value.get("schema") == SET_SCHEMA and isinstance(value.get("attempts"), list), "Async evidence set schema")
    matches = [row for row in value["attempts"] if isinstance(row, dict) and row.get("run_id") == run_id and row.get("attempt_id") == attempt_id]
    launch.require(len(matches) <= 1, "Duplicate asynchronous attempt")
    if matches:
        row = matches[0]
        launch.require(row.get("program_sha256") == program_sha256 and row.get("input_sha256") == input_sha256,
                       "Attempt identity already binds different input or program")
        return row
    launch.require(len(value["attempts"]) < 64, "Async evidence set size")
    row = {"schema": ATTEMPT_SCHEMA, "run_id": run_id, "attempt_id": attempt_id,
           "program_sha256": program_sha256, "input_sha256": input_sha256,
           "clock": "COORDINATOR_EPOCH_SECONDS", "phases": []}
    value["attempts"].append(row)
    return row


def _artifact_file(path, label):
    path = Path(path)
    launch.require(path.is_file() and not path.is_symlink(), label + " must be a regular file")
    before = path.stat()
    launch.require(before.st_size <= 64 * 1024 * 1024, label + " exceeds 64 MiB")
    raw = path.read_bytes()
    after = path.stat()
    launch.require((before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns) ==
                   (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns), label + " changed while read")
    return {"name": path.name, "sha256": launch.sha(raw), "bytes": len(raw)}


def _record_phase_unlocked(path, *, run_id, attempt_id, program_sha256, input_sha256, phase_name, status,
                           input_artifact, output_artifact, started_at, finished_at):
    _name(run_id, "Run ID"); _name(attempt_id, "Attempt ID")
    _digest(program_sha256, "Program digest"); _digest(input_sha256, "Input digest")
    launch.require(phase_name in PHASES and status in TERMINAL, "Phase or status")
    _artifact(input_artifact, "Input artifact"); _artifact(output_artifact, "Output artifact", allow_none=True)
    _time(started_at, "Phase start"); _time(finished_at, "Phase finish")
    launch.require(finished_at >= started_at, "Phase clock reverses")
    value = _load(path)
    row = _find_or_create(value, run_id=run_id, attempt_id=attempt_id,
                          program_sha256=program_sha256, input_sha256=input_sha256)
    index = PHASES.index(phase_name)
    event = {"name": phase_name, "status": status, "run_id": run_id, "attempt_id": attempt_id,
             "started_at_epoch": started_at, "finished_at_epoch": finished_at,
             "input_artifact": input_artifact, "output_artifact": output_artifact}
    if len(row["phases"]) > index:
        launch.require(row["phases"][index] == event, "Recorded phase differs from retry")
        return value
    launch.require(len(row["phases"]) == index, "Phase predecessor is missing")
    if index:
        previous = row["phases"][-1]
        launch.require(started_at >= previous["finished_at_epoch"], "Phase overlaps predecessor")
        previous_artifact = previous["output_artifact"]
        launch.require(previous_artifact is not None, "Cannot follow a phase without an output artifact")
        launch.require(_same_artifact(input_artifact, previous_artifact),
                       "External phase input differs from predecessor output")
    else:
        launch.require(input_artifact["sha256"] == input_sha256, "Archive input differs from request input")
    if status != "SUCCEEDED":
        launch.require(output_artifact is None, "Unsuccessful phase output must be unknown")
    else:
        _artifact(output_artifact, "Successful output")
    row["phases"].append(event)
    _save(path, value)
    return value


def record_phase(path, **kwargs):
    """Append one phase while rejecting a concurrent writer for the same evidence file."""
    path = Path(path)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    launch.require(not path.parent.is_symlink() and not path.is_symlink(), "Async evidence path cannot be a symlink")
    lock = path.with_name("." + path.name + ".lock")
    with launch.run_lock(lock):
        return _record_phase_unlocked(path, **kwargs)


def main(argv=None):
    parser = argparse.ArgumentParser(description="Record or audit external async phase evidence without running work.")
    sub = parser.add_subparsers(dest="command", required=True)
    audit = sub.add_parser("audit", help="Read and audit an evidence file")
    audit.add_argument("--evidence", required=True, type=Path)
    audit.add_argument("--require-complete", action="store_true")
    record = sub.add_parser("record-phase", help="Append one completed external phase from its observed timestamps")
    record.add_argument("--evidence", required=True, type=Path)
    record.add_argument("--run-id", required=True); record.add_argument("--attempt-id", required=True)
    record.add_argument("--program-sha256", required=True); record.add_argument("--input-sha256", required=True)
    record.add_argument("--phase", required=True, choices=PHASES); record.add_argument("--status", required=True, choices=sorted(TERMINAL))
    record.add_argument("--input-name"); record.add_argument("--input-artifact-sha256"); record.add_argument("--input-bytes", type=int)
    record.add_argument("--input-file", type=Path)
    record.add_argument("--output-name"); record.add_argument("--output-artifact-sha256"); record.add_argument("--output-bytes", type=int)
    record.add_argument("--output-file", type=Path)
    record.add_argument("--started-at", required=True, type=float); record.add_argument("--finished-at", required=True, type=float)
    args = parser.parse_args(argv)
    if args.command == "audit":
        result = audit_set(_load(args.evidence, allow_native_result=True)); print(json.dumps(result, ensure_ascii=False, sort_keys=True))
        return 1 if args.require_complete and result["held_attempts"] else 0
    manual_input = (args.input_name, args.input_artifact_sha256, args.input_bytes)
    manual_output = (args.output_name, args.output_artifact_sha256, args.output_bytes)
    launch.require(bool(args.input_file) != any(value is not None for value in manual_input), "Provide one input artifact source")
    if args.status == "SUCCEEDED":
        launch.require(bool(args.output_file) != any(value is not None for value in manual_output), "Provide one output artifact source")
    else:
        launch.require(args.output_file is None and not any(value is not None for value in manual_output),
                       "Unsuccessful phase has no output artifact")
    input_artifact = _artifact_file(args.input_file, "Input artifact") if args.input_file else {
        "name": args.input_name, "sha256": args.input_artifact_sha256, "bytes": args.input_bytes}
    output_artifact = _artifact_file(args.output_file, "Output artifact") if args.output_file else (
        None if args.status != "SUCCEEDED" else {"name": args.output_name, "sha256": args.output_artifact_sha256, "bytes": args.output_bytes})
    result = record_phase(args.evidence, run_id=args.run_id, attempt_id=args.attempt_id,
                          program_sha256=args.program_sha256, input_sha256=args.input_sha256,
                          phase_name=args.phase, status=args.status,
                          input_artifact=input_artifact, output_artifact=output_artifact,
                          started_at=args.started_at, finished_at=args.finished_at)
    print(json.dumps({"schema": SET_SCHEMA, "attempt_count": len(result["attempts"]), "read_only_execution": True}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, ValueError, TypeError, json.JSONDecodeError) as error:
        print(json.dumps({"schema": AUDIT_SCHEMA, "status": "REJECTED", "reason": str(error)[:200]}, ensure_ascii=False))
        raise SystemExit(2)
