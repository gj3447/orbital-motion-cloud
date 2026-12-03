"""Produce and audit local evidence for external asynchronous phases.

These commands only maintain a local phase-evidence file.  They neither submit
work nor contact the archive, verifier, or collector named by the evidence.
"""
from __future__ import annotations

import argparse
import ast
import re
from datetime import datetime, timezone
import hashlib
import json
import math
from pathlib import Path
import statistics
import subprocess
import time

from . import program_launch as launch


ROOT = Path(__file__).resolve().parents[1]
SET_SCHEMA = "omc-async-phase-evidence-set/1"
AUDIT_SCHEMA = "omc-async-phase-audit/1"
ATTEMPT_SCHEMA = "omc-async-phase-evidence/1"
NATIVE_SCRATCH_SAMPLE_SCHEMA = "omc-async-native-scratch-timing-sample/1"
NATIVE_SCRATCH_NEXT_PLAN_SCHEMA = "omc-async-native-scratch-next-plan/1"
PHASES = ("archive_stage", "verifier", "collector")
TERMINAL = {"SUCCEEDED", "FAILED", "UNKNOWN"}
MAX_NATIVE_SAMPLE_AGE_SECONDS = 7 * 24 * 60 * 60
RECEIPT_CLOCK_SLOP_SECONDS = 1.0
SCRATCH_RECEIPTS_ROOT = Path.home() / ".local" / "state" / "storage-guard" / "receipts"
HOH_OWNER_ROOT = ROOT.parent / "HOH"
DEADLINE_SCRATCH_BUDGET = "d01-offline-stage-deadline-20261129"
OWNER_TMPFS_SCRATCH_BUDGET = "d01-offline-stage-owner-tmpfs-20261130"
OWNER_TMPFS_BYTES = 64 * 1024**2
HOH_ORIGIN = "https://github.com/gj3447/HOH.git"
OWNER_RELEASE_FLAGS = ("--owner-controller-root", "--owner-controller-revision", "--owner-controller-sha256")



def _digest(value, label):
    launch.require(isinstance(value, str) and launch.SHA.fullmatch(value), label + " must be SHA-256")


def _name(value, label):
    launch.require(isinstance(value, str) and launch.NAME.fullmatch(value), label + " is invalid")


def _time(value, label):
    launch.require(type(value) in (int, float) and math.isfinite(value) and value >= 0, label + " is invalid")


def _timestamp(value, label):
    launch.require(isinstance(value, str) and value, label + " is missing")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as error:
        raise ValueError(label + " is invalid") from error
    launch.require(parsed.tzinfo is not None, label + " has no timezone")
    return parsed.astimezone(timezone.utc).timestamp()


def _literal_pins(path, names, *, expected_digest=None, maximum=512 * 1024):
    """Read literal worker pins from the immutable registered adapter without running it."""
    _, raw = _file_bytes(path, "Worker contract source", maximum)
    if expected_digest is not None:
        launch.require(launch.sha(raw) == expected_digest, "Registered timing adapter bytes changed")
    try:
        tree = ast.parse(raw)
    except (SyntaxError, UnicodeDecodeError) as error:
        raise ValueError("Worker contract source is unavailable") from error
    pins = {}
    for statement in tree.body:
        if isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        # Refuse ambiguous or reassigned pins in this adapter ABI.
        if isinstance(statement, ast.Assign) and len(statement.targets) == 1:
            target = statement.targets[0]
            if isinstance(target, ast.Name) and target.id in names:
                launch.require(target.id not in pins, "Ambiguous worker contract declaration")
                try:
                    pins[target.id] = ast.literal_eval(statement.value)
                except (ValueError, TypeError) as error:
                    raise ValueError("Worker contract is not a literal declaration") from error
                continue
        if any(isinstance(expr, ast.Name) and expr.id in names for expr in ast.walk(statement)):
            raise ValueError("Dynamic worker contract is unavailable to the read-only planner")
    launch.require(set(pins) == set(names), "Worker contract declaration is unavailable")
    return pins


def _source_literal(node):
    """Read only the integer expression used by the fixed 3GiB owner rule."""
    if isinstance(node, ast.Constant) and (node.value is None or type(node.value) in (str, int, bool)):
        return node.value
    if isinstance(node, ast.List):
        return [_source_literal(value) for value in node.elts]
    if isinstance(node, ast.Dict):
        return {_source_literal(key): _source_literal(value) for key, value in zip(node.keys, node.values)}
    if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Pow, ast.Mult)):
        left, right = _source_literal(node.left), _source_literal(node.right)
        if type(left) is not int or type(right) is not int:
            raise ValueError("Owner controller rule is dynamic")
        if isinstance(node.op, ast.Pow) and (left, right) == (1024, 3):
            return 1024**3
        if isinstance(node.op, ast.Mult) and {left, right} == {3, 1024**3}:
            return 3 * 1024**3
    raise ValueError("Owner controller rule is dynamic")


