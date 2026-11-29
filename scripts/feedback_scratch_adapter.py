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
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time


MAX_STAGE_BYTES = 64 * 1024**2
MAX_STAGE_MEMBERS = 2_000
MAX_RESULT_BYTES = 256 * 1024
MAX_ARTIFACT_BYTES = 8 * 1024**2
MAX_RUNTIME_BYTES = 2 * 1024**3
SHARED_NODE_SHA256 = "7fde7b8afa198da66257f42ee2001d874c7355631e6d1579a5fb5ef1f246df4c"
ROOT = Path(__file__).resolve().parents[1]
DEFAULT_HOH_ROOT = ROOT.parent / "HOH"
RUN_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}\Z")
SHA256 = re.compile(r"[a-f0-9]{64}\Z")
ARTIFACT_NAME = re.compile(r"feedback-[a-z-]+\.(json|png|zip)\Z")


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


def load_controller(hoh_root: Path = DEFAULT_HOH_ROOT, *, fixture: bool = False):
    hoh_root = direct_directory(hoh_root, "HOH root")
    if not fixture:
        require(hoh_root == DEFAULT_HOH_ROOT.resolve(), "Feedback owner root is not the registered HOH checkout")
    path = hoh_root / "scripts" / "feedback-cluster.py"
    raw = regular_bytes(path, 512 * 1024, "HOH feedback controller")
    spec = importlib.util.spec_from_file_location("omc_feedback_controller", path)
    require(spec is not None and spec.loader is not None, "HOH feedback controller is not importable")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    require(Path(module.__file__).resolve() == path.resolve(), "HOH feedback controller source changed")
    return module, digest(raw)


def campaign_binding(hoh_root: Path, campaign: dict, *, fixture: bool = False) -> tuple[object, dict]:
    """Accept only an exact entry already issued by HOH's parent attempt ledger."""
    controller, _ = load_controller(hoh_root, fixture=fixture)
    require(isinstance(campaign, dict) and set(campaign) == {"schema", "budget", "run_id", "archive_sha256", "node",
            "memory_bytes", "timeout_seconds"} and campaign.get("schema") == "hoh-feedback-scratch-campaign/1",
            "Invalid HOH scratch campaign")
    rule = controller.BUDGETS.get(campaign["budget"])
    require(rule is not None and campaign["budget"] == "d01-scratch-memory-20261126" and
            (rule["attempts"], rule["seconds"], rule["perNode"], rule["node"]) == (2, 2400, 2, "dev-01") and
            len(rule["runIds"]) == 2 and len(set(rule["runIds"])) == 2 and
            campaign["run_id"] in rule["runIds"] and campaign["archive_sha256"] == rule["archive"] and
            campaign["node"] == "host:dev-01" and campaign["memory_bytes"] == 3 * 1024**3 and
            campaign["timeout_seconds"] == 1200, "Scratch campaign differs from the fixed HOH budget")
    state = Path(controller.AREA) / "remote" / rule["file"]
    value = json.loads(regular_bytes(state, MAX_RESULT_BYTES, "HOH scratch campaign ledger"))
    require(value.get("schema") == "hoh-feedback-execution/1" and value.get("maxVerifyAttempts") == 2 and
            value.get("maxVerifySeconds") == 2400 and value.get("maxAttemptsPerNode") == 2 and
            value.get("archiveSha256") == rule["archive"] and value.get("fixedNode") == rule["node"] and
            value.get("fixedRunIds") == rule["runIds"], "HOH scratch campaign ledger differs")
    attempts = value.get("verifyAttempts")
    require(isinstance(attempts, list) and len(attempts) <= rule["attempts"], "Scratch campaign attempt count differs")
    issued = set()
    for row in attempts:
        require(isinstance(row, dict) and row.get("runId") in rule["runIds"] and row["runId"] not in issued and
                row.get("archiveSha256") == rule["archive"] and row.get("node") == rule["node"] and
                row.get("timeoutSeconds") == campaign["timeout_seconds"], "Invalid or duplicate scratch campaign attempt")
        issued.add(row["runId"])
    require(campaign["run_id"] in issued, "HOH scratch campaign is not issued")
    return controller, rule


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


