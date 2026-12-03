#!/usr/bin/python3 -B
"""Prepare and run the fixed HOH feedback worker under a managed scratch owner.

This adapter deliberately does not register a launch profile.  It makes the
missing scratch-owner primitives explicit: a sealed selected-source archive,
an immutable native-style request, bounded worker environment, and checked
result/artifact collection.  An owner must still install and register this
exact adapter before OMC can dispatch it to a real scratch job.
"""
from __future__ import annotations

import argparse
import base64
import fcntl
import hashlib
import importlib.util
import json
import math
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import time


MAX_STAGE_BYTES = 64 * 1024**2
MAX_STAGE_MEMBERS = 2_000
MAX_RESULT_BYTES = 256 * 1024
MAX_ARTIFACT_BYTES = 8 * 1024**2
MAX_FAILURE_EXCERPT_BYTES = 64 * 1024
MAX_OWNER_TMPFS_BYTES = 64 * 1024**2
MAX_RUNTIME_BYTES = 2 * 1024**3
SHARED_NODE_SHA256 = "7fde7b8afa198da66257f42ee2001d874c7355631e6d1579a5fb5ef1f246df4c"
PREPARE_SCHEMA = "omc-feedback-runtime-prepare/1"
PREPARE_RESULT_SCHEMA = "omc-feedback-runtime-prepare-result/1"
DEPENDENCY_SCHEMA = "omc-feedback-verify-dependencies/1"
DEPENDENCY_RESULT_SCHEMA = "omc-feedback-verify-dependencies-result/1"
NPM_REGISTRY = "https://registry.npmjs.org/"
ROOT = Path(__file__).resolve().parents[1]
DEFAULT_HOH_ROOT = ROOT.parent / "HOH"
HOH_ORIGIN = "https://github.com/gj3447/HOH.git"
RUN_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}\Z")
SHA256 = re.compile(r"[a-f0-9]{64}\Z")
ARTIFACT_NAME = re.compile(r"feedback-[a-z-]+\.(json|png|zip)\Z")
DEV01_OFFLINE_DEADLINE_BUDGET = "d01-offline-stage-deadline-20261129"
DEV01_OFFLINE_DEADLINE_WORKER_SHA256 = "3b5e184bbdabac0c64188d11d86f5cd4a4edf7a58b88f4fa4f9c79ca383e2911"
DEV01_OFFLINE_DEADLINE_WORKER_REVISION = "83818a9ae67040bb8e3406a5062b540fdbc627c4"


def require(value, message):
    if not value:
        raise ValueError(message)


def digest(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def file_sha256(path: Path) -> str:
    result = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            result.update(chunk)
    return result.hexdigest()


def encoded(value) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def direct_directory(path: Path, label: str) -> Path:
    path = Path(path).absolute()
    require(path.is_dir() and not path.is_symlink() and path.resolve() == path, label + " must be a direct directory")
    return path


def managed_scratch_state() -> Path:
    """Return a per-reservation state root or reject direct worker execution."""
    artifact = Path(os.environ.get("STORAGE_ARTIFACT_DIR", "")).absolute()
    cache = Path(os.environ.get("STORAGE_PROJECT_CACHE", "")).absolute()
    require(artifact.is_dir() and not artifact.is_symlink() and artifact.name == "artifacts" and
            artifact.resolve() == artifact and cache.is_dir() and not cache.is_symlink() and cache.resolve() == cache,
            "Feedback worker requires a managed scratch reservation")
    work = artifact.parent
    match = re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}-([a-f0-9]{32})", work.name)
    require(match is not None and work.parent.name == "runs", "Managed scratch work identity is unavailable")
    lease = Path.home() / ".local/state/storage-guard/leases" / (match.group(1) + ".json")
    value = json.loads(regular_bytes(lease, MAX_RESULT_BYTES, "Managed scratch lease"))
    require(value.get("id") == match.group(1) and value.get("child_pid") == os.getpid() and
            value.get("ram_limit_bytes") == 3 * 1024**3 and value.get("swap_limit_bytes") == 0 and
            value.get("scope_unit") == "omc-managed-" + match.group(1) + ".scope",
            "Managed scratch lease does not bind this feedback worker")
    cgroup = Path("/proc/self/cgroup").read_text()
    require(value["scope_unit"] in cgroup, "Feedback worker is outside its managed cgroup")
    state = artifact / "feedback-scratch"
    state.mkdir(mode=0o700, exist_ok=True)
    require(state.resolve() == state and not state.is_symlink(), "Managed feedback state binding changed")
    return state


def candidate_members(stage: Path) -> dict[str, bytes]:
    packed = regular_bytes(stage / "candidate.tar.gz", MAX_STAGE_BYTES, "Sealed feedback candidate")
    files = {}
    with tempfile.TemporaryFile() as handle:
        handle.write(packed); handle.seek(0)
        with tarfile.open(fileobj=handle, mode="r:gz") as archive:
            for member in archive:
                relative = Path(member.name)
                require(member.isfile() and not relative.is_absolute() and ".." not in relative.parts and member.name not in files,
                        "Candidate member is outside the sealed source scope")
                require(len(files) < MAX_STAGE_MEMBERS and 0 <= member.size <= MAX_STAGE_BYTES,
                        "Candidate source exceeds member bound")
                stream = archive.extractfile(member)
                require(stream is not None, "Candidate member is unreadable")
                raw = stream.read(member.size + 1)
                require(len(raw) == member.size, "Candidate member changed")
                files[member.name] = raw
    return files


def runtime_inventory(cache: Path) -> dict:
    """Read the paths used by the HOH offline worker without executing a cached program."""
    cache = direct_directory(cache, "Managed scratch cache")
    runtime = cache / "feedback-runtime"
    playwright = runtime / "playwright-1.63.0"
    node_path = Path("node-v24.21.0-linux-x64/bin/node")
    shared_node = cache.parent / "tools" / node_path
    def present(path, *, directory=False):
        return path.resolve() == path and (path.is_dir() if directory else path.is_file())
    shared = False
    if present(shared_node) and shared_node.stat().st_size <= MAX_RUNTIME_BYTES:
        shared = file_sha256(shared_node) == SHARED_NODE_SHA256
    components = {
        "node": shared or present(runtime / node_path),
        "playwright_package": present(playwright / "package.json"),
        "playwright_lock": present(playwright / "package-lock.json"),
        "chromium_cache": present(runtime / "browsers", directory=True),
        "private_libraries": present(runtime / "libraries/READY"),
        "font_match": present(runtime / "libraries/usr/bin/fc-match"),
        "font_cache": present(runtime / "font-cache", directory=True),
        "npm_cache": present(cache / "npm", directory=True),
    }
    return {"schema": "omc-feedback-runtime-inventory/1", "components": components,
            "missing": [name for name, exists in components.items() if not exists],
            "node_source": "shared" if shared else "project" if components["node"] else None}


def runtime_preflight(cache: Path, stage: Path | None = None) -> dict:
    """Check required cache entries; the worker checks offline installation and launches Chromium."""
    cache = direct_directory(cache, "Managed scratch cache")
    inventory = runtime_inventory(cache)
    if inventory["missing"]:
        return {"schema": "omc-feedback-scratch-runtime/1", "status": "WAITING_RUNTIME",
                "reason": "PINNED_NODE_BROWSER_NPM_CACHE_UNAVAILABLE", "inventory": inventory}
    runtime = cache / "feedback-runtime"
    node_root = cache.parent / "tools" if inventory["node_source"] == "shared" else runtime
    node = node_root / "node-v24.21.0-linux-x64/bin/node"
    playwright_root = runtime / "playwright-1.63.0"
    playwright = playwright_root / "node_modules/playwright/package.json"
    require(node.stat().st_size <= MAX_RUNTIME_BYTES,
            "Pinned runtime exceeds scratch preflight bound")
    version = subprocess.run([str(node), "--version"], capture_output=True, text=True, timeout=10)
    require(version.returncode == 0 and version.stdout.strip() == "v24.21.0", "Pinned Node version changed")
    if stage is not None:
        files = candidate_members(stage)
        require("browser-runtime/package-lock.json" in files and "repo/backend/ts/package-lock.json" in files,
                "Sealed candidate lacks the exact runtime locks")
        for name in ("package.json", "package-lock.json"):
            require(regular_bytes(playwright_root / name, MAX_RESULT_BYTES, "Cached Playwright manifest")
                    == files.get("browser-runtime/" + name), "Cached Playwright lock differs from the sealed candidate")
        if playwright.exists():
            require(not playwright.is_symlink() and playwright.stat().st_size <= MAX_RESULT_BYTES,
                    "Pinned Playwright manifest is invalid")
            value = json.loads(regular_bytes(playwright, MAX_RESULT_BYTES, "Pinned Playwright manifest"))
            require(value.get("version") == "1.63.0", "Pinned Playwright version changed")
    return {"schema": "omc-feedback-scratch-runtime/1", "status": "READY",
            "node_sha256": file_sha256(node), "inventory": inventory,
            "playwright_version": "1.63.0", "npm_cache": "OFFLINE_ONLY"}


def node_npm_runtime(cache: Path) -> dict:
    """Check only the pinned Node/NPM pair needed to prepare backend dependencies."""
    cache = direct_directory(cache, "Managed scratch cache")
    inventory = runtime_inventory(cache)
    if not inventory["components"]["node"]:
        return {"schema": "omc-feedback-node-npm/1", "status": "WAITING_RUNTIME",
                "reason": "PINNED_NODE_UNAVAILABLE", "inventory": inventory}
    node_root = cache.parent / "tools" if inventory["node_source"] == "shared" else cache / "feedback-runtime"
    node = node_root / "node-v24.21.0-linux-x64" / "bin" / "node"
    npm = node_root / "node-v24.21.0-linux-x64" / "lib" / "node_modules" / "npm" / "bin" / "npm-cli.js"
    require(node.is_file() and not node.is_symlink() and npm.is_file() and not npm.is_symlink() and
            node.stat().st_size <= MAX_RUNTIME_BYTES and npm.stat().st_size <= MAX_RESULT_BYTES,
            "Pinned Node/NPM files are invalid")
    node_sha256 = file_sha256(node)
    require(node_sha256 == SHARED_NODE_SHA256, "Pinned Node binary differs")
    version = subprocess.run([str(node), "--version"], capture_output=True, text=True, timeout=10)
    require(version.returncode == 0 and version.stdout.strip() == "v24.21.0", "Pinned Node version changed")
    return {"schema": "omc-feedback-node-npm/1", "status": "READY", "node": str(node),
            "npm_cli": str(npm), "node_source": inventory["node_source"], "node_sha256": node_sha256,
            "npm_cli_sha256": file_sha256(npm), "node_version": "v24.21.0"}


def regular_bytes(path: Path, limit: int, label: str) -> bytes:
    path = Path(path).absolute()
    require(path.is_file() and not path.is_symlink() and path.stat().st_size <= limit, label + " must be a bounded regular file")
    return path.read_bytes()


def write_once(path: Path, raw: bytes, label: str) -> None:
    if path.exists():
        require(path.is_file() and not path.is_symlink() and path.read_bytes() == raw, label + " changed")
        return
    temporary = path.with_name("." + path.name + ".tmp")
    with temporary.open("xb") as output:
        os.chmod(temporary, 0o600)
        output.write(raw)
        output.flush()
        os.fsync(output.fileno())
    os.replace(temporary, path)