def _release_controller(root, revision, controller_sha256):
    """Read a release source after pinning it to the canonical private checkout."""
    _digest(controller_sha256, "Owner release controller digest")
    launch.require(isinstance(revision, str) and re.fullmatch(r"[0-9a-f]{40}", revision),
                   "Owner release revision is invalid")
    root = Path(root).absolute()
    launch.require(root.is_dir() and not root.is_symlink() and root.resolve() == root,
                   "Owner release root is invalid")
    try:
        origin = subprocess.run(["git", "--no-replace-objects", "-C", str(root), "config", "--get", "remote.origin.url"],
                                capture_output=True, timeout=10, check=False)
        head = subprocess.run(["git", "--no-replace-objects", "-C", str(root), "rev-parse", "--verify", "HEAD^{commit}"],
                              capture_output=True, timeout=10, check=False)
        common = subprocess.run(["git", "--no-replace-objects", "-C", str(root), "rev-parse",
                                 "--path-format=absolute", "--git-common-dir"],
                                capture_output=True, timeout=10, check=False)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise ValueError("Owner release Git read is unavailable") from error
    canonical = HOH_OWNER_ROOT.resolve()
    common_path = Path(common.stdout.decode().strip()) if common.returncode == 0 and common.stderr == b"" else None
    launch.require(origin.returncode == 0 and origin.stderr == b"" and origin.stdout.decode().strip() == HOH_ORIGIN and
                   head.returncode == 0 and head.stderr == b"" and head.stdout.decode().strip() == revision and
                   common_path is not None and common_path.name == ".git" and common_path.parent == canonical,
                   "Owner release identity differs")
    _, raw = _file_bytes(root / "scripts" / "feedback-cluster.py", "Owner release controller", 512 * 1024)
    launch.require(launch.sha(raw) == controller_sha256, "Owner release controller bytes differ")
    # The registered SHA-256 and Git revision must refer to the same source bytes.
    blob = hashlib.sha1(b"blob " + str(len(raw)).encode() + b"\0" + raw).hexdigest()
    try:
        tree = subprocess.run(["git", "--no-replace-objects", "-C", str(root), "ls-tree", revision,
                               "--", "scripts/feedback-cluster.py"], capture_output=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise ValueError("Owner release tree read is unavailable") from error
    expected = {f"{mode} blob {blob}\tscripts/feedback-cluster.py\n".encode() for mode in ("100644", "100755")}
    launch.require(tree.returncode == 0 and not tree.stderr and tree.stdout in expected,
                   "Owner release controller differs from Git revision")
    try:
        tree = ast.parse(raw)
    except (SyntaxError, UnicodeDecodeError) as error:
        raise ValueError("Owner release controller is unavailable") from error
    budgets = [statement.value for statement in tree.body if isinstance(statement, ast.Assign) and
               len(statement.targets) == 1 and isinstance(statement.targets[0], ast.Name) and
               statement.targets[0].id == "BUDGETS"]
    area = [statement.value for statement in tree.body if isinstance(statement, ast.Assign) and
            len(statement.targets) == 1 and isinstance(statement.targets[0], ast.Name) and
            statement.targets[0].id == "AREA"]
    launch.require(len(budgets) == 1 and len(area) == 1, "Owner release controller contract differs")
    try:
        registry = _source_literal(budgets[0])
    except ValueError as error:
        raise ValueError("Owner release controller rule is unavailable") from error
    expected_area = canonical / ".usl/local/feedback-20261110"
    expected_area_expr = area[0]
    launch.require(isinstance(registry, dict) and isinstance(expected_area_expr, ast.BinOp) and
                   isinstance(expected_area_expr.op, ast.Div) and isinstance(expected_area_expr.left, ast.Name) and
                   expected_area_expr.left.id == "OWNER_ROOT" and isinstance(expected_area_expr.right, ast.Constant) and
                   expected_area_expr.right.value == ".usl/local/feedback-20261110",
                   "Owner release ledger root differs")
    launch.require(expected_area.is_dir() and not expected_area.is_symlink() and expected_area.resolve() == expected_area and
                   (expected_area / "remote").is_dir() and not (expected_area / "remote").is_symlink(),
                   "Owner release ledger root differs")
    return root, registry, launch.sha(raw), expected_area


def _placement_release(argv):
    found = [flag in argv for flag in OWNER_RELEASE_FLAGS]
    if not any(found):
        return None
    launch.require(all(found), "Owner release profile identity is incomplete")
    index = argv.index("--owner-controller-root")
    launch.require(argv[index:index + 6:2] == list(OWNER_RELEASE_FLAGS) and len(argv) == index + 6,
                   "Owner release profile argument order differs")
    return {"root": argv[index + 1], "revision": argv[index + 3], "controller_sha256": argv[index + 5],
            "argv_index": index}


def scratch_timing_worker_binding(profile, campaign, *, owner_root=None):
    """Read the actual worker pin selected by one scratch execution profile.

    This does not issue campaign IDs or inspect their mutable ledger.  Planner
    calls need the registered owner rule and immutable Git object before they
    may reuse a successful timing cohort.
    """
    root = HOH_OWNER_ROOT if owner_root is None else owner_root
    launch.require(isinstance(profile, dict) and isinstance(profile.get("argv"), list) and
                   all(isinstance(value, str) for value in profile["argv"]) and
                   _digest_or_none(profile.get("executable_sha256")),
                   "Scratch profile is invalid")
    argv = []
    for arg in profile["argv"]:
        if arg.startswith(("--worker-sha256=", "--id=")):
            argv.extend(arg.split("=", 1))
        else:
            argv.append(arg)
    launch.require(isinstance(campaign, dict) and campaign.get("schema") == "hoh-feedback-scratch-campaign/1",
                   "Scratch timing campaign is invalid")
    deadline_mode = "run-live-dev01-offline-deadline"
    if deadline_mode not in argv:
        _, raw = _file_bytes(Path(root) / "scripts/feedback-cluster-worker.py", "HOH checkout worker", 512 * 1024)
        worker_sha = launch.sha(raw)
        if "--worker-sha256" in argv:
            index = argv.index("--worker-sha256")
            launch.require(argv.count("--worker-sha256") == 1 and index + 1 < len(argv) and argv[index + 1] == worker_sha,
                           "Legacy scratch profile worker pin differs from the owner checkout")
        return {"mode": "CHECKOUT_WORKER", "worker_sha256": worker_sha}

    owner_tmpfs = "--owner-tmpfs" in argv
    owner_bulk = "--owner-bulk-control" in argv
    launch.require(not (owner_tmpfs and owner_bulk), "Scratch profile selects both owner placement modes")
    placement_flag = "--owner-tmpfs" if owner_tmpfs else "--owner-bulk-control" if owner_bulk else None
    release = _placement_release(argv)
    release_tail = ([] if release is None else [
        "--owner-controller-root", release["root"],
        "--owner-controller-revision", release["revision"],
        "--owner-controller-sha256", release["controller_sha256"]])
    expected_argv = ([deadline_mode, "--id-from-input"] if placement_flag is None else
                     [deadline_mode, "--id-from-input", placement_flag, *release_tail])
    expected_with_id = ([deadline_mode, "--id", campaign.get("run_id")] if placement_flag is None else
                        [deadline_mode, "--id", campaign.get("run_id"), placement_flag, *release_tail])
    budget = OWNER_TMPFS_SCRATCH_BUDGET if placement_flag is not None else DEADLINE_SCRATCH_BUDGET
    launch.require(argv[1:] in (expected_argv, expected_with_id) and
                   campaign.get("budget") == budget and campaign.get("node") == "host:dev-01" and
                   campaign.get("memory_bytes") == 3 * 1024**3 and campaign.get("timeout_seconds") == 1200,
                   "Deadline scratch profile and campaign differ")
    if owner_tmpfs:
        launch.require(profile.get("scratch_tmpfs_bytes") == OWNER_TMPFS_BYTES,
                       "Owner tmpfs profile does not reserve the fixed 64MiB")
    if owner_bulk:
        launch.require("scratch_tmpfs_bytes" not in profile,
                       "Owner bulk control profile must keep the native temporary storage")
    root = Path(root).absolute()
    ledger_area = None
    if release is not None:
        launch.require(placement_flag is not None, "Owner release requires a placement profile")
        root, budgets, owner_digest, ledger_area = _release_controller(
            release["root"], release["revision"], release["controller_sha256"])
    else:
        # Use the same registered local owner interface as the executor. Merely
        # parsing a dictionary literal would miss computed or withdrawn rules.
        from .feedback_scratch_adapter import load_controller
        try:
            controller, owner_digest = load_controller(root)
        except (ImportError, SyntaxError) as error:
            raise ValueError("Registered HOH budget controller is unavailable") from error
        budgets = getattr(controller, "BUDGETS", None)
        if placement_flag is not None:
            ledger_area = Path(getattr(controller, "AREA", ""))
    launch.require(isinstance(budgets, dict), "HOH budget registry is unavailable")
    rule = budgets.get(budget)
    legacy = budgets.get("d01-scratch-memory-20261126")
    previous_deadline = budgets.get(DEADLINE_SCRATCH_BUDGET)
    launch.require(isinstance(rule, dict) and isinstance(legacy, dict) and
                   (not owner_tmpfs or isinstance(previous_deadline, dict)),
                   "Owner tmpfs campaign rule is unavailable" if owner_tmpfs else "Deadline campaign rule is unavailable")
    run_ids, old_ids = rule.get("runIds"), legacy.get("runIds")
    prior_ids = [] if placement_flag is None else previous_deadline.get("runIds")
    prior_rule = {} if placement_flag is None else previous_deadline
    launch.require(rule.get("archive") == legacy.get("archive") == campaign.get("archive_sha256") and
                   isinstance(rule.get("file"), str) and Path(rule["file"]).name == rule["file"] and
                   rule["file"] != legacy.get("file") and rule["file"].endswith(".json") and
                   (rule.get("attempts"), rule.get("seconds"), rule.get("perNode"), rule.get("node")) ==
                   (2, 2400, 2, "dev-01") and isinstance(run_ids, list) and isinstance(old_ids, list) and
                   all(isinstance(key, str) and launch.NAME.fullmatch(key) for key in run_ids + old_ids) and
                   len(run_ids) == len(set(run_ids)) == len(old_ids) == len(set(old_ids)) == 2 and
                   set(run_ids).isdisjoint(old_ids) and campaign.get("run_id") in run_ids and
                   rule.get("memoryBytes") == 3 * 1024**3, "Deadline campaign rule differs from the profile")
    if placement_flag is not None:
        launch.require(isinstance(prior_ids, list) and len(prior_ids) == len(set(prior_ids)) == 2 and
                       all(isinstance(key, str) and launch.NAME.fullmatch(key) for key in prior_ids) and
                       set(run_ids).isdisjoint(prior_ids) and rule["file"] != prior_rule.get("file") and
                       rule.get("archive") == prior_rule.get("archive"),
                       "Owner tmpfs campaign does not separate the earlier deadline ledger and IDs")
    pins = _literal_pins(argv[0], {"DEV01_OFFLINE_DEADLINE_WORKER_REVISION", "DEV01_OFFLINE_DEADLINE_WORKER_SHA256"},
                         expected_digest=profile["executable_sha256"])
    revision = rule.get("workerRevision")
    worker_sha = rule.get("workerSha256")
    launch.require(isinstance(revision, str) and re.fullmatch(r"[0-9a-f]{40}", revision) and
                   revision == pins["DEV01_OFFLINE_DEADLINE_WORKER_REVISION"] and _digest_or_none(worker_sha) and
                   worker_sha == pins["DEV01_OFFLINE_DEADLINE_WORKER_SHA256"],
                   "Deadline worker pin differs between the profile and the owner rule")
    try:
        shown = subprocess.run(["git", "-C", str(root), "show", revision + ":scripts/feedback-cluster-worker.py"],
                               capture_output=True, timeout=10, check=False)
    except subprocess.TimeoutExpired as error:
        raise ValueError("Deadline worker Git object read timed out") from error
    launch.require(shown.returncode == 0 and not shown.stderr and 0 < len(shown.stdout) <= 512 * 1024 and
                   launch.sha(shown.stdout) == worker_sha, "Deadline worker Git object is unavailable or differs from the rule")
    binding = {"mode": "DEADLINE_GIT_OBJECT", "worker_sha256": worker_sha, "worker_revision": revision,
               "owner_controller_sha256": owner_digest, "adapter_executable_sha256": profile["executable_sha256"]}
    if placement_flag is None:
        return binding
    launch.require(ledger_area is not None and ledger_area.is_dir() and not ledger_area.is_symlink() and
                   ledger_area.resolve() == ledger_area,
                   "Issued scratch campaign ledger root is unavailable")
    _, ledger_raw, ledger = _json_bytes(ledger_area / "remote" / rule["file"],
                                        "Issued scratch campaign ledger")
    issued = ledger.get("verifyAttempts")
    launch.require(ledger.get("schema") == "hoh-feedback-execution/1" and
                   ledger.get("maxVerifyAttempts") == 2 and ledger.get("maxVerifySeconds") == 2400 and
                   ledger.get("maxAttemptsPerNode") == 2 and ledger.get("archiveSha256") == rule["archive"] and
                   ledger.get("fixedNode") == "dev-01" and ledger.get("fixedRunIds") == run_ids and
                   isinstance(issued, list) and 1 <= len(issued) <= 2,
                   "Issued scratch campaign ledger differs from the profile")
    issued_ids = []
    for index, row in enumerate(issued):
        launch.require(isinstance(row, dict) and row.get("runId") == run_ids[index] and
                       row.get("archiveSha256") == rule["archive"] and row.get("node") == "dev-01" and
                       row.get("timeoutSeconds") == 1200, "Issued scratch attempt differs from the profile")
        issued_ids.append(row["runId"])
    launch.require(ledger.get("parent") == "hoh-feedback-mobility-" + budget and
                   ledger.get("fixedMemoryBytes") == rule["memoryBytes"] and
                   ledger.get("fixedWorkerRevision") == revision and ledger.get("fixedWorkerSha256") == worker_sha,
                   "Issued owner tmpfs ledger does not bind the profile")
    expected_id = run_ids[1 if owner_tmpfs else 0]
    launch.require(campaign.get("run_id") == expected_id and expected_id in issued_ids,
                   "Scratch timing campaign is not owner-issued for this placement mode")
    binding.update(mode="DEADLINE_OWNER_TMPFS_GIT_OBJECT" if owner_tmpfs else "DEADLINE_OWNER_BULK_CONTROL_GIT_OBJECT",
                   campaign_ledger_sha256=launch.sha(ledger_raw), campaign_issued_run_ids=issued_ids)
    if owner_tmpfs:
        binding["owner_tmpfs_bytes"] = OWNER_TMPFS_BYTES
    else:
        binding["owner_bulk_control"] = True
    if release is not None:
        binding.update(owner_release_revision=release["revision"],
                       owner_release_controller_sha256=release["controller_sha256"])
    return binding


def _digest_or_none(value):
    return isinstance(value, str) and launch.SHA.fullmatch(value) is not None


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


def _file_bytes(path, label, maximum=2 * 1024 * 1024):
    path = Path(path).absolute()
    launch.require(path.is_file() and path.resolve() == path and path.stat().st_size <= maximum,
                   label + " must be a bounded regular file")
    with path.open('rb') as stream:
        raw = stream.read(maximum + 1)
    launch.require(len(raw) <= maximum, label + " exceeds the evidence bound")
    return path, raw


def _json_bytes(path, label, maximum=2 * 1024 * 1024):
    path, raw = _file_bytes(path, label, maximum)
    try:
        value = json.loads(raw)
        launch.require(isinstance(value, dict), label + " must be a JSON object")
        return path, raw, value
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ValueError(label + " is not JSON") from error


def _owner_receipt(run_directory, run_id):
    stderr_path, raw = _file_bytes(run_directory / "stderr", "Scratch launch stderr")
    candidates = []
    for line in raw.decode(errors="replace").splitlines():
        if line.startswith('{"schema": "storage-job-receipt/v1"'):
            try:
                candidates.append(json.loads(line))
            except json.JSONDecodeError as error:
                raise ValueError("Scratch launch receipt is malformed") from error
    launch.require(len(candidates) == 1, "Scratch native receipt is missing or ambiguous")
    receipt = candidates[0]
    receipt_id = receipt.get("id")
    launch.require(isinstance(receipt_id, str) and len(receipt_id) == 32 and
                   all(character in "0123456789abcdef" for character in receipt_id),
                   "Native scratch receipt ID is invalid")
    receipts_root = SCRATCH_RECEIPTS_ROOT.absolute()
    receipt_path = receipts_root / (receipt_id + ".json")
    persisted_path, _, persisted = _json_bytes(receipt_path, "Persisted scratch receipt")
    launch.require(receipts_root.is_dir() and not receipts_root.is_symlink() and
                   receipts_root.resolve() == receipts_root and
                   persisted_path == receipt_path and persisted == receipt,
                   "Native scratch receipt is outside the owner receipt registry")
    lease = receipts_root.parent / "leases" / (receipt_id + ".json")
    launch.require(not lease.exists(), "Native scratch lease remains active or unresolved")
    return receipt_path, receipt


def _encoded_digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":")).encode()).hexdigest()


