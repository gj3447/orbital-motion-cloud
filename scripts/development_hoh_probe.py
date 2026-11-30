"""Check the main worker object and scoped HOH issuance for the dev-01 deadline candidate.

A matching ledger identifies the issued campaign. Either observation is a review signal,
and neither issues an ID or submits work.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import subprocess

from .rebalance_corpus import read_bytes


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OWNER_ROOT = ROOT.parent / "HOH"
EXPECTED_ORIGIN = "https://github.com/gj3447/HOH.git"
CANDIDATE_REVISION = "83818a9ae67040bb8e3406a5062b540fdbc627c4"
CANDIDATE_WORKER_SHA256 = "3b5e184bbdabac0c64188d11d86f5cd4a4edf7a58b88f4fa4f9c79ca383e2911"
WORKER_PATH = "scripts/feedback-cluster-worker.py"
MAX_WORKER_BYTES = 512 * 1024
DEADLINE_BUDGET = "d01-offline-stage-deadline-20261129"
CAMPAIGN_LEDGER = Path(".usl/local/feedback-20261110/remote/d01-offline-stage-deadline-execution-20261129.json")
RUN_IDS = ("d01-feedback-deadline-20261129-01", "d01-feedback-deadline-20261129-02")
GIB = 1024**3


def _unknown(reason, **evidence):
    return {
        "schema": "omc-hoh-deadline-worker-probe/1",
        "status": "UNKNOWN",
        "reason": reason,
        "scope": "MAIN_GIT_OBJECT_ONLY",
        "evidence": evidence,
    }


def _git(root, *args, maximum=4096):
    try:
        result = subprocess.run(
            ["git", "--no-replace-objects", "-C", str(root), *args],
            capture_output=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise ValueError("GIT_READ_UNAVAILABLE") from error
    if result.returncode != 0 or len(result.stdout) > maximum or result.stderr:
        raise ValueError("GIT_READ_UNAVAILABLE")
    return result.stdout


def _git_text(root, *args):
    raw = _git(root, *args)
    try:
        return raw.decode("utf-8").strip()
    except UnicodeDecodeError as error:
        raise ValueError("GIT_READ_UNAVAILABLE") from error


def _object(root, revision, path, *, maximum=MAX_WORKER_BYTES):
    revision = _git_text(root, "rev-parse", "--verify", revision + "^{commit}")
    tree = _git_text(root, "ls-tree", "-z", revision, "--", path)
    rows = [row for row in tree.split("\0") if row]
    if len(rows) != 1 or "\t" not in rows[0]:
        raise ValueError("WORKER_OBJECT_UNAVAILABLE")
    header, found_path = rows[0].split("\t", 1)
    fields = header.split()
    if found_path != path or len(fields) != 3 or fields[0] not in {"100644", "100755"} or fields[1] != "blob":
        raise ValueError("WORKER_OBJECT_UNAVAILABLE")
    size = int(_git_text(root, "cat-file", "-s", fields[2]))
    if not 0 < size <= maximum:
        raise ValueError("WORKER_OBJECT_UNAVAILABLE")
    raw = _git(root, "cat-file", "blob", fields[2], maximum=size)
    if len(raw) != size:
        raise ValueError("WORKER_OBJECT_UNAVAILABLE")
    return {
        "revision": revision,
        "path": path,
        "blob": fields[2],
        "sha256": hashlib.sha256(raw).hexdigest(),
        "bytes": len(raw),
    }


def _issued_campaign(root, candidate):
    """Read the owner-issued ledger, never a mutable controller worktree rule."""
    path = root / CAMPAIGN_LEDGER
    try:
        raw = read_bytes(path, limit=64 * 1024)
        value = json.loads(raw)
    except FileNotFoundError as error:
        raise ValueError("DEADLINE_CAMPAIGN_UNISSUED") from error
    except (OSError, ValueError) as error:
        raise ValueError("DEADLINE_CAMPAIGN_LEDGER_UNAVAILABLE") from error
    if not isinstance(value, dict):
        raise ValueError("DEADLINE_CAMPAIGN_LEDGER_INVALID")
    ids = value.get("fixedRunIds")
    issued = value.get("verifyAttempts")
    expected = {"schema": "hoh-feedback-execution/1", "parent": "hoh-feedback-mobility-" + DEADLINE_BUDGET,
                "fixedNode": "dev-01", "fixedMemoryBytes": 3 * GIB,
                "maxVerifyAttempts": 2, "maxVerifySeconds": 2400, "maxAttemptsPerNode": 2,
                "archiveSha256": "4f6aea7a8c108ae19c791e7175c08dacdd785803abdacc18baf45a9106de66e5",
                "fixedWorkerRevision": candidate["revision"], "fixedWorkerSha256": candidate["sha256"]}
    if any(value.get(key) != item for key, item in expected.items()):
        raise ValueError("DEADLINE_CAMPAIGN_LEDGER_INVALID")
    if not (value.get("fixedRunId") is None and ids == list(RUN_IDS) and isinstance(issued, list) and len(issued) <= 2):
        raise ValueError("DEADLINE_CAMPAIGN_LEDGER_INVALID")
    if not issued:
        raise ValueError("DEADLINE_CAMPAIGN_UNISSUED")
    issued_ids = []
    for index, row in enumerate(issued):
        if not (isinstance(row, dict) and row.get("runId") == ids[index] and row.get("archiveSha256") == expected["archiveSha256"] and
                row.get("node") == "dev-01" and row.get("timeoutSeconds") == 1200):
            raise ValueError("DEADLINE_CAMPAIGN_LEDGER_INVALID")
        issued_ids.append(row["runId"])
    return {"ledger_sha256": hashlib.sha256(raw).hexdigest(), "budget": DEADLINE_BUDGET,
            "archive_sha256": expected["archiveSha256"], "run_ids": ids, "issued_run_ids": issued_ids,
            "memory_bytes": expected["fixedMemoryBytes"], "timeout_seconds": 1200,
            "worker_revision": expected["fixedWorkerRevision"], "worker_sha256": expected["fixedWorkerSha256"],
            "ledger_path": str(CAMPAIGN_LEDGER)}


def observe(*, owner_root=DEFAULT_OWNER_ROOT, candidate_revision=CANDIDATE_REVISION,
            candidate_worker_sha256=CANDIDATE_WORKER_SHA256, expected_origin=EXPECTED_ORIGIN):
    """Compare the global worker or a separately issued scope with the verified candidate."""
    root = Path(owner_root).absolute()
    if not (root.is_dir() and not root.is_symlink() and root.resolve() == root):
        return _unknown("OWNER_CHECKOUT_UNAVAILABLE", owner_root=str(root))
    try:
        if _git_text(root, "rev-parse", "--show-toplevel") != str(root):
            return _unknown("OWNER_CHECKOUT_UNAVAILABLE", owner_root=str(root))
        origin = _git_text(root, "config", "--get", "remote.origin.url")
    except ValueError:
        return _unknown("OWNER_REMOTE_UNAVAILABLE", owner_root=str(root))
    if origin != expected_origin:
        return _unknown(
            "OWNER_REMOTE_IDENTITY_MISMATCH",
            owner_root=str(root),
            expected_origin=expected_origin,
        )
    try:
        candidate = _object(root, candidate_revision, WORKER_PATH)
    except ValueError as error:
        return _unknown(str(error), owner_root=str(root), candidate_revision=candidate_revision)
    if candidate["sha256"] != candidate_worker_sha256:
        return _unknown(
            "CANDIDATE_WORKER_SHA_MISMATCH",
            owner_root=str(root),
            candidate=candidate,
            expected_candidate_worker_sha256=candidate_worker_sha256,
        )
    try:
        main = _object(root, "refs/heads/main", WORKER_PATH)
    except ValueError as error:
        return _unknown(str(error), owner_root=str(root), candidate=candidate)
    global_match = main["sha256"] == candidate["sha256"]
    scoped = None
    scoped_error = None
    try:
        scoped = _issued_campaign(root, candidate)
    except ValueError as error:
        scoped_error = str(error)
    if scoped is not None:
        status = "MATCH"
        reason = "SCOPED_CAMPAIGN_AND_GLOBAL_WORKER" if global_match else "SCOPED_CAMPAIGN_RULE_MATCHES_CANDIDATE"
        scope = "SCOPED_CAMPAIGN_RULE/1" if not global_match else "SCOPED_CAMPAIGN_RULE_AND_GLOBAL_WORKER/1"
    elif global_match:
        status, reason, scope = "MATCH", "GLOBAL_WORKER_OBJECT_ONLY", "GLOBAL_WORKER_OBJECT_ONLY/1"
    elif scoped_error in {"DEADLINE_CAMPAIGN_LEDGER_UNAVAILABLE", "DEADLINE_CAMPAIGN_LEDGER_INVALID"}:
        status, reason, scope = "UNKNOWN", scoped_error, "SCOPED_CAMPAIGN_RULE_AND_GLOBAL_WORKER/1"
    else:
        status, reason, scope = "WAITING", "CANDIDATE_NOT_ADOPTED_OR_CAMPAIGN_UNAVAILABLE", "SCOPED_CAMPAIGN_RULE_AND_GLOBAL_WORKER/1"
    return {
        "schema": "omc-hoh-deadline-worker-probe/1",
        "status": status, "reason": reason, "scope": scope,
        "owner_root": str(root),
        "origin": origin,
        "candidate": candidate,
        "main": main,
        "global_worker_match": global_match,
        "scoped_campaign": scoped,
        **({"scoped_campaign_error": scoped_error} if scoped_error else {}),
        "next_action": (
            "OWNER_RECORDS_DEADLINE_STAGE_CAP_AND_CAMPAIGN_CONTRACT"
            if status == "MATCH" else "OWNER_ADOPTS_CANDIDATE_OR_RECORDS_A_SUCCESSOR_CONTRACT"
        ),
    }