def safe_tar_members(raw: bytes) -> dict[str, bytes]:
    files = {}
    # tarfile requires a seekable file for safe inspection.  Keep the archive
    # bounded before constructing the temporary reader.
    with tempfile.TemporaryFile() as handle:
        handle.write(raw); handle.seek(0)
        with tarfile.open(fileobj=handle, mode="r:") as archive:
            for member in archive:
                path = Path(member.name)
                require(member.isfile() and not path.is_absolute() and ".." not in path.parts and member.name not in files,
                        "Stage archive member is outside the fixed source scope")
                require(len(files) < MAX_STAGE_MEMBERS and 0 <= member.size <= MAX_STAGE_BYTES, "Stage archive exceeds member bound")
                source = archive.extractfile(member)
                require(source is not None, "Stage archive member is unreadable")
                value = source.read(member.size + 1)
                require(len(value) == member.size, "Stage archive member changed")
                files[member.name] = value
    return files


def _release_root(hoh_root: Path, revision: str, controller_sha256: str) -> Path:
    """Bind a non-canonical controller to an exact private HOH release worktree."""
    require(re.fullmatch(r"[0-9a-f]{40}", revision or "") is not None and
            SHA256.fullmatch(controller_sha256 or "") is not None,
            "Owner release identity is invalid")
    root = direct_directory(hoh_root, "HOH release root")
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
    require(origin.returncode == 0 and origin.stderr == b"" and origin.stdout.decode().strip() == HOH_ORIGIN and
            head.returncode == 0 and head.stderr == b"" and head.stdout.decode().strip() == revision,
            "Owner release identity differs")
    common_root = Path(common.stdout.decode().strip()) if common.returncode == 0 and common.stderr == b"" else None
    require(common_root is not None and common_root.name == ".git" and
            common_root.parent == DEFAULT_HOH_ROOT.resolve(),
            "Owner release common checkout differs")
    return root


def load_controller(hoh_root: Path = DEFAULT_HOH_ROOT, *, fixture: bool = False,
                    release_revision: str | None = None, release_controller_sha256: str | None = None):
    hoh_root = direct_directory(hoh_root, "HOH root")
    if not fixture:
        if hoh_root != DEFAULT_HOH_ROOT.resolve():
            require(release_revision is not None and release_controller_sha256 is not None,
                    "Feedback owner release identity is required")
            hoh_root = _release_root(hoh_root, release_revision, release_controller_sha256)
        else:
            require(release_revision is None and release_controller_sha256 is None,
                    "Canonical owner root cannot use release identity")
    path = hoh_root / "scripts" / "feedback-cluster.py"
    raw = regular_bytes(path, 512 * 1024, "HOH feedback controller")
    if not fixture and release_controller_sha256 is not None:
        require(digest(raw) == release_controller_sha256, "Owner release controller bytes differ")
    spec = importlib.util.spec_from_file_location("omc_feedback_controller", path)
    require(spec is not None and spec.loader is not None, "HOH feedback controller is not importable")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    require(Path(module.__file__).resolve() == path.resolve(), "HOH feedback controller source changed")
    if not fixture and release_controller_sha256 is not None:
        area = direct_directory(Path(getattr(module, "AREA", "")), "Owner release ledger root")
        require(area == DEFAULT_HOH_ROOT.resolve() / ".usl/local/feedback-20261110",
                "Owner release ledger root differs")
    return module, digest(raw)


def _issued_campaign_binding(hoh_root: Path, campaign: dict, budget: str, *, fixture: bool = False,
                             release_revision: str | None = None,
                             release_controller_sha256: str | None = None) -> tuple[object, dict]:
    """Accept an exact HOH-issued D01 campaign using the shared parent ledger contract."""
    require(isinstance(campaign, dict) and set(campaign) == {"schema", "budget", "run_id", "archive_sha256", "node",
            "memory_bytes", "timeout_seconds"} and campaign.get("schema") == "hoh-feedback-scratch-campaign/1",
            "Invalid HOH scratch campaign")
    require(campaign["budget"] == budget, "Scratch campaign selects the wrong owner budget")
    controller, _ = load_controller(hoh_root, fixture=fixture, release_revision=release_revision,
                                    release_controller_sha256=release_controller_sha256)
    rule = controller.BUDGETS.get(budget)
    run_ids = rule.get("runIds") if isinstance(rule, dict) else None
    require(isinstance(rule, dict) and (rule.get("attempts"), rule.get("seconds"), rule.get("perNode"), rule.get("node")) ==
            (2, 2400, 2, "dev-01") and isinstance(rule.get("file"), str) and SHA256.fullmatch(rule.get("archive", "")) and
            isinstance(run_ids, list) and len(run_ids) == 2 and len(set(run_ids)) == 2 and
            all(isinstance(value, str) and RUN_ID.fullmatch(value) for value in run_ids) and
            campaign["run_id"] in run_ids and campaign["archive_sha256"] == rule["archive"] and
            campaign["node"] == "host:dev-01" and campaign["memory_bytes"] == 3 * 1024**3 and
            campaign["timeout_seconds"] == 1200, "Scratch campaign differs from the fixed HOH budget")
    require(Path(rule["file"]).name == rule["file"] and rule["file"].endswith(".json"),
            "Scratch campaign ledger path is invalid")
    if budget == DEV01_OFFLINE_DEADLINE_BUDGET:
        old_rule = controller.BUDGETS.get("d01-scratch-memory-20261126")
        old_ids = old_rule.get("runIds") if isinstance(old_rule, dict) else None
        require(isinstance(old_ids, list) and len(old_ids) == 2 and len(set(old_ids)) == 2 and
                set(run_ids).isdisjoint(old_ids), "Deadline campaign IDs overlap the exhausted 20261126 campaign")
        require(Path(rule["file"]).name == rule["file"] and rule["file"] != old_rule.get("file") and
                rule["archive"] == old_rule.get("archive") and rule.get("memoryBytes") == campaign["memory_bytes"],
                "Deadline campaign must retain the archive and memory in a separate ledger")
    state = Path(controller.AREA) / "remote" / rule["file"]
    value = json.loads(regular_bytes(state, MAX_RESULT_BYTES, "HOH scratch campaign ledger"))
    require(value.get("schema") == "hoh-feedback-execution/1" and value.get("maxVerifyAttempts") == 2 and
            value.get("maxVerifySeconds") == 2400 and value.get("maxAttemptsPerNode") == 2 and
            value.get("archiveSha256") == rule["archive"] and value.get("fixedNode") == rule["node"] and
            value.get("fixedRunIds") == run_ids, "HOH scratch campaign ledger differs")
    if budget == DEV01_OFFLINE_DEADLINE_BUDGET:
        require(value.get("parent") == "hoh-feedback-mobility-" + budget and
                value.get("fixedMemoryBytes") == rule["memoryBytes"] and
                value.get("fixedWorkerRevision") == rule.get("workerRevision") and
                value.get("fixedWorkerSha256") == rule.get("workerSha256"),
                "Issued deadline ledger does not match the adopted memory and worker")
    attempts = value.get("verifyAttempts")
    require(isinstance(attempts, list) and len(attempts) <= rule["attempts"], "Scratch campaign attempt count differs")
    issued = set()
    for row in attempts:
        require(isinstance(row, dict) and row.get("runId") in run_ids and row["runId"] not in issued and
                row.get("archiveSha256") == rule["archive"] and row.get("node") == rule["node"] and
                row.get("timeoutSeconds") == campaign["timeout_seconds"], "Invalid or duplicate scratch campaign attempt")
        issued.add(row["runId"])
    require(campaign["run_id"] in issued, "HOH scratch campaign is not issued")
    return controller, rule


def campaign_binding(hoh_root: Path, campaign: dict, *, fixture: bool = False) -> tuple[object, dict]:
    return _issued_campaign_binding(hoh_root, campaign, "d01-scratch-memory-20261126", fixture=fixture)


def deadline_campaign_binding(hoh_root: Path, campaign: dict, *, fixture: bool = False) -> tuple[object, dict]:
    controller, rule = _issued_campaign_binding(hoh_root, campaign, DEV01_OFFLINE_DEADLINE_BUDGET, fixture=fixture)
    require(rule.get("workerRevision") == DEV01_OFFLINE_DEADLINE_WORKER_REVISION and
            rule.get("workerSha256") == DEV01_OFFLINE_DEADLINE_WORKER_SHA256,
            "Deadline campaign does not adopt the fixed worker revision")
    return controller, rule


def owner_tmpfs_campaign_binding(hoh_root: Path, campaign: dict, *, variant: str, fixture: bool = False,
                                 release_revision: str | None = None,
                                 release_controller_sha256: str | None = None) -> tuple[object, dict]:
    """Require a future, separately-issued A/B campaign before changing temp placement."""
    budget = "d01-offline-stage-owner-tmpfs-20261130"
    controller, rule = _issued_campaign_binding(hoh_root, campaign, budget, fixture=fixture,
                                                 release_revision=release_revision,
                                                 release_controller_sha256=release_controller_sha256)
    prior = [controller.BUDGETS.get(name, {}).get("runIds") for name in
             ("d01-scratch-memory-20261126", DEV01_OFFLINE_DEADLINE_BUDGET)]
    prior_rules = [controller.BUDGETS.get(name) for name in
                   ("d01-scratch-memory-20261126", DEV01_OFFLINE_DEADLINE_BUDGET)]
    require(all(isinstance(ids, list) and len(ids) == 2 for ids in prior) and
            all(set(rule["runIds"]).isdisjoint(ids) for ids in prior),
            "Owner tmpfs campaign IDs overlap an earlier campaign")
    require(all(isinstance(previous, dict) and isinstance(previous.get("file"), str) and
                rule["file"] != previous["file"] for previous in prior_rules) and
            all(previous.get("archive") == "4f6aea7a8c108ae19c791e7175c08dacdd785803abdacc18baf45a9106de66e5"
                for previous in prior_rules) and rule.get("archive") == "4f6aea7a8c108ae19c791e7175c08dacdd785803abdacc18baf45a9106de66e5",
            "Owner tmpfs campaign must use a separate ledger and the fixed archive")
    require(rule.get("memoryBytes") == 3 * 1024**3 and
            rule.get("workerRevision") == DEV01_OFFLINE_DEADLINE_WORKER_REVISION and
            rule.get("workerSha256") == DEV01_OFFLINE_DEADLINE_WORKER_SHA256,
            "Owner tmpfs campaign must retain the adopted worker and memory")
    ledger = json.loads(regular_bytes(Path(controller.AREA) / "remote" / rule["file"], MAX_RESULT_BYTES,
                                      "Owner tmpfs campaign ledger"))
    require(ledger.get("parent") == "hoh-feedback-mobility-" + budget and
            ledger.get("fixedMemoryBytes") == rule["memoryBytes"] and
            ledger.get("fixedWorkerRevision") == rule["workerRevision"] and
            ledger.get("fixedWorkerSha256") == rule["workerSha256"],
            "Owner tmpfs ledger does not bind the adopted worker and memory")
    expected = {"OWNER_BULK_CONTROL": 0, "OWNER_TMPFS": 1}.get(variant)
    require(expected is not None and campaign.get("run_id") == rule["runIds"][expected],
            "Owner placement variant uses the wrong fixed campaign ID")
    return controller, rule