def _program_binding(request):
    required = {"program", "program_sha256", "execution_binding_sha256"}
    launch.require(isinstance(request, dict) and all(key in request for key in required),
                   "OMC run lacks its program binding")
    launch.require(isinstance(request["program"], str) and launch.NAME.fullmatch(request["program"]) and
                   all(isinstance(request[key], str) and launch.SHA.fullmatch(request[key])
                       for key in required - {"program"}),
                   "OMC program binding is invalid")
    return {key: request[key] for key in sorted(required)}


def _native_effect(work, run_id, campaign, worker_sha256, input_sha256):
    receipt_id = work.name.rsplit("-", 1)[-1]
    launch.require(work.parent.name == "runs" and
                   work.name == launch.owner_label(run_id) + "-" + receipt_id and
                   len(receipt_id) == 32 and all(char in "0123456789abcdef" for char in receipt_id),
                   "Native scratch work directory does not bind the run label")
    effect_path, _, effect = _json_bytes(
        work.parent.parent / "cache" / "feedback-scratch-effects" / (run_id + ".json"),
        "Native scratch effect")
    launch.require(effect.get("schema") == "omc-feedback-scratch-effect/1" and
                   effect.get("run_id") == run_id and effect.get("status") == "SUCCEEDED" and
                   effect.get("input_sha256") == input_sha256 and
                   effect.get("campaign_sha256") == _encoded_digest(campaign) and
                   effect.get("worker_sha256") == worker_sha256,
                   "Native scratch effect does not bind the stage")
    return effect_path, effect