def run_stage(state: Path, run_id: str, *, node: str, timeout: int = 1200, managed: bool = True,
              attempt_id: str | None = None) -> dict:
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
    verifier_started = time.time()
    result = subprocess.run([sys.executable, str(worker)], cwd=workspace, env={**os.environ, **environment},
                            capture_output=True, timeout=timeout + 30)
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
    return {"schema": "omc-feedback-scratch-result/1", "run_id": run_id, "returncode": result.returncode,
            "status": "SUCCEEDED" if verified else "FAILED",
            "task_result_sha256": digest(encoded(task)), "artifacts": artifacts,
            "stdout_sha256": digest(result.stdout), "stderr_sha256": digest(result.stderr),
            "async_phase_evidence": evidence, "async_phase_audit": audit}


def run_live(hoh_root: Path, run_id: str, node: str, raw_input: bytes, timeout: int, *, fixture: bool = False) -> dict:
    """One reservation owns package, seal, runtime preflight, worker and collection."""
    require(RUN_ID.fullmatch(run_id) and len(raw_input) <= MAX_RESULT_BYTES, "Invalid live scratch request")
    state = managed_scratch_state()
    envelope = json.loads(raw_input)
    binding = envelope.get("settlement_binding")
    campaign = envelope.get("campaign")
    require(set(envelope) == ({"schema", "run_id", "campaign"} | ({"settlement_binding"} if binding is not None else set())) and
            envelope.get("schema") == "omc-feedback-scratch-input/1" and envelope.get("run_id") == run_id,
            "Scratch input does not bind the requested run")
    require(isinstance(campaign, dict), "Scratch input has no HOH campaign binding")
    require(node == campaign.get("node"), "Scratch node differs from the HOH campaign")
    controller, rule = campaign_binding(hoh_root, campaign, fixture=fixture)
    cache = Path(os.environ["STORAGE_PROJECT_CACHE"])
    worker = direct_directory(hoh_root, "HOH root") / "scripts" / "feedback-cluster-worker.py"
    lock, effect, replay = begin_effect(cache, effect_binding(run_id, raw_input, campaign, worker))
    if replay is not None:
        lock.close()
        return {**replay, "schema": "omc-feedback-scratch-result/1", "status": "SUCCEEDED"}
    metadata, _, emit = controller.package("verify")
    try:
        manifest = package_stage(state, run_id, metadata, emit, worker)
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
        value = run_stage(state, run_id, node=node, timeout=timeout)
        atomic_json(effect, {**value, **effect_binding(run_id, raw_input, campaign, worker), "updated_at_epoch": time.time()})
        return value
    except BaseException:
        atomic_json(effect, {**effect_binding(run_id, raw_input, campaign, worker), "status": "UNKNOWN",
                             "updated_at_epoch": time.time()})
        raise
    finally:
        lock.close()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", type=Path)
    sub = parser.add_subparsers(dest="command", required=True)
    package = sub.add_parser("package"); package.add_argument("--hoh-root", type=Path, required=True); package.add_argument("--id", required=True)
    seal = sub.add_parser("seal-request"); seal.add_argument("--id", required=True); seal.add_argument("--request", type=Path, required=True)
    live = sub.add_parser("run-live"); live.add_argument("--id", required=True); live.add_argument("--node", required=True); live.add_argument("--timeout", type=int, default=1200)
    sub.add_parser("runtime-preflight")
    inventory = sub.add_parser("runtime-inventory", help="Inspect the HOH offline worker cache without executing it")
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
        require(RUN_ID.fullmatch(args.id) and isinstance(args.node, str) and args.node.startswith("host:") and 1 <= args.timeout <= 1200,
                "Invalid scratch run identity or timeout")
        require(args.state is None, "Live scratch state is assigned by the managed reservation")
        value = run_live(DEFAULT_HOH_ROOT, args.id, args.node, sys.stdin.buffer.read(MAX_RESULT_BYTES + 1), args.timeout)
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