def deadline_worker_from_revision(state: Path, run_id: str, hoh_root: Path, rule: dict, *, fixture: bool = False) -> Path:
    """Materialize only the owner-rule Git object into this reservation's stage."""
    require(RUN_ID.fullmatch(run_id), "Invalid deadline worker run ID")
    hoh_root = direct_directory(hoh_root, "HOH root")
    revision, worker_sha = rule.get("workerRevision"), rule.get("workerSha256")
    require(revision == DEV01_OFFLINE_DEADLINE_WORKER_REVISION and worker_sha == DEV01_OFFLINE_DEADLINE_WORKER_SHA256,
            "Deadline worker rule differs from the fixed profile")
    require(isinstance(revision, str) and re.fullmatch(r"[a-f0-9]{40}", revision) and
            isinstance(worker_sha, str) and SHA256.fullmatch(worker_sha), "Deadline worker rule is invalid")
    object_name = revision + ":scripts/feedback-cluster-worker.py"
    try:
        shown = subprocess.run(["git", "-C", str(hoh_root), "show", object_name],
                               capture_output=True, timeout=10, check=False)
    except OSError as error:
        raise ValueError("Owner Git object is unavailable") from error
    require(shown.returncode == 0 and not shown.stderr and 0 < len(shown.stdout) <= 512 * 1024,
            "Owner Git worker object is unavailable")
    require(digest(shown.stdout) == worker_sha, "Owner Git worker bytes differ from the campaign pin")
    state = direct_directory(state, "Adapter state")
    folder = state / run_id
    require(not folder.is_symlink(), "Deadline worker stage binding changed")
    folder.mkdir(mode=0o700, exist_ok=True)
    require(folder.is_dir() and folder.resolve() == folder, "Deadline worker stage binding changed")
    worker = folder / "deadline-feedback-cluster-worker.py"
    write_once(worker, shown.stdout, "Pinned deadline worker")
    require(digest(regular_bytes(worker, 512 * 1024, "Pinned deadline worker")) == worker_sha,
            "Pinned deadline worker changed")
    return worker


def effect_directory(cache: Path) -> Path:
    cache = direct_directory(cache, "Managed scratch cache")
    path = cache / "feedback-scratch-effects"
    require(not path.is_symlink(), "Scratch effect directory binding changed")
    path.mkdir(mode=0o700, exist_ok=True)
    require(path.is_dir() and path.resolve() == path, "Scratch effect directory binding changed")
    return path


def atomic_json(path: Path, value: dict) -> None:
    raw = encoded(value)
    temporary = path.with_name("." + path.name + ".tmp")
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(descriptor, "wb") as output:
            output.write(raw); output.flush(); os.fsync(output.fileno())
        os.replace(temporary, path)
    finally:
        if temporary.exists():
            temporary.unlink()


def effect_binding(run_id: str, raw_input: bytes, campaign: dict, worker: Path) -> dict:
    return {"schema": "omc-feedback-scratch-effect/1", "run_id": run_id,
            "input_sha256": digest(raw_input), "campaign_sha256": digest(encoded(campaign)),
            "worker_sha256": digest(regular_bytes(worker, 512 * 1024, "Feedback worker"))}