def native_scratch_timing_sample(run_record, *, archive_sha256, worker_sha256, host_uid, now):
    """Read a settled HOH scratch run using the native receipt and stage contract.

    A generic async evidence document can only establish structural continuity.
    This reader follows the HOH scratch settlement contract.  It obtains the
    result from OMC's own run stdout, the receipt from the trusted owner
    registry, and the worker/archive identities from the receipt's work tree.
    """
    _digest(archive_sha256, "Expected archive digest")
    _digest(worker_sha256, "Expected worker digest")
    launch.require(isinstance(host_uid, str) and host_uid, "Expected host identity is missing")
    launch.require(type(now) in (int, float) and math.isfinite(now), "Current time is invalid")
    target = Path(run_record).absolute()
    launch.require(target.name == 'run.json' and target.parent.parent == launch.DEFAULT.parent / 'runs',
                   "OMC scratch run is outside the registered launch root")
    record_path, _, record = _json_bytes(target, "OMC scratch run record")
    launch.require(record.get("run_id") == target.parent.name, "OMC scratch run ID differs from its directory")
    launch.require(record.get("schema") == "omc-program-run/1" and
                   record.get("status") == "SUCCEEDED" and record.get("returncode") == 0 and
                   record.get("transport_error") is None and
                   record.get("execution_owner") == "scratch" and
                   record.get("execution_host_uid") == host_uid and record.get("node") == "dev-01",
                   "OMC run was not a successful native scratch execution")
    run_id = record.get("run_id")
    _name(run_id, "OMC run ID")
    request, plan = record.get("request"), record.get("plan")
    launch.require(isinstance(request, dict) and isinstance(plan, dict) and
                   plan.get("selected") == "dev-01" and plan.get("memory_bytes") == 3 * 1024**3 and
                   request.get("on") == "dev-01" and request.get("memory") == 3 * 1024**3,
                   "OMC scratch run differs from the fixed workload")
    program_binding = _program_binding(request)
    run_directory = record_path.parent
    input_path, input_raw = _file_bytes(run_directory / "input", "Scratch launch input")
    launch.require(launch.sha(input_raw) == request.get("input_sha256"), "Scratch launch input digest differs")
    try:
        envelope = json.loads(input_raw)
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ValueError("Scratch launch input is not JSON") from error
    campaign = envelope.get("campaign") if isinstance(envelope, dict) else None
    launch.require(isinstance(campaign, dict) and campaign.get("run_id") == run_id and
                   campaign.get("archive_sha256") == archive_sha256 and campaign.get("node") == "host:dev-01" and
                   campaign.get("memory_bytes") == 3 * 1024**3 and campaign.get("timeout_seconds") == 1200,
                   "Scratch launch campaign differs from the expected workload")
    stdout_path, stdout_raw = _file_bytes(run_directory / "stdout", "Scratch launch stdout")
    launch.require(launch.sha(stdout_raw) == record.get("stdout_sha256"), "Scratch launch stdout digest differs")
    try:
        result = json.loads(stdout_raw)
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ValueError("Scratch launch stdout is not JSON") from error
    launch.require(result.get("schema") == "omc-feedback-scratch-result/1" and
                   result.get("run_id") == run_id and result.get("status") == "SUCCEEDED" and
                   result.get("returncode") == 0, "Scratch worker result is not successful")
    receipt_path, receipt = _owner_receipt(run_directory, run_id)
    launch.require(receipt.get("label") == launch.owner_label(run_id) and
                   receipt.get("exit_code") == 0 and receipt.get("reason") == "command completed" and
                   receipt.get("ram_limit_bytes") == 3 * 1024**3 and receipt.get("swap_limit_bytes") == 0,
                   "Native scratch receipt differs from the OMC run")
    started_at = _timestamp(receipt.get("started_at"), "Native scratch start time")
    finished_at = _timestamp(receipt.get("finished_at"), "Native scratch finish time")
    launch.require(started_at <= finished_at <= now and now - finished_at <= MAX_NATIVE_SAMPLE_AGE_SECONDS,
                   "Native scratch receipt is stale or has invalid time")
    work_dir = receipt.get("work_dir")
    launch.require(isinstance(work_dir, str) and work_dir, "Native scratch work directory is missing")
    work = Path(work_dir).absolute()
    launch.require(work.is_dir() and not work.is_symlink() and work.resolve() == work and
                   work.parent.name == "runs" and
                   work.name == launch.owner_label(run_id) + "-" + receipt["id"],
                   "Native scratch work directory differs from the receipt")
    if isinstance(receipt.get("project"), str):
        launch.require(work.parent.parent.name == receipt["project"], "Native scratch project binding differs")
    stage_root = work / "artifacts" / "feedback-scratch" / run_id
    launch.require(stage_root.is_dir() and not stage_root.is_symlink() and stage_root.resolve() == stage_root,
                   "Scratch stage directory is unavailable")
    stage_path, _, stage = _json_bytes(stage_root / "stage.json", "Scratch stage manifest")
    stage_input_path, stage_input_raw = _file_bytes(stage_root / "input.json", "Scratch sealed input")
    launch.require(stage.get("schema") == "omc-feedback-scratch-stage/1" and stage.get("run_id") == run_id and
                   stage.get("archive_sha256") == archive_sha256 and stage.get("worker_sha256") == worker_sha256 and
                   launch.sha(stage_input_raw) == request.get("input_sha256"),
                   "Scratch stage does not bind the native run")
    stage_result_path, _, stage_result = _json_bytes(stage_root / "result.json", "Scratch verifier result")
    launch.require(stage_result.get("schema") == "hoh-feedback-cluster-result/1" and
                   stage_result.get("state") == "PASS" and
                   stage_result.get("archiveSha256") == archive_sha256 and
                   stage_result.get("baseCommit") == stage.get("revision"),
                   "Scratch verifier result does not bind the stage")
    stage_result_raw = json.dumps(stage_result, ensure_ascii=False, sort_keys=True,
                                  separators=(",", ":")).encode()
    launch.require(result.get("task_result_sha256") == launch.sha(stage_result_raw),
                   "Scratch task result digest differs from the verifier result")
    evidence = result.get("async_phase_evidence")
    launch.require(isinstance(evidence, dict) and evidence.get("run_id") == run_id and
                   evidence.get("input_sha256") == request.get("input_sha256") and
                   evidence.get("program_sha256") == worker_sha256,
                   "Scratch phase evidence differs from the native run")
    audit = audit_attempt(evidence)
    launch.require(audit["eligible_for_next_selection"] is True and result.get("async_phase_audit") == audit,
                   "Scratch phase evidence is incomplete")
    phases = evidence["phases"]
    expected_attempt = "attempt-" + hashlib.sha256(
        (run_id + "\0reservation:" + receipt["id"]).encode()).hexdigest()[:32]
    launch.require(evidence.get("attempt_id") == expected_attempt,
                   "Scratch phase attempt differs from the native reservation")
    launch.require(started_at - RECEIPT_CLOCK_SLOP_SECONDS <= phases[0]["started_at_epoch"],
                   "Scratch phase clock starts before the native receipt")
    launch.require(phases[-1]["finished_at_epoch"] <= finished_at + RECEIPT_CLOCK_SLOP_SECONDS,
                   "Scratch phase clock ends after the native receipt")
    verifier = phases[1]["output_artifact"]
    launch.require(verifier == _artifact_file(stage_result_path, "Scratch verifier output"),
                   "Scratch verifier output differs from the phase evidence")
    collected = phases[2]["output_artifact"]
    # The worker result and phase ledger only commit a digest of the artifact
    # declaration.  Re-read the declared files from the sealed stage before a
    # timing sample is allowed to represent successful collection.
    from . import feedback_scratch_adapter
    collected_artifacts = feedback_scratch_adapter.collect(stage_root, stage_result)
    launch.require(result.get("artifacts") == collected_artifacts,
                   "Scratch collected artifacts differ from the verifier declaration")
    artifacts_raw = json.dumps({"artifacts": collected_artifacts}, ensure_ascii=False,
                               sort_keys=True, separators=(",", ":")).encode()
    launch.require(collected == {"name": "collected-artifacts.json", "sha256": launch.sha(artifacts_raw),
                                 "bytes": len(artifacts_raw)},
                   "Scratch collection differs from the phase evidence")
    effect_path, effect = _native_effect(work, run_id, campaign, worker_sha256, request["input_sha256"])
    launch.require(effect.get("async_phase_evidence") == evidence and
                   effect.get("async_phase_audit") == audit and
                   effect.get("task_result_sha256") == result.get("task_result_sha256"),
                   "Native scratch effect differs from the launch result")
    return {
        "schema": NATIVE_SCRATCH_SAMPLE_SCHEMA,
        "status": "ELIGIBLE",
        "automatic_route_selection": "NOT_PERFORMED",
        "eligibility_scope": "SETTLED_NATIVE_SCRATCH_RECEIPT_AND_STAGE_BYTES",
        "run_id": run_id,
        "attempt_id": audit["attempt_id"],
        "receipt_id": receipt["id"],
        "host_uid": host_uid,
        **program_binding,
        "archive_sha256": archive_sha256,
        "worker_sha256": worker_sha256,
        "input_sha256": request["input_sha256"],
        "artifact_sha256": audit["artifact_sha256"],
        "phase_seconds": audit["phase_seconds"],
        "coordinator_elapsed_seconds": audit["coordinator_elapsed_seconds"],
        "receipt_elapsed_seconds": finished_at - started_at,
        "run_record": str(record_path),
        "receipt": str(receipt_path),
        "stage": str(stage_path),
        "sealed_input": str(stage_input_path),
        "verifier_result": str(stage_result_path),
        "effect": str(effect_path),
        "stdout": str(stdout_path),
        "input": str(input_path),
    }


