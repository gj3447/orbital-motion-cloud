"""Read the HOH main worker object that gates the D01/D05 owner review.

The probe never reads a working-tree file, invokes a HOH command, or changes a
Git reference.  A matching ``main`` object says only that the candidate bytes
are present in the owner's main branch.  The owner still has to record the
deadline, stage-cap, and campaign contract before OMC can submit work.
"""
from __future__ import annotations

import hashlib
from pathlib import Path
import subprocess


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OWNER_ROOT = ROOT.parent / "HOH"
EXPECTED_ORIGIN = "https://github.com/gj3447/HOH.git"
CANDIDATE_REVISION = "83818a9ae67040bb8e3406a5062b540fdbc627c4"
CANDIDATE_WORKER_SHA256 = "3b5e184bbdabac0c64188d11d86f5cd4a4edf7a58b88f4fa4f9c79ca383e2911"
WORKER_PATH = "scripts/feedback-cluster-worker.py"
MAX_WORKER_BYTES = 512 * 1024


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


def _object(root, revision, path):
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
    if not 0 < size <= MAX_WORKER_BYTES:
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


def observe(*, owner_root=DEFAULT_OWNER_ROOT, candidate_revision=CANDIDATE_REVISION,
            candidate_worker_sha256=CANDIDATE_WORKER_SHA256, expected_origin=EXPECTED_ORIGIN):
    """Compare the selected ``main`` worker with the isolated deadline candidate.

    ``MATCH`` is an owner-review signal.  It deliberately does not mean that a
    campaign budget exists or that a worker is authorized for execution.
    """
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
    matched = main["sha256"] == candidate["sha256"]
    return {
        "schema": "omc-hoh-deadline-worker-probe/1",
        "status": "MATCH" if matched else "WAITING",
        "reason": "MAIN_WORKER_MATCHES_CANDIDATE" if matched else "CANDIDATE_WORKER_NOT_ADOPTED",
        "scope": "MAIN_GIT_OBJECT_ONLY",
        "owner_root": str(root),
        "origin": origin,
        "candidate": candidate,
        "main": main,
        "next_action": (
            "OWNER_RECORDS_DEADLINE_STAGE_CAP_AND_CAMPAIGN_CONTRACT"
            if matched else "OWNER_ADOPTS_CANDIDATE_OR_RECORDS_A_SUCCESSOR_CONTRACT"
        ),
    }