def begin_effect(cache: Path, binding: dict):
    root = effect_directory(cache)
    record = root / (binding["run_id"] + ".json")
    lock_path = root / (binding["run_id"] + ".lock")
    descriptor = os.open(lock_path, os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    lock = os.fdopen(descriptor, "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BaseException:
        lock.close()
        raise ValueError("Scratch campaign run is already being handled")
    try:
        if record.exists():
            prior = json.loads(regular_bytes(record, MAX_RESULT_BYTES, "Scratch effect record"))
            require({key: prior.get(key) for key in binding} == binding, "Scratch campaign ID is bound to another input or worker")
            if prior.get("status") == "SUCCEEDED":
                return lock, record, {**prior, "replayed": True}
            require(prior.get("status") == "WAITING_RUNTIME", "Scratch campaign has started or is uncertain; inspect its existing effect")
        atomic_json(record, {**binding, "status": "START_INTENT", "updated_at_epoch": time.time()})
        return lock, record, None
    except BaseException:
        lock.close()
        raise


def begin_prepare(cache: Path, run_id: str, manifest: dict):
    binding = {"schema": PREPARE_SCHEMA, "run_id": run_id, "archive_sha256": manifest["archive_sha256"],
               "metadata_sha256": manifest["metadata_sha256"], "worker_sha256": manifest["worker_sha256"]}
    cache = direct_directory(cache, "Managed scratch cache")
    root = cache / "feedback-runtime-preparations"
    require(not root.is_symlink(), "Runtime preparation directory binding changed")
    root.mkdir(mode=0o700, exist_ok=True)
    record, lock_path = root / (run_id + ".json"), root / (run_id + ".lock")
    descriptor = os.open(lock_path, os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    lock = os.fdopen(descriptor, "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if record.exists():
            prior = json.loads(regular_bytes(record, MAX_RESULT_BYTES, "Runtime preparation record"))
            require({key: prior.get(key) for key in binding} == binding, "Runtime preparation ID is bound to other bytes")
            if prior.get("status") == "SUCCEEDED":
                return lock, record, {**prior, "replayed": True}
            require(prior.get("status") == "WAITING_RUNTIME", "Runtime preparation is uncertain; inspect its existing receipt")
        atomic_json(record, {**binding, "status": "START_INTENT", "updated_at_epoch": time.time()})
        return lock, record, None
    except BaseException:
        lock.close()
        raise


def begin_dependency_prepare(cache: Path, run_id: str, manifest: dict, lock_sha256: str):
    binding = {"schema": DEPENDENCY_SCHEMA, "run_id": run_id, "archive_sha256": manifest["archive_sha256"],
               "metadata_sha256": manifest["metadata_sha256"], "worker_sha256": manifest["worker_sha256"],
               "backend_lock_sha256": lock_sha256}
    cache = direct_directory(cache, "Managed scratch cache")
    root = cache / "feedback-verify-dependency-preparations"
    require(not root.is_symlink(), "Verify dependency preparation directory binding changed")
    root.mkdir(mode=0o700, exist_ok=True)
    record, lock_path = root / (run_id + ".json"), root / (run_id + ".lock")
    descriptor = os.open(lock_path, os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    lock = os.fdopen(descriptor, "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if record.exists():
            prior = json.loads(regular_bytes(record, MAX_RESULT_BYTES, "Verify dependency preparation record"))
            require({key: prior.get(key) for key in binding} == binding, "Verify dependency preparation ID is bound to other bytes")
            if prior.get("status") == "SUCCEEDED":
                return lock, record, {**prior, "replayed": True}
            require(prior.get("status") == "WAITING_RUNTIME", "Verify dependency preparation is uncertain; inspect its record")
        atomic_json(record, {**binding, "status": "START_INTENT", "updated_at_epoch": time.time()})
        return lock, record, None
    except BaseException:
        lock.close()
        raise


def package_stage(state: Path, run_id: str, metadata: dict, emit, worker: Path) -> dict:
    require(RUN_ID.fullmatch(run_id), "Invalid run ID")
    state = direct_directory(state, "Adapter state")
    worker = Path(worker).absolute()
    worker_raw = regular_bytes(worker, 512 * 1024, "Feedback worker")
    folder = state / run_id
    require(not folder.is_symlink(), "Stage directory binding changed")
    folder.mkdir(mode=0o700, exist_ok=True)
    require(folder.is_dir() and folder.resolve() == folder, "Stage directory binding changed")
    with tempfile.SpooledTemporaryFile(max_size=MAX_STAGE_BYTES) as stream:
        emit(stream); stream.seek(0); archive = stream.read(MAX_STAGE_BYTES + 1)
    require(len(archive) <= MAX_STAGE_BYTES, "Selected source archive exceeds scratch bound")
    files = safe_tar_members(archive)
    transport = metadata.get("transport")
    require(isinstance(transport, dict) and transport.get("format") == "gzip-tar", "Feedback package needs sealed transport")
    require(files.get("feedback-input.json") is not None and files.get("candidate.tar.gz") is not None,
            "Feedback package transport is incomplete")
    staged = folder / "stage.tar"
    write_once(staged, archive, "Selected source archive")
    manifest = {
        "schema": "omc-feedback-scratch-stage/1", "run_id": run_id,
        "archive_sha256": digest(archive), "archive_bytes": len(archive),
        "revision": metadata.get("baseCommit"), "candidate_digest": metadata.get("candidateDigest"),
        "metadata_sha256": digest(encoded(metadata)), "worker": str(worker), "worker_sha256": digest(worker_raw),
        "transport_sha256": transport.get("sha256"), "transport_members": transport.get("members"),
    }
    require(isinstance(manifest["revision"], str) and re.fullmatch(r"[a-f0-9]{40}", manifest["revision"]), "Invalid fixed HOH revision")
    require(isinstance(manifest["candidate_digest"], str) and SHA256.fullmatch(manifest["candidate_digest"]), "Invalid fixed candidate digest")
    require(isinstance(manifest["transport_sha256"], str) and SHA256.fullmatch(manifest["transport_sha256"]), "Invalid transport digest")
    require(type(manifest["transport_members"]) is int and 0 < manifest["transport_members"] <= MAX_STAGE_MEMBERS,
            "Invalid transport member count")
    write_once(folder / "stage.json", encoded(manifest), "Stage manifest")
    return manifest


def package_prepare_stage(state: Path, run_id: str, metadata: dict, emit, worker: Path) -> dict:
    """Stage HOH's declared prepare package without admitting a verify workload."""
    require(RUN_ID.fullmatch(run_id), "Invalid runtime preparation ID")
    state = direct_directory(state, "Adapter state")
    require(isinstance(metadata, dict) and metadata.get("schema") == "hoh-feedback-cluster-input/1" and
            metadata.get("mode") == "prepare" and isinstance(metadata.get("files"), dict) and
            "transport" not in metadata, "Expected declared HOH prepare package")
    worker = Path(worker).absolute()
    worker_raw = regular_bytes(worker, 512 * 1024, "Feedback worker")
    folder = state / run_id
    require(not folder.is_symlink(), "Preparation stage directory binding changed")
    folder.mkdir(mode=0o700, exist_ok=True)
    require(folder.is_dir() and folder.resolve() == folder, "Preparation stage directory binding changed")
    with tempfile.SpooledTemporaryFile(max_size=MAX_STAGE_BYTES) as stream:
        emit(stream); stream.seek(0); archive = stream.read(MAX_STAGE_BYTES + 1)
    require(len(archive) <= MAX_STAGE_BYTES, "Prepare source archive exceeds bound")
    files = safe_tar_members(archive)
    expected = metadata["files"]
    require(set(files) == set(expected) | {"feedback-input.json"}, "Prepare package members differ")
    require(all(isinstance(name, str) and isinstance(value, str) and SHA256.fullmatch(value) and
                digest(files[name]) == value for name, value in expected.items()), "Prepare package bytes differ")
    require(files["feedback-input.json"] == encoded(metadata), "Prepare package metadata differs")
    staged = folder / "prepare-stage.tar"
    write_once(staged, archive, "Prepare source archive")
    manifest = {
        "schema": PREPARE_SCHEMA, "run_id": run_id, "archive_sha256": digest(archive),
        "archive_bytes": len(archive), "revision": metadata.get("baseCommit"),
        "metadata_sha256": digest(encoded(metadata)), "worker": str(worker),
        "worker_sha256": digest(worker_raw), "source_scope": metadata.get("sourceScope"),
    }
    require(isinstance(manifest["revision"], str) and re.fullmatch(r"[a-f0-9]{40}", manifest["revision"]),
            "Invalid fixed HOH prepare revision")
    require(isinstance(manifest["source_scope"], str) and manifest["source_scope"] == "PINNED_PUBLIC_TOOLCHAIN",
            "Invalid HOH prepare source scope")
    write_once(folder / "prepare-stage.json", encoded(manifest), "Prepare stage manifest")
    return manifest


def seal_request(state: Path, run_id: str, request_path: Path, *, input_raw: bytes | None = None) -> dict:
    folder = direct_directory(state, "Adapter state") / run_id
    manifest = json.loads(regular_bytes(folder / "stage.json", MAX_RESULT_BYTES, "Stage manifest"))
    request = json.loads(regular_bytes(request_path, MAX_RESULT_BYTES, "Scratch request"))
    binding = request.get("settlement_binding")
    expected = {"archive_sha256", "revision", "key", "task", "memory_bytes", "timeout_seconds", "input_sha256", "policy_sha256", "runner_sha256"}
    if "disk_bytes" in request:
        expected.add("disk_bytes")
    if binding is not None:
        expected.add("settlement_binding")
    require(set(request) == expected and request.get("key") == run_id and request.get("task") == "feedback-browser",
            "Scratch request does not bind the fixed feedback run")
    require(request.get("archive_sha256") == manifest["archive_sha256"] and request.get("revision") == manifest["revision"],
            "Scratch request does not bind this stage")
    require(type(request.get("memory_bytes")) is int and request["memory_bytes"] == 3 * 1024**3 and
            type(request.get("timeout_seconds")) is int and request["timeout_seconds"] == 1200,
            "Scratch request changes the fixed resource contract")
    if binding is not None:
        require(isinstance(binding, dict) and set(binding) == {"schema", "job_id", "terms_digest"} and
                binding.get("schema") == "mhc-hoh-test-credit-binding/1" and binding.get("job_id") == run_id and
                isinstance(binding.get("terms_digest"), str) and SHA256.fullmatch(binding["terms_digest"]),
                "Invalid TEST_CREDIT binding")
    if input_raw is None:
        input_value = {"archive_sha256": request["archive_sha256"], "revision": request["revision"]}
        if binding is not None:
            input_value["settlement_binding"] = binding
        input_raw = encoded(input_value)
    require(len(input_raw) <= MAX_RESULT_BYTES, "Sealed feedback input exceeds bound")
    require(request["input_sha256"] == digest(input_raw), "Scratch request input digest differs")
    write_once(folder / "input.json", input_raw, "Sealed feedback input")
    write_once(folder / "request.json", encoded(request), "Scratch request")
    return {"schema": "omc-feedback-scratch-sealed-request/1", "run_id": run_id,
            "input_sha256": digest(input_raw), "settlement_bound": binding is not None}


def seal_prepare_request(state: Path, run_id: str, manifest: dict) -> dict:
    """Bind a cache-only preparation to immutable HOH bytes and its managed ID."""
    state = direct_directory(state, "Adapter state")
    folder = state / run_id
    require(manifest.get("schema") == PREPARE_SCHEMA and manifest.get("run_id") == run_id,
            "Prepare manifest differs from its stage")
    raw = encoded({"schema": PREPARE_SCHEMA, "run_id": run_id,
                   "archive_sha256": manifest["archive_sha256"], "revision": manifest["revision"],
                   "worker_sha256": manifest["worker_sha256"]})
    request = {"archive_sha256": manifest["archive_sha256"], "revision": manifest["revision"], "key": run_id,
               "task": "feedback-browser", "memory_bytes": 3 * 1024**3, "timeout_seconds": 1200,
               "input_sha256": digest(raw), "policy_sha256": digest(encoded({"prepare": manifest["metadata_sha256"]})),
               "runner_sha256": digest(regular_bytes(Path(__file__), MAX_RESULT_BYTES, "Scratch adapter"))}
    write_once(folder / "prepare-input.json", raw, "Sealed runtime preparation input")
    write_once(folder / "prepare-request.json", encoded(request), "Runtime preparation request")
    return request


def collect(folder: Path, result: dict) -> list[dict]:
    artifacts = folder / "artifacts"  # HOH writes to OMC_CLUSTER_SOURCE.parent / "artifacts".
    declared = result.get("artifacts")
    require(isinstance(declared, list) and 0 < len(declared) <= 16, "Worker artifact declaration missing")
    rows, total, names = [], 0, set()
    for item in declared:
        require(isinstance(item, dict) and set(item) == {"name", "bytes", "sha256"} and
                isinstance(item["name"], str) and ARTIFACT_NAME.fullmatch(item["name"]) and item["name"] not in names and
                type(item["bytes"]) is int and item["bytes"] >= 0 and isinstance(item["sha256"], str) and SHA256.fullmatch(item["sha256"]),
                "Invalid worker artifact declaration")
        raw = regular_bytes(artifacts / item["name"], MAX_ARTIFACT_BYTES, "Worker artifact")
        total += len(raw); require(total <= MAX_ARTIFACT_BYTES and len(raw) == item["bytes"] and digest(raw) == item["sha256"],
                                   "Worker artifact bytes differ")
        rows.append(item); names.add(item["name"])
    return rows


def phase_artifact(path: Path, limit: int, name: str) -> dict:
    raw = regular_bytes(path, limit, "Async phase artifact")
    return {"name": name, "sha256": digest(raw), "bytes": len(raw)}


def private_failure_evidence(folder: Path, stdout: bytes, stderr: bytes) -> dict:
    """Keep bounded local worker diagnostics outside the declared public artifacts."""
    artifacts = folder / "artifacts"
    artifacts.mkdir(mode=0o700, exist_ok=True)
    require(artifacts.is_dir() and not artifacts.is_symlink() and artifacts.resolve() == artifacts,
            "Managed artifacts directory changed")
    rows = []
    for name, raw in ((".worker-failure-stdout.log", stdout), (".worker-failure-stderr.log", stderr)):
        excerpt = raw[-MAX_FAILURE_EXCERPT_BYTES:]
        path = artifacts / name
        write_once(path, excerpt, "Private worker failure excerpt")
        rows.append({"name": name, "sha256": digest(excerpt), "bytes": len(excerpt),
                     "original_sha256": digest(raw), "original_bytes": len(raw),
                     "truncated": len(excerpt) != len(raw)})
    return {"schema": "omc-feedback-worker-failure-evidence/1",
            "scope": "PRIVATE_MANAGED_EXCERPT_NOT_DECLARED_OR_SELECTED",
            "selected_for_timing": False, "files": rows}


def async_phase_result(run_id: str, attempt_id: str, manifest: dict, input_artifact: dict, phases: list[dict]) -> tuple[dict, dict]:
    """Validate measured local phases without promoting them to route selection."""
    if __package__:
        from . import async_phase_evidence
    else:
        sys.path.insert(0, str(ROOT))
        from scripts import async_phase_evidence
    evidence = {"schema": async_phase_evidence.ATTEMPT_SCHEMA, "run_id": run_id,
                "attempt_id": attempt_id, "program_sha256": manifest["worker_sha256"],
                "input_sha256": input_artifact["sha256"], "clock": "COORDINATOR_EPOCH_SECONDS",
                "phases": phases}
    return evidence, async_phase_evidence.audit_attempt(evidence)


def stage_attempt_id(state: Path, run_id: str, *, managed: bool, supplied: str | None = None) -> str:
    if supplied is not None:
        require(not managed, "Managed scratch attempt ID derives from its reservation")
        require(RUN_ID.fullmatch(supplied), "Invalid supplied attempt ID")
        return supplied
    if managed:
        artifacts = Path(os.environ["STORAGE_ARTIFACT_DIR"]).absolute()
        match = re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}-([a-f0-9]{32})", artifacts.parent.name)
        require(match is not None, "Managed scratch reservation attempt is unavailable")
        seed = "reservation:" + match.group(1)
    else:
        seed = "fixture:" + str(Path(state).resolve())
    return "attempt-" + digest((run_id + "\0" + seed).encode())[:32]


def owner_tmpfs_placement(state: Path, *, runtime_root=Path("/run/user"), findmnt=None) -> dict:
    """Verify an owner-issued private tmpfs child without exposing its host path."""
    state = direct_directory(state, "Adapter state")
    require(state == managed_scratch_state(), "Owner tmpfs requires this managed scratch reservation")
    artifacts = Path(os.environ.get("STORAGE_ARTIFACT_DIR", "")).absolute()
    work = artifacts.parent
    match = re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}-([a-f0-9]{32})", work.name)
    require(artifacts.is_dir() and not artifacts.is_symlink() and artifacts.name == "artifacts" and
            match is not None and work.parent.name == "runs", "Managed artifacts binding changed")
    reservation_id = match.group(1)
    lease_path = Path.home() / ".local/state/storage-guard/leases" / (reservation_id + ".json")
    lease = json.loads(regular_bytes(lease_path, MAX_RESULT_BYTES, "Managed tmpfs lease"))
    project = lease.get("project")
    disk_bytes, memory_bytes, budget_bytes = (lease.get(key) for key in
                                               ("disk_budget_bytes", "memory_budget_bytes", "budget_bytes"))
    require(lease.get("id") == reservation_id and isinstance(project, str) and project == work.parent.parent.name and
            type(disk_bytes) is int and type(memory_bytes) is int and type(budget_bytes) is int and
            budget_bytes == 2 * 1024**3 and memory_bytes == MAX_OWNER_TMPFS_BYTES and
            disk_bytes == budget_bytes - memory_bytes and lease.get("ram_limit_bytes") == 3 * 1024**3 and
            lease.get("swap_limit_bytes") == 0 and lease.get("scope_unit") == "omc-managed-" + reservation_id + ".scope",
            "Managed tmpfs lease project differs")
    raw = os.environ.get("STORAGE_MEMORY_TMPDIR")
    require(isinstance(raw, str) and raw.startswith("/"), "Owner tmpfs was not issued")
    tmpdir = Path(raw)
    root = Path(runtime_root) / str(os.getuid())
    expected = root / "proxmox-scratch-memory" / project / reservation_id
    require(tmpdir == expected and tmpdir.resolve() == tmpdir, "Owner tmpfs directory differs from this reservation")
    for path in (root, root / "proxmox-scratch-memory", root / "proxmox-scratch-memory" / project, tmpdir):
        info = os.lstat(path)
        require(stat.S_ISDIR(info.st_mode) and not stat.S_ISLNK(info.st_mode) and
                info.st_uid == os.getuid() and stat.S_IMODE(info.st_mode) == 0o700,
                "Owner tmpfs directory is unsafe")
    query = findmnt or (lambda target: subprocess.run(
        ["findmnt", "--json", "-T", str(target), "-o", "FSTYPE,OPTIONS"], capture_output=True, timeout=5, check=False))
    mount = query(tmpdir)
    require(mount.returncode == 0 and len(mount.stdout) <= MAX_RESULT_BYTES, "Owner tmpfs mount is unavailable")
    rows = json.loads(mount.stdout).get("filesystems")
    require(isinstance(rows, list) and len(rows) == 1 and rows[0].get("fstype") == "tmpfs" and
            "rw" in str(rows[0].get("options", "")).split(","), "Owner tmpfs is not writable tmpfs")
    return {"schema": "omc-feedback-owner-tmpfs-placement/1", "scope": "OWNER_MANAGED_PRIVATE_TMPFS/1",
            "selected_for_timing": False, "directory_sha256": digest(str(tmpdir).encode()),
            "project_sha256": digest(project.encode()), "directory_bytes": os.lstat(tmpdir).st_blocks * 512,
            "issued_memory_bytes": memory_bytes, "issued_disk_bytes": disk_bytes,
            "issued_budget_bytes": budget_bytes, "ram_limit_bytes": lease["ram_limit_bytes"],
            "swap_limit_bytes": lease["swap_limit_bytes"], "environment": ["TMPDIR", "TMP", "TEMP"]}


def private_worker_environment(workspace: Path, bindings: dict, *, owner_tmpfs=None) -> dict:
    home = workspace / "home"
    home.mkdir(mode=0o700)
    # Fontconfig and browser profiles must not use the interactive user's fonts or credentials.
    base = {name: os.environ[name] for name in ("LANG", "LC_ALL", "TZ", "TMPDIR", "TMP", "TEMP")
            if name in os.environ}
    environment = {**base, "PATH": "/usr/bin:/bin", "HOME": str(home),
            "XDG_CONFIG_HOME": str(home / ".config"), "XDG_DATA_HOME": str(home / ".local/share"),
            "XDG_CACHE_HOME": str(home / ".cache"), **bindings}
    if owner_tmpfs is not None:
        require(owner_tmpfs.get("schema") == "omc-feedback-owner-tmpfs-placement/1" and
                owner_tmpfs.get("environment") == ["TMPDIR", "TMP", "TEMP"], "Owner tmpfs placement differs")
        directory = os.environ["STORAGE_MEMORY_TMPDIR"]
        environment.update(TMPDIR=directory, TMP=directory, TEMP=directory)
    return environment


def run_stage(state: Path, run_id: str, *, node: str, timeout: int = 1200, managed: bool = True,
              attempt_id: str | None = None, parent_deadline_monotonic: float | None = None, owner_tmpfs=None,
              placement=None) -> dict:
    if managed:
        require(direct_directory(state, "Adapter state") == managed_scratch_state(),
                "Feedback stage is not in this reservation")
    folder = direct_directory(state, "Adapter state") / run_id
    attempt_id = stage_attempt_id(state, run_id, managed=managed, supplied=attempt_id)
    manifest = json.loads(regular_bytes(folder / "stage.json", MAX_RESULT_BYTES, "Stage manifest"))
    request = json.loads(regular_bytes(folder / "request.json", MAX_RESULT_BYTES, "Scratch request"))
    worker = Path(manifest["worker"])
    require(digest(regular_bytes(worker, 512 * 1024, "Feedback worker")) == manifest["worker_sha256"], "Feedback worker changed")
    stage = folder / "source"; workspace = folder / "workspace"
    cache = Path(os.environ["STORAGE_PROJECT_CACHE"]) if managed else folder / "cache"
    result_path = folder / "result.json"
    require(not any(path.exists() for path in (stage, workspace, result_path)), "Scratch stage is already executed")
    stage.mkdir(mode=0o700); workspace.mkdir(mode=0o700)
    if not managed:
        cache.mkdir(mode=0o700)
    input_artifact = phase_artifact(folder / "input.json", MAX_RESULT_BYTES, "input.json")
    require(request.get("input_sha256") == input_artifact["sha256"], "Sealed input file digest differs from request")
    stage_started = time.time()
    archive = regular_bytes(folder / "stage.tar", MAX_STAGE_BYTES, "Selected source archive")
    require(digest(archive) == manifest["archive_sha256"], "Selected source archive changed")
    for name, raw in safe_tar_members(archive).items():
        output = stage / name; output.parent.mkdir(parents=True, exist_ok=True)
        output.write_bytes(raw); output.chmod(0o600)
    stage_finished = time.time()
    stage_artifact = phase_artifact(folder / "stage.tar", MAX_STAGE_BYTES, "stage.tar")
    runtime = runtime_preflight(cache, stage) if managed else {"status": "FIXTURE"}
    if runtime["status"] != "READY" and managed:
        return {"schema": "omc-feedback-scratch-result/1", "run_id": run_id, "status": "WAITING_RUNTIME",
                "reason": runtime["reason"], "runtime": runtime}
    environment = {"OMC_CLUSTER_SOURCE": str(stage), "OMC_CLUSTER_CACHE": str(cache),
                   "OMC_CLUSTER_RESULT": str(result_path), "OMC_CLUSTER_REQUEST": str(folder / "request.json"),
                   "OMC_CLUSTER_NODE": node}
    if managed:
        environment["OMC_FEEDBACK_OFFLINE"] = "1"
    process_timeout = timeout + 30
    if parent_deadline_monotonic is not None:
        require(node == "host:dev-01" and timeout == 1200 and managed and math.isfinite(parent_deadline_monotonic),
                "Worker parent deadline is invalid")
        environment["OMC_FEEDBACK_DEV01_OFFLINE_STAGE_DEADLINE"] = "1"
        environment["OMC_FEEDBACK_PARENT_DEADLINE_MONOTONIC"] = repr(parent_deadline_monotonic)
        remaining = parent_deadline_monotonic - time.monotonic()
        require(remaining > 0, "Parent deadline elapsed before the feedback worker")
        process_timeout = min(process_timeout, remaining)
    verifier_started = time.time()
    result = subprocess.run([sys.executable, str(worker)], cwd=workspace,
                            env=private_worker_environment(workspace, environment, owner_tmpfs=owner_tmpfs),
                            capture_output=True, timeout=process_timeout)
    require(result_path.is_file() and not result_path.is_symlink(), "Worker did not produce a result")
    task = json.loads(regular_bytes(result_path, MAX_RESULT_BYTES, "Worker result"))
    require(task.get("schema") == "hoh-feedback-cluster-result/1" and task.get("archiveSha256") == request["archive_sha256"] and
            task.get("baseCommit") == request["revision"] and task.get("node") == node,
            "Worker result does not bind the sealed request")
    require(task.get("settlementBinding") == request.get("settlement_binding"), "Worker settlement binding differs")
    verifier_finished = time.time()
    verified = result.returncode == 0 and task.get("state") == "PASS"
    verifier_output = phase_artifact(result_path, MAX_RESULT_BYTES, "result.json") if verified else None
    phases = [{"name": "archive_stage", "status": "SUCCEEDED", "run_id": run_id, "attempt_id": attempt_id,
               "started_at_epoch": stage_started, "finished_at_epoch": stage_finished,
               "input_artifact": input_artifact, "output_artifact": stage_artifact},
              {"name": "verifier", "status": "SUCCEEDED" if verified else "FAILED", "run_id": run_id,
               "attempt_id": attempt_id, "started_at_epoch": verifier_started, "finished_at_epoch": verifier_finished,
               "input_artifact": stage_artifact, "output_artifact": verifier_output}]
    artifacts = []
    if verified:
        collector_started = time.time()
        artifacts = collect(folder, task)
        collector_finished = time.time()
        collected_raw = encoded({"artifacts": artifacts})
        collected = {"name": "collected-artifacts.json", "sha256": digest(collected_raw), "bytes": len(collected_raw)}
        phases.append({"name": "collector", "status": "SUCCEEDED", "run_id": run_id, "attempt_id": attempt_id,
                       "started_at_epoch": collector_started, "finished_at_epoch": collector_finished,
                       "input_artifact": verifier_output, "output_artifact": collected})
    evidence, audit = async_phase_result(run_id, attempt_id, manifest, input_artifact, phases)
    failure = None if verified else private_failure_evidence(folder, result.stdout, result.stderr)
    return {"schema": "omc-feedback-scratch-result/1", "run_id": run_id, "returncode": result.returncode,
            "status": "SUCCEEDED" if verified else "FAILED",
            "task_result_sha256": digest(encoded(task)), "artifacts": artifacts,
            "stdout_sha256": digest(result.stdout), "stderr_sha256": digest(result.stderr),
            "async_phase_evidence": evidence, "async_phase_audit": audit,
            **({"temporary_placement": placement} if placement is not None else {}),
            **({"failure_evidence": failure} if failure is not None else {})}


def run_prepare_stage(state: Path, run_id: str, *, node: str, timeout: int = 1200, offline: bool = False) -> dict:
    """Run only HOH's pinned runtime preparation inside an existing scratch lease."""
    require(direct_directory(state, "Adapter state") == managed_scratch_state(),
            "Runtime preparation is not in this reservation")
    folder = state / run_id
    manifest = json.loads(regular_bytes(folder / "prepare-stage.json", MAX_RESULT_BYTES, "Prepare stage manifest"))
    request = json.loads(regular_bytes(folder / "prepare-request.json", MAX_RESULT_BYTES, "Prepare request"))
    input_raw = regular_bytes(folder / "prepare-input.json", MAX_RESULT_BYTES, "Prepare input")
    require(manifest.get("schema") == PREPARE_SCHEMA and request.get("key") == run_id and
            request.get("input_sha256") == digest(input_raw), "Runtime preparation binding differs")
    worker = Path(manifest["worker"])
    require(digest(regular_bytes(worker, 512 * 1024, "Feedback worker")) == manifest["worker_sha256"],
            "Feedback worker changed")
    cache = Path(os.environ["STORAGE_PROJECT_CACHE"])
    stage, workspace, result_path = folder / "prepare-source", folder / "prepare-workspace", folder / "prepare-result.json"
    require(not any(path.exists() for path in (stage, workspace, result_path)), "Runtime preparation already ran")
    stage.mkdir(mode=0o700); workspace.mkdir(mode=0o700)
    archive = regular_bytes(folder / "prepare-stage.tar", MAX_STAGE_BYTES, "Prepare source archive")
    require(digest(archive) == manifest["archive_sha256"], "Prepare source archive changed")
    for name, raw in safe_tar_members(archive).items():
        target = stage / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(raw); target.chmod(0o600)
    environment = {"OMC_CLUSTER_SOURCE": str(stage), "OMC_CLUSTER_CACHE": str(cache),
                   "OMC_CLUSTER_RESULT": str(result_path), "OMC_CLUSTER_REQUEST": str(folder / "prepare-request.json"),
                   "OMC_CLUSTER_NODE": node, "OMC_FEEDBACK_OFFLINE": "1" if offline else "0"}
    result = subprocess.run([sys.executable, str(worker)], cwd=workspace, env=private_worker_environment(workspace, environment),
                            capture_output=True, timeout=timeout + 30)
    require(result_path.is_file() and not result_path.is_symlink(), "Preparation worker did not produce a result")
    task = json.loads(regular_bytes(result_path, MAX_RESULT_BYTES, "Preparation worker result"))
    require(result.returncode == 0 and task.get("schema") == "hoh-feedback-cluster-result/1" and
            task.get("mode") == "prepare" and task.get("state") == "PASS" and task.get("archiveSha256") == request["archive_sha256"] and
            task.get("baseCommit") == request["revision"] and task.get("node") == node and
            task.get("settlementBinding") is None and task.get("artifacts") == [], "Runtime preparation failed")
    inventory = runtime_inventory(cache)
    runtime_pins = {key: task[key] for key in ("nodeSha256", "browserSha256", "runtimeLockSha256", "koreanFontSha256")
                    if key in task}
    if offline:
        require(not inventory["missing"] and len(runtime_pins) == 4 and
                all(isinstance(value, str) and SHA256.fullmatch(value) for value in runtime_pins.values()),
                "Offline browser canary did not attest all required runtime components")
    return {"schema": PREPARE_RESULT_SCHEMA, "run_id": run_id, "status": "SUCCEEDED",
            "archive_sha256": request["archive_sha256"], "revision": request["revision"],
            "worker_sha256": manifest["worker_sha256"], "runtime": inventory,
            "offline": offline, "runtime_pins": runtime_pins,
            "verify_dependencies": {"status": "NOT_CHECKED" if offline else "NOT_PREPARED",
                                    "reason": "PREPARE_PACKAGE_OMITS_REPO_BACKEND"},
            "worker_stdout_sha256": digest(result.stdout), "worker_stderr_sha256": digest(result.stderr),
            "task_result_sha256": digest(encoded(task))}


def sealed_verify_backend(stage_folder: Path, manifest: dict) -> tuple[dict, dict, dict]:
    """Read only backend package bytes from the sealed verify archive."""
    archive = regular_bytes(stage_folder / "stage.tar", MAX_STAGE_BYTES, "Verify source archive")
    require(digest(archive) == manifest["archive_sha256"], "Verify source archive changed")
    outer = safe_tar_members(archive)
    require(set(outer) == {"candidate.tar.gz", "feedback-input.json"}, "Verify source archive members differ")
    with tempfile.TemporaryDirectory(prefix="omc-feedback-verify-") as temporary:
        candidate_root = Path(temporary)
        candidate = candidate_root / "candidate.tar.gz"
        candidate.write_bytes(outer["candidate.tar.gz"])
        files = candidate_members(candidate_root)
    metadata = json.loads(outer["feedback-input.json"])
    require(metadata.get("schema") == "hoh-feedback-cluster-input/1" and metadata.get("mode") == "verify" and
            digest(encoded(metadata)) == manifest["metadata_sha256"], "Verify package metadata differs")
    package = files.get("repo/backend/ts/package.json")
    lock_raw = files.get("repo/backend/ts/package-lock.json")
    require(isinstance(package, bytes) and isinstance(lock_raw, bytes), "Verify package omits backend inputs")
    require(len(package) <= MAX_RESULT_BYTES and len(lock_raw) <= MAX_STAGE_BYTES, "Verify backend input exceeds bound")
    lock = json.loads(lock_raw)
    declared = metadata.get("files")
    require(isinstance(declared, dict) and
            declared.get("repo/backend/ts/package.json") == digest(package) and
            declared.get("repo/backend/ts/package-lock.json") == digest(lock_raw) and
            isinstance(lock.get("packages"), dict), "Verify package omits backend inputs")
    for name, row in lock["packages"].items():
        resolved = row.get("resolved", "") if isinstance(row, dict) else ""
        if not name:
            continue
        expected = row.get("integrity", "")
        algorithm, separator, encoded_digest = expected.partition("-")
        require(algorithm == "sha512" and separator, "Verify dependency lacks SHA-512 integrity")
        if resolved.startswith("file:vendor/"):
            relative = resolved.removeprefix("file:vendor/")
            require(relative and "/" not in relative and "\\" not in relative, "Verify vendor path escapes package")
            raw = files.get("repo/backend/ts/vendor/" + relative)
            require(isinstance(raw, bytes) and len(raw) <= MAX_STAGE_BYTES, "Verify archive omits vendor package")
            require(base64.b64encode(hashlib.sha512(raw).digest()).decode() == encoded_digest and
                    declared.get("repo/backend/ts/vendor/" + relative) == digest(raw),
                    "Verify vendor integrity differs")
        else:
            require(re.fullmatch(r"https://registry\.npmjs\.org/(?:@[^/]+/)?[^/]+/-/[^/]+\.tgz", resolved),
                    "Verify dependency registry is not the pinned public npm registry")
    backend_files = {"package.json": package, "package-lock.json": lock_raw}
    for name, raw in files.items():
        if name.startswith("repo/backend/ts/vendor/"):
            backend_files["vendor/" + name.rsplit("/", 1)[-1]] = raw
    return backend_files, metadata, {"lock_sha256": digest(lock_raw), "package_sha256": digest(package)}


def dependency_workspace(root: Path, backend_files: dict[str, bytes], lock_sha256: str) -> Path:
    root.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    root.mkdir(mode=0o700, exist_ok=True)
    require(root.is_dir() and not root.is_symlink() and root.resolve() == root, "Verify dependency workspace changed")
    for name in ("package.json", "package-lock.json"):
        source = backend_files.get(name)
        require(isinstance(source, bytes), "Verify dependency package input missing")
        write_once(root / name, source, "Verify dependency workspace " + name)
    for name, raw in sorted(backend_files.items()):
        if name.startswith("vendor/"):
            target = root / name
            target.parent.mkdir(mode=0o700, exist_ok=True)
            write_once(target, raw, "Verify dependency workspace vendor")
    require(digest(regular_bytes(root / "package-lock.json", MAX_STAGE_BYTES, "Prepared backend lock")) == lock_sha256,
            "Prepared backend lock changed")
    return root


def npm_environment(cache: Path, work: Path, node_binary: Path) -> dict:
    home = work / "npm-home"
    home.mkdir(mode=0o700)
    userconfig, globalconfig = home / "user.npmrc", home / "global.npmrc"
    write_once(userconfig, b"", "Private npm user config")
    write_once(globalconfig, b"", "Private npm global config")
    return {"PATH": str(node_binary.parent) + ":/usr/bin:/bin", "HOME": str(home),
            "npm_config_cache": str(cache / "npm"), "npm_config_userconfig": str(userconfig),
            "npm_config_globalconfig": str(globalconfig), "npm_config_registry": NPM_REGISTRY,
            "npm_config_ignore_scripts": "true", "npm_config_audit": "false",
            "npm_config_fund": "false", "npm_config_update_notifier": "false"}


def prepare_verify_dependencies_live(hoh_root: Path, run_id: str, node: str, timeout: int = 1200,
                                     *, fixture: bool = False) -> dict:
    """Populate project-only npm cache from the sealed verify archive, then prove offline reuse."""
    require(RUN_ID.fullmatch(run_id) and node == "host:dev-01" and 1 <= timeout <= 1200,
            "Invalid verify dependency preparation identity or timeout")
    state = managed_scratch_state()
    controller, _ = load_controller(hoh_root, fixture=fixture)
    cache = Path(os.environ["STORAGE_PROJECT_CACHE"])
    worker = direct_directory(hoh_root, "HOH root") / "scripts" / "feedback-cluster-worker.py"
    metadata, _, emit = controller.package("verify")
    manifest = package_stage(state, run_id, metadata, emit, worker)
    rule = controller.BUDGETS.get("d01-scratch-memory-20261126")
    require(isinstance(rule, dict) and manifest["archive_sha256"] == rule.get("archive"),
            "Verify package differs from the fixed D01 archive")
    prior_path = cache / "feedback-verify-dependency-preparations" / (run_id + ".json")
    if prior_path.exists():
        prior = json.loads(regular_bytes(prior_path, MAX_RESULT_BYTES, "Verify dependency preparation record"))
        terminal_schema = (prior.get("schema") == DEPENDENCY_RESULT_SCHEMA or
                           (prior.get("schema") == DEPENDENCY_SCHEMA and prior.get("resume_receipt_id") and
                            prior.get("offline_recheck") == "PASSED"))
        require(terminal_schema and prior.get("run_id") == run_id and
                prior.get("archive_sha256") == manifest["archive_sha256"] and
                prior.get("metadata_sha256") == manifest["metadata_sha256"] and
                prior.get("worker_sha256") == manifest["worker_sha256"] and
                prior.get("status") == "SUCCEEDED", "Verify dependency preparation is uncertain or bound to other bytes")
        return {**prior, "replayed": True, "preparation_record": str(prior_path)}
    backend_files, package_metadata, digests = sealed_verify_backend(state / run_id, manifest)
    runtime = node_npm_runtime(cache)
    if runtime["status"] != "READY":
        return {"schema": DEPENDENCY_RESULT_SCHEMA, "run_id": run_id, "status": "WAITING_RUNTIME",
                "reason": runtime["reason"], "runtime": runtime}
    lock, record, replay = begin_dependency_prepare(cache, run_id, manifest, digests["lock_sha256"])
    if replay is not None:
        lock.close()
        return replay
    try:
        node_binary, npm_cli = Path(runtime["node"]), Path(runtime["npm_cli"])
        npm = [str(node_binary), str(npm_cli)]
        prepared = dependency_workspace(state / run_id / "dependency-prepared", backend_files, digests["lock_sha256"])
        offline = dependency_workspace(state / run_id / "dependency-offline-check", backend_files, digests["lock_sha256"])
        env = npm_environment(cache, state / run_id, node_binary)
        deadline = time.monotonic() + timeout
        def remaining_timeout():
            remaining = deadline - time.monotonic()
            require(remaining > 0, "Verify dependency preparation timeout exhausted")
            return max(1, math.ceil(remaining))
        online = subprocess.run([*npm, "ci", "--ignore-scripts", "--no-audit", "--no-fund"], cwd=prepared,
                                env=env, capture_output=True, timeout=remaining_timeout())
        if online.returncode != 0:
            failed = {"schema": DEPENDENCY_RESULT_SCHEMA, "run_id": run_id, "status": "FAILED",
                      "failure_stage": "ONLINE_NPM_CI", "returncode": online.returncode,
                      "reason": online.stderr.decode(errors="replace")[-240:],
                      "archive_sha256": manifest["archive_sha256"], "backend_lock_sha256": digests["lock_sha256"]}
            atomic_json(record, failed)
            return {**failed, "preparation_record": str(record)}
        checked = subprocess.run([*npm, "ci", "--offline", "--ignore-scripts", "--no-audit", "--no-fund"], cwd=offline,
                                 env=env, capture_output=True, timeout=remaining_timeout())
        if checked.returncode != 0:
            failed = {"schema": DEPENDENCY_RESULT_SCHEMA, "run_id": run_id, "status": "FAILED",
                      "failure_stage": "OFFLINE_NPM_CI", "returncode": checked.returncode,
                      "reason": checked.stderr.decode(errors="replace")[-240:],
                      "archive_sha256": manifest["archive_sha256"], "backend_lock_sha256": digests["lock_sha256"]}
            atomic_json(record, failed)
            return {**failed, "preparation_record": str(record)}
        result = {"schema": DEPENDENCY_RESULT_SCHEMA, "run_id": run_id, "status": "SUCCEEDED",
                  "archive_sha256": manifest["archive_sha256"], "revision": manifest["revision"],
                  "worker_sha256": manifest["worker_sha256"], "metadata_sha256": manifest["metadata_sha256"],
                  "backend_lock_sha256": digests["lock_sha256"], "backend_package_sha256": digests["package_sha256"],
                  "runtime": runtime, "online_npm_stdout_sha256": digest(online.stdout),
                  "offline_npm_stdout_sha256": digest(checked.stdout), "offline_recheck": "PASSED",
                  "backend_package_scope": package_metadata["sourceScope"]}
        atomic_json(record, result)
        return {**result, "preparation_record": str(record)}
    except subprocess.TimeoutExpired as error:
        failed = {**json.loads(regular_bytes(record, MAX_RESULT_BYTES, "Verify dependency preparation record")),
                  "status": "FAILED", "failure_stage": "NPM_TIMEOUT",
                  "reason": str(error)[:240], "updated_at_epoch": time.time()}
        atomic_json(record, failed)
        return {**failed, "preparation_record": str(record)}
    except (OSError, ValueError, TypeError) as error:
        failed = {**json.loads(regular_bytes(record, MAX_RESULT_BYTES, "Verify dependency preparation record")),
                  "status": "FAILED", "failure_stage": "DEPENDENCY_PREPARATION",
                  "reason": str(error)[:240], "updated_at_epoch": time.time()}
        atomic_json(record, failed)
        return {**failed, "preparation_record": str(record)}
    except BaseException:
        atomic_json(record, {**json.loads(regular_bytes(record, MAX_RESULT_BYTES, "Verify dependency preparation record")),
                             "status": "UNKNOWN", "updated_at_epoch": time.time()})
        raise
    finally:
        lock.close()


def _resume_receipt(receipt_id: str, run_id: str, *, receipt_root: Path | None = None):
    require(re.fullmatch(r"[a-f0-9]{32}", receipt_id), "Invalid managed receipt ID")
    root = Path.home() / ".local/state/storage-guard/receipts" if receipt_root is None else Path(receipt_root)
    receipt = json.loads(regular_bytes(root / (receipt_id + ".json"), MAX_RESULT_BYTES, "Interrupted dependency receipt"))
    require(receipt.get("schema") == "storage-job-receipt/v1" and receipt.get("id") == receipt_id and
            receipt.get("label") == "omc-feedback-verify-dependencies" and receipt.get("exit_code") == -15 and
            receipt.get("reason") == "command completed" and isinstance(receipt.get("work_dir"), str),
            "Interrupted dependency receipt is not resumable")
    lease = root.parent / "leases" / (receipt_id + ".json")
    require(not lease.exists(), "Interrupted dependency lease is still active")
    work = direct_directory(receipt["work_dir"], "Interrupted dependency work directory")
    require(work.parent.name == "runs" and work.name == "omc-feedback-verify-dependencies-" + receipt_id,
            "Interrupted dependency receipt work identity differs")
    state = direct_directory(work / "artifacts/feedback-scratch" / run_id, "Interrupted dependency stage")
    return receipt, state


def _verify_online_dependency_workspace(root: Path, backend_files: dict[str, bytes], lock_sha256: str):
    prepared = direct_directory(root / "dependency-prepared", "Interrupted online dependency workspace")
    for name in ("package.json", "package-lock.json"):
        require(regular_bytes(prepared / name, MAX_STAGE_BYTES, "Interrupted online " + name) == backend_files[name],
                "Interrupted online dependency input differs")
    for name, raw in backend_files.items():
        if name.startswith("vendor/"):
            require(regular_bytes(prepared / name, MAX_STAGE_BYTES, "Interrupted online vendor") == raw,
                    "Interrupted online dependency vendor differs")
    require(digest(regular_bytes(prepared / "package-lock.json", MAX_STAGE_BYTES, "Interrupted online package lock")) == lock_sha256,
            "Interrupted online dependency lock differs")
    installed = json.loads(regular_bytes(prepared / "node_modules/.package-lock.json", MAX_STAGE_BYTES,
                                         "Interrupted online npm lock"))
    declared = json.loads(backend_files["package-lock.json"]).get("packages")
    packages = installed.get("packages")
    require(installed.get("lockfileVersion") == 3 and isinstance(packages, dict) and packages and
            isinstance(declared, dict) and set(packages) <= set(declared) - {""},
            "Interrupted online npm installation is incomplete")
    for name, value in packages.items():
        require(isinstance(value, dict) and value == declared[name], "Interrupted online npm package differs: " + name)
    return {"installed_package_count": len(packages),
            "installed_package_lock_sha256": digest(encoded(installed))}


def _resume_dependency_lock(cache: Path, run_id: str, binding: dict):
    root = direct_directory(cache, "Managed scratch cache") / "feedback-verify-dependency-preparations"
    record, lock_path = root / (run_id + ".json"), root / (run_id + ".lock")
    require(record.is_file() and not record.is_symlink(), "Verify dependency preparation record is unavailable")
    descriptor = os.open(lock_path, os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    lock = os.fdopen(descriptor, "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        prior = json.loads(regular_bytes(record, MAX_RESULT_BYTES, "Verify dependency preparation record"))
        require({key: prior.get(key) for key in binding} == binding and prior.get("status") == "START_INTENT",
                "Verify dependency preparation is not resumable")
        return lock, record, prior
    except BaseException:
        lock.close()
        raise


def resume_verify_dependencies_offline(hoh_root: Path, run_id: str, node: str, timeout: int, receipt_id: str,
                                       *, fixture: bool = False, receipt_root: Path | None = None) -> dict:
    """Perform one offline-only check after an owner-recorded interrupted online install."""
    require(RUN_ID.fullmatch(run_id) and node == "host:dev-01" and 1 <= timeout <= 1200,
            "Invalid offline dependency resume identity or timeout")
    state = managed_scratch_state()
    cache = direct_directory(Path(os.environ["STORAGE_PROJECT_CACHE"]), "Managed scratch cache")
    require(receipt_root is None or fixture, "Production resumes use the registered receipt directory")
    receipt, old_state = _resume_receipt(receipt_id, run_id, receipt_root=receipt_root)
    project = Path(receipt["work_dir"]).parent.parent
    require(receipt.get("project") == project.name and cache == project / "cache",
            "Interrupted dependency preparation belongs to another managed project")
    manifest = json.loads(regular_bytes(old_state / "stage.json", MAX_RESULT_BYTES, "Interrupted dependency manifest"))
    require(manifest.get("schema") == "omc-feedback-scratch-stage/1" and manifest.get("run_id") == run_id,
            "Interrupted dependency manifest differs")
    worker = direct_directory(hoh_root, "HOH root") / "scripts/feedback-cluster-worker.py"
    require(manifest.get("worker") == str(worker) and manifest.get("worker_sha256") ==
            digest(regular_bytes(worker, 512 * 1024, "HOH feedback worker")), "Interrupted dependency worker differs")
    backend_files, metadata, digests = sealed_verify_backend(old_state, manifest)
    binding = {"schema": DEPENDENCY_SCHEMA, "run_id": run_id, "archive_sha256": manifest["archive_sha256"],
               "metadata_sha256": manifest["metadata_sha256"], "worker_sha256": manifest["worker_sha256"],
               "backend_lock_sha256": digests["lock_sha256"]}
    online = _verify_online_dependency_workspace(old_state, backend_files, digests["lock_sha256"])
    runtime = node_npm_runtime(cache)
    if runtime["status"] != "READY":
        return {"schema": DEPENDENCY_RESULT_SCHEMA, "run_id": run_id, "status": "WAITING_RUNTIME",
                "reason": runtime["reason"], "runtime": runtime}
    lock, record, prior = _resume_dependency_lock(cache, run_id, binding)
    try:
        atomic_json(record, {**prior, "status": "RESUME_START_INTENT", "resume_receipt_id": receipt_id,
                             "online_install": online, "updated_at_epoch": time.time()})
        workspace = dependency_workspace(state / run_id / "dependency-offline-resume", backend_files, digests["lock_sha256"])
        env = npm_environment(cache, state / run_id, Path(runtime["node"]))
        result = subprocess.run([runtime["node"], runtime["npm_cli"], "ci", "--offline", "--ignore-scripts", "--no-audit", "--no-fund"],
                                cwd=workspace, env=env, capture_output=True, timeout=timeout)
        if result.returncode:
            value = {**binding, "status": "FAILED", "failure_stage": "OFFLINE_NPM_CI_RESUME",
                     "returncode": result.returncode, "reason": result.stderr.decode(errors="replace")[-240:],
                     "resume_receipt_id": receipt_id, "online_install": online, "runtime": runtime}
        else:
            value = {**binding, "schema": DEPENDENCY_RESULT_SCHEMA, "status": "SUCCEEDED", "revision": manifest["revision"],
                     "backend_package_sha256": digests["package_sha256"], "runtime": runtime,
                     "resume_receipt_id": receipt_id, "online_install": online,
                     "offline_npm_stdout_sha256": digest(result.stdout), "offline_recheck": "PASSED",
                     "backend_package_scope": metadata["sourceScope"]}
        atomic_json(record, value)
        return {**value, "preparation_record": str(record)}
    except BaseException:
        atomic_json(record, {**binding, "status": "UNKNOWN", "resume_receipt_id": receipt_id,
                             "updated_at_epoch": time.time()})
        raise
    finally:
        lock.close()


def _run_live_campaign(hoh_root: Path, run_id: str, node: str, raw_input: bytes, timeout: int, *,
                       campaign_validator, fixture: bool, expected_worker_sha256: str | None = None,
                       parent_deadline_monotonic: float | None = None, worker_provider=None, clock=time.monotonic,
                       owner_tmpfs=False, owner_bulk_control=False, owner_release: dict | None = None) -> dict:
    """Shared reservation/package/seal/run path; campaign admission stays owner-specific."""
    require(RUN_ID.fullmatch(run_id) and len(raw_input) <= MAX_RESULT_BYTES, "Invalid live scratch request")
    require(not (owner_tmpfs and owner_bulk_control), "Choose owner tmpfs or bulk control placement")
    state = managed_scratch_state()
    placement = owner_tmpfs_placement(state) if owner_tmpfs else (
        {"schema": "omc-feedback-owner-tmpfs-placement/1", "scope": "OWNER_MANAGED_BULK_CONTROL/1",
         "selected_for_timing": False, "environment": [], "disk_bytes": 2 * 1024**3} if owner_bulk_control else None)
    envelope = json.loads(raw_input)
    binding = envelope.get("settlement_binding")
    campaign = envelope.get("campaign")
    require(set(envelope) == ({"schema", "run_id", "campaign"} | ({"settlement_binding"} if binding is not None else set())) and
            envelope.get("schema") == "omc-feedback-scratch-input/1" and envelope.get("run_id") == run_id,
            "Scratch input does not bind the requested run")
    require(isinstance(campaign, dict), "Scratch input has no HOH campaign binding")
    require(campaign.get("run_id") == run_id, "Scratch run ID differs from the HOH campaign")
    require(node == campaign.get("node"), "Scratch node differs from the HOH campaign")
    options = {"variant": "OWNER_TMPFS" if owner_tmpfs else "OWNER_BULK_CONTROL"} if (owner_tmpfs or owner_bulk_control) else {}
    if owner_release is not None:
        require(owner_tmpfs or owner_bulk_control, "Owner release only applies to a placement campaign")
        require(set(owner_release) == {"release_revision", "release_controller_sha256"},
                "Owner release identity fields differ")
        options.update(owner_release)
    controller, rule = campaign_validator(hoh_root, campaign, fixture=fixture, **options)
    cache = Path(os.environ["STORAGE_PROJECT_CACHE"])
    worker = (worker_provider(state, run_id, hoh_root, rule, fixture=fixture) if worker_provider is not None else
              direct_directory(hoh_root, "HOH root") / "scripts" / "feedback-cluster-worker.py")
    if expected_worker_sha256 is not None:
        require(SHA256.fullmatch(expected_worker_sha256) and
                digest(regular_bytes(worker, 512 * 1024, "HOH worker")) == expected_worker_sha256,
                "Registered scratch worker revision changed")
    lock, effect, replay = begin_effect(cache, effect_binding(run_id, raw_input, campaign, worker))
    if replay is not None:
        lock.close()
        return {**replay, "schema": "omc-feedback-scratch-result/1", "status": "SUCCEEDED"}
    if __package__:
        from . import feedback_memory
    else:
        import feedback_memory
    start_memory = feedback_memory.capture(run_id)

    def memory_observation():
        finish_memory = feedback_memory.capture(run_id)
        return {"start": start_memory, "finish": finish_memory,
                "delta": feedback_memory.delta(start_memory, finish_memory)}

    try:
        if parent_deadline_monotonic is not None:
            require(clock() < parent_deadline_monotonic, "Parent deadline elapsed before deadline packaging")
        metadata, _, emit = controller.package("verify")
        manifest = package_stage(state, run_id, metadata, emit, worker)
        require(expected_worker_sha256 is None or manifest["worker_sha256"] == expected_worker_sha256,
                "Registered scratch worker changed before sealing")
        require(manifest["archive_sha256"] == rule["archive"], "HOH package differs from the issued campaign")
        request = {"archive_sha256": manifest["archive_sha256"], "revision": manifest["revision"], "key": run_id,
                   "task": "feedback-browser", "memory_bytes": 3 * 1024**3, "timeout_seconds": rule["seconds"] // rule["attempts"],
                   "policy_sha256": digest(encoded({"stage": manifest["archive_sha256"]})),
                   "runner_sha256": digest(regular_bytes(Path(__file__), MAX_RESULT_BYTES, "Scratch adapter"))}
        request["input_sha256"] = digest(raw_input)
        if binding is not None:
            request["settlement_binding"] = binding
        source = state / run_id / "live-request.json"
        write_once(source, encoded(request), "Live scratch request")
        seal_request(state, run_id, source, input_raw=raw_input)
        value = run_stage(state, run_id, node=node, timeout=timeout,
                          parent_deadline_monotonic=parent_deadline_monotonic,
                          owner_tmpfs=placement if owner_tmpfs else None, placement=placement)
        value["memory_observation"] = memory_observation()
        atomic_json(effect, {**value, **effect_binding(run_id, raw_input, campaign, worker), "updated_at_epoch": time.time()})
        return value
    except BaseException:
        atomic_json(effect, {**effect_binding(run_id, raw_input, campaign, worker), "status": "UNKNOWN",
                             "updated_at_epoch": time.time(), "memory_observation": memory_observation()})
        raise
    finally:
        lock.close()


def run_live(hoh_root: Path, run_id: str, node: str, raw_input: bytes, timeout: int, *,
             fixture: bool = False, expected_worker_sha256: str | None = None) -> dict:
    """One reservation owns package, seal, runtime preflight, worker and collection."""
    return _run_live_campaign(hoh_root, run_id, node, raw_input, timeout, campaign_validator=campaign_binding,
                              fixture=fixture, expected_worker_sha256=expected_worker_sha256)


def deadline_parent_monotonic(entry_monotonic: float, timeout: int) -> tuple[float, bool]:
    """Return the one same-host parent deadline, never allowing an extension."""
    require(math.isfinite(entry_monotonic) and timeout == 1200, "Invalid deadline adapter entry")
    local_cap = entry_monotonic + timeout
    supplied = os.environ.get("OMC_FEEDBACK_PARENT_DEADLINE_MONOTONIC")
    if supplied is None:
        return local_cap, False
    try:
        deadline = float(supplied)
    except ValueError as error:
        raise ValueError("Parent deadline must be monotonic seconds") from error
    require(math.isfinite(deadline) and deadline <= local_cap,
            "Parent deadline cannot extend the fixed adapter cap")
    return deadline, True


def run_live_dev01_offline_deadline(hoh_root: Path, run_id: str, raw_input: bytes, *, fixture: bool = False,
                                    clock=time.monotonic, owner_tmpfs=False, owner_bulk_control=False,
                                    release_revision: str | None = None,
                                    release_controller_sha256: str | None = None) -> dict:
    """Run only the separately-issued fixed dev-01 offline deadline candidate."""
    entry = clock()
    deadline, externally_started = deadline_parent_monotonic(entry, 1200)
    require(not (owner_tmpfs and owner_bulk_control), "Choose owner tmpfs or bulk control placement")
    placement_mode = owner_tmpfs or owner_bulk_control
    release = None
    if release_revision is not None or release_controller_sha256 is not None:
        require(placement_mode and release_revision is not None and release_controller_sha256 is not None,
                "Owner release requires a complete placement campaign identity")
        release = {"release_revision": release_revision, "release_controller_sha256": release_controller_sha256}
    value = _run_live_campaign(hoh_root, run_id, "host:dev-01", raw_input, 1200,
                                campaign_validator=owner_tmpfs_campaign_binding if placement_mode else deadline_campaign_binding, fixture=fixture,
                                expected_worker_sha256=DEV01_OFFLINE_DEADLINE_WORKER_SHA256,
                                parent_deadline_monotonic=deadline, owner_tmpfs=owner_tmpfs, owner_bulk_control=owner_bulk_control,
                                worker_provider=deadline_worker_from_revision, clock=clock, owner_release=release)
    value["deadline_adapter"] = {"mode": "DEV01_OFFLINE_VERIFY_PARENT_DEADLINE/1",
                                 "external_parent_deadline": externally_started}
    return value


def prepare_runtime_live(hoh_root: Path, run_id: str, node: str, timeout: int = 1200, *, fixture: bool = False) -> dict:
    """Populate only the project cache with HOH's pinned prepare package.

    The caller must already be inside a managed scratch lease. This does not
    issue a HOH verify campaign or consume its verify ID.
    """
    require(RUN_ID.fullmatch(run_id) and node == "host:dev-01" and 1 <= timeout <= 1200,
            "Invalid runtime preparation identity or timeout")
    state = managed_scratch_state()
    controller, _ = load_controller(hoh_root, fixture=fixture)
    cache = Path(os.environ["STORAGE_PROJECT_CACHE"])
    worker = direct_directory(hoh_root, "HOH root") / "scripts" / "feedback-cluster-worker.py"
    metadata, _, emit = controller.package("prepare")
    manifest = package_prepare_stage(state, run_id, metadata, emit, worker)
    lock, record, replay = begin_prepare(cache, run_id, manifest)
    if replay is not None:
        lock.close()
        return replay
    try:
        seal_prepare_request(state, run_id, manifest)
        value = run_prepare_stage(state, run_id, node=node, timeout=timeout)
        atomic_json(record, {**value, "schema": PREPARE_SCHEMA, "metadata_sha256": manifest["metadata_sha256"],
                             "updated_at_epoch": time.time()})
        return {**value, "preparation_record": str(record)}
    except BaseException:
        atomic_json(record, {**json.loads(regular_bytes(record, MAX_RESULT_BYTES, "Runtime preparation record")),
                             "status": "UNKNOWN", "updated_at_epoch": time.time()})
        raise
    finally:
        lock.close()


def check_runtime_live(run_id: str) -> dict:
    """Exercise the HOH browser and Korean font in the current lease, without fetching dependencies."""
    require(RUN_ID.fullmatch(run_id), "Invalid runtime check ID")
    state = managed_scratch_state()
    controller, _ = load_controller(DEFAULT_HOH_ROOT)
    metadata, _, emit = controller.package("prepare")
    worker = DEFAULT_HOH_ROOT / "scripts" / "feedback-cluster-worker.py"
    manifest = package_prepare_stage(state, run_id, metadata, emit, worker)
    seal_prepare_request(state, run_id, manifest)
    return run_prepare_stage(state, run_id, node="host:dev-01", timeout=180, offline=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", type=Path)
    sub = parser.add_subparsers(dest="command", required=True)
    package = sub.add_parser("package"); package.add_argument("--hoh-root", type=Path, required=True); package.add_argument("--id", required=True)
    seal = sub.add_parser("seal-request"); seal.add_argument("--id", required=True); seal.add_argument("--request", type=Path, required=True)
    live = sub.add_parser("run-live"); live.add_argument("--id"); live.add_argument("--id-from-input", action="store_true")
    live.add_argument("--node", required=True); live.add_argument("--timeout", type=int, default=1200)
    live.add_argument("--worker-sha256", help="Require the registered HOH worker bytes before starting")
    deadline_live = sub.add_parser("run-live-dev01-offline-deadline",
                                   help="Run only HOH's separately-issued fixed dev-01 offline deadline candidate")
    deadline_live.add_argument("--id")
    deadline_live.add_argument("--id-from-input", action="store_true")
    deadline_live.add_argument("--owner-tmpfs", action="store_true")
    deadline_live.add_argument("--owner-bulk-control", action="store_true")
    deadline_live.add_argument("--owner-controller-root", type=Path)
    deadline_live.add_argument("--owner-controller-revision")
    deadline_live.add_argument("--owner-controller-sha256")
    prepare = sub.add_parser("prepare-runtime", help="Prepare HOH's pinned runtime in the current managed scratch lease")
    prepare.add_argument("--id", required=True); prepare.add_argument("--node", default="host:dev-01"); prepare.add_argument("--timeout", type=int, default=1200)
    dependencies = sub.add_parser("prepare-dependencies", help="Populate and offline-check backend npm cache from sealed HOH verify bytes")
    dependencies.add_argument("--id", required=True); dependencies.add_argument("--node", default="host:dev-01"); dependencies.add_argument("--timeout", type=int, default=1200)
    dependencies.add_argument("--offline-only", action="store_true")
    dependencies.add_argument("--resume-receipt")
    sub.add_parser("runtime-preflight")
    inventory = sub.add_parser("runtime-inventory", help="Inspect the HOH offline worker cache without executing it")
    check = sub.add_parser("check-runtime", help="Run the HOH browser canary offline inside a dev-01 scratch lease")
    check.add_argument("--id", required=True)
    inventory.add_argument("--cache", required=True, type=Path)
    args = parser.parse_args(argv)
    if args.command == "package":
        require(args.state is not None, "Package requires an explicit staging state")
        state = direct_directory(args.state, "Adapter state")
        controller, _ = load_controller(args.hoh_root)
        metadata, _, emit = controller.package("verify")
        value = package_stage(state, args.id, metadata, emit, direct_directory(args.hoh_root, "HOH root") / "scripts" / "feedback-cluster-worker.py")
    elif args.command == "seal-request":
        require(args.state is not None, "Request sealing requires an explicit staging state")
        state = direct_directory(args.state, "Adapter state")
        value = seal_request(state, args.id, args.request)
    elif args.command == "run-live":
        raw_input = sys.stdin.buffer.read(MAX_RESULT_BYTES + 1)
        require(len(raw_input) <= MAX_RESULT_BYTES, "Live scratch input exceeds bound")
        if args.id_from_input:
            require(args.id is None, "Choose --id or --id-from-input")
            envelope = json.loads(raw_input)
            require(isinstance(envelope, dict) and isinstance(envelope.get("run_id"), str), "Input has no run ID")
            args.id = envelope["run_id"]
        require(not args.id_from_input or RUN_ID.fullmatch(args.id), "Input run ID is invalid")
        require(args.id is not None and RUN_ID.fullmatch(args.id) and isinstance(args.node, str) and args.node.startswith("host:") and 1 <= args.timeout <= 1200,
                "Invalid scratch run identity or timeout")
        require(args.state is None, "Live scratch state is assigned by the managed reservation")
        options = {"expected_worker_sha256": args.worker_sha256} if args.worker_sha256 else {}
        value = run_live(DEFAULT_HOH_ROOT, args.id, args.node, raw_input, args.timeout, **options)
    elif args.command == "run-live-dev01-offline-deadline":
        raw_input = sys.stdin.buffer.read(MAX_RESULT_BYTES + 1)
        require(len(raw_input) <= MAX_RESULT_BYTES and args.state is None, "Deadline live input or state is invalid")
        if args.id_from_input:
            require(args.id is None, "Choose --id or --id-from-input")
            envelope = json.loads(raw_input)
            require(isinstance(envelope, dict) and isinstance(envelope.get("run_id"), str), "Input has no run ID")
            args.id = envelope["run_id"]
        require(not args.id_from_input or RUN_ID.fullmatch(args.id), "Input run ID is invalid")
        require(args.id is not None and RUN_ID.fullmatch(args.id), "Invalid deadline scratch run identity")
        owner_root = args.owner_controller_root or DEFAULT_HOH_ROOT
        value = run_live_dev01_offline_deadline(owner_root, args.id, raw_input,
                                                 owner_tmpfs=args.owner_tmpfs,
                                                 owner_bulk_control=args.owner_bulk_control,
                                                 release_revision=args.owner_controller_revision,
                                                 release_controller_sha256=args.owner_controller_sha256)
    elif args.command == "prepare-runtime":
        require(args.state is None, "Runtime preparation state is assigned by the managed reservation")
        value = prepare_runtime_live(DEFAULT_HOH_ROOT, args.id, args.node, args.timeout)
    elif args.command == "prepare-dependencies":
        require(args.state is None, "Verify dependency preparation state is assigned by the managed reservation")
        if args.offline_only:
            require(args.resume_receipt is not None, "Offline dependency resume requires the original managed receipt")
            value = resume_verify_dependencies_offline(DEFAULT_HOH_ROOT, args.id, args.node, args.timeout, args.resume_receipt)
        else:
            require(args.resume_receipt is None, "Resume receipt requires --offline-only")
            value = prepare_verify_dependencies_live(DEFAULT_HOH_ROOT, args.id, args.node, args.timeout)
    elif args.command == "check-runtime":
        require(args.state is None, "Runtime check requires the owner's scratch state")
        value = check_runtime_live(args.id)
    elif args.command == "runtime-inventory":
        value = runtime_inventory(args.cache)
    else:
        state = managed_scratch_state()
        if args.state is not None:
            require(direct_directory(args.state, "Adapter state") == state, "Runtime preflight state differs")
        value = runtime_preflight(Path(os.environ["STORAGE_PROJECT_CACHE"]))
    print(json.dumps(value, ensure_ascii=False, sort_keys=True))
    return 0 if value.get("status", "READY") not in {"FAILED", "UNKNOWN", "WAITING_RUNTIME", "WAITING_CAMPAIGN"} else 2


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, ValueError, subprocess.SubprocessError, json.JSONDecodeError) as error:
        print(json.dumps({"status": "REJECTED", "reason": str(error)[:240]}, ensure_ascii=False))
        raise SystemExit(2)