def next_native_scratch_timing(samples, *, archive_sha256, worker_sha256, host_uid, now,
                               minimum_samples=2, program_binding=None):
    """Summarize matching native samples for a later planner without selecting a route."""
    _digest(archive_sha256, "Expected archive digest")
    _digest(worker_sha256, "Expected worker digest")
    launch.require(host_uid == "host:dev-01", "Expected dev-01 scratch host")
    launch.require(type(now) in (int, float) and math.isfinite(now), "Current time is invalid")
    launch.require(isinstance(samples, list) and len(samples) <= 16, "Native sample count is invalid")
    launch.require(type(minimum_samples) is int and 1 <= minimum_samples <= 16,
                   "Minimum sample count is invalid")
    if program_binding is not None:
        expected_binding = _program_binding(program_binding)
    else:
        expected_binding = None
    verified, held, identities = [], [], set()
    for index, row in enumerate(samples):
        if not isinstance(row, dict) or set(row) != {"run_record"}:
            held.append({"sample_index": index, "reason": "INVALID_SAMPLE_FIELDS"})
            continue
        try:
            sample = native_scratch_timing_sample(
                row["run_record"], archive_sha256=archive_sha256, worker_sha256=worker_sha256,
                host_uid=host_uid, now=now)
            if expected_binding is not None and _program_binding(sample) != expected_binding:
                held.append({"sample_index": index, "run_record": row["run_record"],
                             "reason": "PROGRAM_BINDING_CHANGED"})
                continue
            identity = (sample["run_id"], sample["attempt_id"], sample["receipt_id"])
            if identity in identities:
                held.append({"sample_index": index, "run_record": row["run_record"],
                             "reason": "DUPLICATE_NATIVE_SAMPLE"})
                continue
            identities.add(identity)
            verified.append(sample)
        except (OSError, TypeError, ValueError) as error:
            held.append({"sample_index": index, "run_record": row["run_record"],
                         "reason": str(error)[:200]})
    result = {
        "schema": NATIVE_SCRATCH_NEXT_PLAN_SCHEMA,
        "read_only": True,
        "automatic_route_selection": "NOT_PERFORMED",
        "archive_sha256": archive_sha256,
        "worker_sha256": worker_sha256,
        "host_uid": host_uid,
        **({"program_binding": expected_binding} if expected_binding is not None else {}),
        "minimum_samples": minimum_samples,
        "eligible_samples": verified,
        "held_samples": held,
    }
    if len(verified) < minimum_samples:
        return {**result, "status": "INSUFFICIENT_SAMPLES",
                "next_action": "COLLECT_ANOTHER_SETTLED_NATIVE_SCRATCH_RECEIPT"}
    phase_medians, gap_median = phase_timing_summary(verified)
    return {**result, "status": "READY_FOR_LATER_TIMING_PREDICTION",
            "coordinator_elapsed_seconds_median": statistics.median(
                row["coordinator_elapsed_seconds"] for row in verified),
            "phase_seconds_median": phase_medians,
            "coordinator_phase_gap_seconds_median": gap_median,
            "phase_summary_scope": "INDEPENDENT_COMPONENT_MEDIANS; gap is unattributed coordinator time",
            "next_action": "PASS_THIS_FIXED_SCOPE_TO_A_SEPARATE_PLANNER_CONSUMER"}


def phase_timing_summary(samples):
    """Separate per-component medians from the median of end-to-end observations."""
    launch.require(isinstance(samples, list) and samples, "No successful coordinator samples")
    phase_medians = {}
    gaps = []
    for sample in samples:
        phases = sample.get("phase_seconds") if isinstance(sample, dict) else None
        launch.require(isinstance(phases, dict) and set(phases) == set(PHASES),
                       "Coordinator phase breakdown differs")
        values = []
        for name in PHASES:
            value = phases[name]
            launch.require(type(value) in (int, float) and math.isfinite(value) and value >= 0,
                           "Coordinator phase duration is invalid")
            values.append(value)
        elapsed = sample.get("coordinator_elapsed_seconds")
        launch.require(type(elapsed) in (int, float) and math.isfinite(elapsed),
                       "Coordinator elapsed duration is invalid")
        gap = elapsed - sum(values)
        launch.require(gap >= -len(PHASES) * 1e-6,
                       "Coordinator phase accounting overlaps")
        gaps.append(max(0.0, gap))
    for name in PHASES:
        phase_medians[name] = round(statistics.median(sample["phase_seconds"][name] for sample in samples), 6)
    return phase_medians, round(statistics.median(gaps), 6)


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
    timing = sub.add_parser("next-native-scratch-timing",
                            help="Read matching native scratch receipts for a later timing consumer")
    timing.add_argument("--run-record", type=Path, action="append", default=[])
    timing.add_argument("--archive-sha256", required=True)
    timing.add_argument("--worker-sha256", required=True)
    timing.add_argument("--host-uid", required=True)
    timing.add_argument("--now", type=float, help="Replay sample eligibility at this UNIX timestamp (default: current time)")
    timing.add_argument("--minimum-samples", default=2, type=int)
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
    if args.command == "next-native-scratch-timing":
        result = next_native_scratch_timing(
            [{"run_record": str(run)} for run in args.run_record],
            archive_sha256=args.archive_sha256, worker_sha256=args.worker_sha256,
            host_uid=args.host_uid, now=time.time() if args.now is None else args.now, minimum_samples=args.minimum_samples)
        print(json.dumps(result, ensure_ascii=False, sort_keys=True))
        return 0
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
