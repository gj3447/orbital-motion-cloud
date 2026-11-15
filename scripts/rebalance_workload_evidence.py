#!/usr/bin/env python3
"""Validate completed registered CPU corpus work as OMC evidence.

This is deliberately an evidence importer.  A completed Dashboard job proves
only its own bounded execution and released reservation; it neither grants a
planner budget nor changes a placement, USL graph, or HSWM read-set.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import stat

try:
    from .placement import Refused, canonical, digest, require
except ImportError:
    from placement import Refused, canonical, digest, require


MAX_BUNDLE_BYTES = 4 * 1024 * 1024
MAX_DOCUMENTS = 128
HEX = re.compile(r"[0-9a-f]{64}")
TEMPLATE = "research-corpus-audit/v1"
REMOTE_TEMPLATE = "dgx-research-corpus-audit/v1"


def _sha(value):
    require(isinstance(value, str) and HEX.fullmatch(value) is not None, "Expected SHA-256 hex")
    return value


def _integer(value, name, maximum=2**63 - 1):
    require(type(value) is int and 0 <= value <= maximum, "Invalid " + name)
    return value


def _regular_bytes(path, maximum, label, *, confined_to=None):
    """Read one existing regular non-symlink file with a size bound."""
    path = Path(path)
    require(path.is_absolute(), label + " path must be absolute")
    if confined_to is not None:
        root = Path(confined_to).resolve()
        try:
            require(path.resolve().is_relative_to(root), label + " escapes owner root")
        except AttributeError:  # pragma: no cover - Python 3.9 compatibility
            require(root == path.resolve() or root in path.resolve().parents, label + " escapes owner root")
    for item in (path, *path.parents):
        require(not item.is_symlink(), label + " must not use a symlink")
        if item.parent == item:
            break
    before_path = os.stat(path, follow_symlinks=False)
    require(stat.S_ISREG(before_path.st_mode), label + " must be a regular file")
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        info = os.fstat(descriptor)
        require(stat.S_ISREG(info.st_mode) and 0 <= info.st_size <= maximum, label + " must be a bounded regular file")
        chunks = []
        remaining = info.st_size
        while remaining:
            piece = os.read(descriptor, min(1024 * 1024, remaining))
            require(piece, label + " changed while reading")
            chunks.append(piece)
            remaining -= len(piece)
        require(not os.read(descriptor, 1), label + " changed while reading")
        after = os.fstat(descriptor)
        after_path = os.stat(path, follow_symlinks=False)
        require((info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns) ==
                (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns, after.st_ctime_ns) ==
                (after_path.st_dev, after_path.st_ino, after_path.st_size, after_path.st_mtime_ns, after_path.st_ctime_ns),
                label + " changed while reading")
        return b"".join(chunks)
    finally:
        os.close(descriptor)


def _expected_worker_result(expected):
    """Validate the exact result ABI of the already-registered owner worker."""
    worker = expected
    require(isinstance(worker, dict) and worker.get("schema") == "research-corpus-audit/1",
            "Expected result does not match registered worker schema")
    require(set(worker) == {"schema", "documents_verified", "unique_source_digests", "characters", "text_bytes", "coverage_sha256", "scope"},
            "Unexpected worker-result fields")
    for field in ("documents_verified", "unique_source_digests", "characters", "text_bytes"):
        _integer(worker.get(field), "expected worker " + field)
    require(0 < worker["documents_verified"] <= MAX_DOCUMENTS, "Expected document count out of bound")
    _sha(worker.get("coverage_sha256"))
    require(worker.get("scope") == "Pinned source byte integrity and corpus coverage, not semantic truth",
            "Unexpected worker result scope")
    raw = canonical(worker) + b"\n"
    require(len(raw) <= 65536, "Expected artifact exceeds bound")
    return worker, {"sha256": hashlib.sha256(raw).hexdigest(), "size_bytes": len(raw)}


def _validate_documents(input_bytes, sources):
    require(isinstance(sources, list) and 0 < len(sources) <= MAX_DOCUMENTS, "Invalid source document list")
    by_uid = {}
    for source in sources:
        require(isinstance(source, dict) and set(source) == {"uid", "source_uri", "sha256", "size_bytes"},
                "Invalid source document")
        uid, uri = source.get("uid"), source.get("source_uri")
        require(isinstance(uid, str) and uid and isinstance(uri, str) and uri, "Missing source document identity")
        require(uid not in by_uid, "Duplicate source document UID")
        _sha(source.get("sha256")); _integer(source.get("size_bytes"), "source size")
        by_uid[uid] = source
    records = []
    for raw in input_bytes.splitlines(keepends=True):
        require(raw.endswith(b"\n"), "Corpus record requires newline")
        try:
            record = json.loads(raw)
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            raise Refused("Invalid corpus JSONL") from error
        require(isinstance(record, dict) and set(record) == {"uid", "source_uri", "text", "sha256"}, "Invalid corpus record")
        uid = record.get("uid")
        require(isinstance(uid, str) and uid in by_uid and uid not in {r["uid"] for r in records}, "Unknown/duplicate corpus source")
        text = record.get("text")
        require(isinstance(text, str), "Corpus text required")
        encoded = text.encode("utf-8")
        source = by_uid[uid]
        require(record.get("source_uri") == source["source_uri"] and record.get("sha256") == source["sha256"] and
                len(encoded) == source["size_bytes"] and hashlib.sha256(encoded).hexdigest() == source["sha256"],
                "Corpus source pin mismatch")
        records.append(record)
    require(len(records) == len(by_uid), "Corpus/source-document coverage mismatch")
    return records


def validate_bundle(bundle, *, input_path=None):
    """Validate a declaration against its original or explicitly received bytes.

    A received path changes only where bytes are read. All original metadata,
    content pins, source coverage and the declaration digest are still checked.
    """
    require(isinstance(bundle, dict) and bundle.get("schema") == "omc-rebalance-workload-bundle/1", "Unknown workload bundle")
    require(set(bundle) == {"schema", "workload_uid", "template", "data_mode", "input", "semantic_context",
                            "semantic_context_digest", "expected_result", "source_documents", "bundle_digest"},
            "Unexpected workload bundle fields")
    require(len(json.dumps(bundle, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()) <= MAX_BUNDLE_BYTES,
            "Workload bundle exceeds bound")
    require(isinstance(bundle["workload_uid"], str) and bundle["workload_uid"], "Workload UID required")
    require((bundle["template"] == TEMPLATE and bundle["data_mode"] in {"stream", "local"}) or
            (bundle["template"] == REMOTE_TEMPLATE and bundle["data_mode"] == "inline"), "Unregistered workload template/mode")
    source = bundle["input"]
    require(isinstance(source, dict) and set(source) == {"path", "sha256", "size_bytes"}, "Invalid input pin")
    require(isinstance(source.get("path"), str), "Input path required")
    require(Path(source['path']).is_absolute(), 'Input path must be absolute')
    _sha(source.get("sha256")); _integer(source.get("size_bytes"), "input size", MAX_BUNDLE_BYTES)
    require(source["size_bytes"] > 0, "Empty input")
    if bundle["template"] == REMOTE_TEMPLATE:
        require(source["size_bytes"] <= 1 << 20, "Remote corpus exceeds 1 MiB")
    raw = _regular_bytes(source["path"] if input_path is None else input_path, MAX_BUNDLE_BYTES, "Input")
    require(len(raw) == source["size_bytes"] and hashlib.sha256(raw).hexdigest() == source["sha256"], "Input pin mismatch")
    records = _validate_documents(raw, bundle["source_documents"])
    coverage = hashlib.sha256()
    for record in records:
        coverage.update(canonical([record['uid'], record['source_uri'], record['sha256']]) + b'\n')
    expected, _ = _expected_worker_result(bundle["expected_result"])
    require(expected['documents_verified'] == len(records) and
            expected['unique_source_digests'] == len({r['sha256'] for r in records}) and
            expected['characters'] == sum(len(r['text']) for r in records) and
            expected['text_bytes'] == sum(len(r['text'].encode('utf-8')) for r in records) and
            expected['coverage_sha256'] == coverage.hexdigest(), 'Expected corpus coverage differs from pinned input')
    context = bundle["semantic_context"]
    require(isinstance(context, dict) and set(context) == {'usl_graph', 'hswm_read_set'} and
            context.get("usl_graph", {}).get("schema") == "usl-resource-graph/v1", "Native semantic context required")
    require(bundle["semantic_context_digest"] == digest(context), "Semantic context digest mismatch")
    _expected_worker_result(bundle["expected_result"])
    require(bundle["bundle_digest"] == digest({key: value for key, value in bundle.items() if key != "bundle_digest"}),
            "Workload bundle digest mismatch")
    return bundle


def _owner_policy(owner_root):
    policy_path = Path(owner_root) / "graph/resource-policy.json"
    raw = _regular_bytes(policy_path, MAX_BUNDLE_BYTES, "Owner policy", confined_to=owner_root)
    try:
        policy = json.loads(raw)
    except json.JSONDecodeError as error:
        raise Refused("Owner policy JSON invalid") from error
    raw_digest = hashlib.sha256(json.dumps(policy, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()
    return policy, raw_digest


def _allocation_evidence(allocation, owner_root, runner_boot):
    require(isinstance(allocation, dict) and allocation.get("schema") == "resource-plan/1" and allocation.get("eligible") is True,
            "Missing verified owner allocation")
    require(allocation.get("host_uid") == "host:dev-01", "Unexpected CPU workload host")
    domains = allocation.get("domains")
    require(isinstance(domains, list) and 3 <= len(domains) <= 32, "Incomplete memory-domain evidence")
    required = {("resource:memory:host:dev-01", "host:dev-01", "os-visible-memory"),
                ("resource:memory:host:pve", "host:pve", "physical-memory"),
                ("resource:cgroup:host:dev-01", "host:dev-01", "cgroup-memory")}
    actual, uids = set(), set()
    for domain in domains:
        require(isinstance(domain, dict), "Malformed memory domain")
        item = (domain.get("uid"), domain.get("host_uid"), domain.get("kind"))
        require(isinstance(item[0], str) and item[0] and item[0] not in uids, "Duplicate/invalid memory domain UID")
        uids.add(item[0])
        actual.add(item)
        for field in ("requested_memory_bytes", "reserved_bytes", "protected_bytes", "headroom_bytes"):
            _integer(domain.get(field), "domain " + field)
        require(domain["requested_memory_bytes"] <= domain["headroom_bytes"] - domain["protected_bytes"] - domain["reserved_bytes"],
                "Domain headroom does not cover recorded debit")
    require(required <= actual, "Physical/OS/cgroup domain evidence mismatch")
    require(allocation.get("allocation_scope") == "Registered personal CPU template only", "Unexpected allocation scope")
    observation_uri = allocation.get("observation_uri")
    observation_hash = allocation.get("observation_file_sha256")
    _sha(observation_hash)
    raw = _regular_bytes(observation_uri, MAX_BUNDLE_BYTES, "Allocation observation",
                         confined_to=Path(owner_root) / '.cache/resource-broker/observations')
    require(hashlib.sha256(raw).hexdigest() == observation_hash, "Allocation observation pin mismatch")
    try:
        observation = json.loads(raw)
    except json.JSONDecodeError as error:
        raise Refused("Allocation observation JSON invalid") from error
    expected_uid = 'resource-observation:' + hashlib.sha256(canonical(observation)).hexdigest()
    require(allocation.get('observation_uid') == expected_uid, 'Allocation observation identity mismatch')
    hosts = {row.get("host_uid"): row.get("observation", {}) for row in observation.get("hosts", []) if isinstance(row, dict)}
    require("host:dev-01" in hosts and "host:pve" in hosts, "Allocation observation lacks dev/PVE")
    require(hosts["host:dev-01"].get("boot_id") == runner_boot, "Run/observation boot mismatch")
    parents = observation.get("parent_constraints")
    require(isinstance(parents, list) and sum(isinstance(row, dict) and row.get("target_host_uid") == "host:dev-01" and
            row.get("owner_host_uid") == "host:pve" and row.get("target_id") == "307" and
            isinstance(row.get("source"), dict) and row["source"].get("cgroup_path") == "/lxc/307" and
            row['source'].get('owner_boot_id') == hosts['host:pve'].get('boot_id') and
            bool(row['source'].get('owner_boot_id')) for row in parents) == 1,
            "Allocation observation lacks CT307 parent constraint")
    require(isinstance(allocation.get("observed_at"), str) and allocation.get("observed_at") == observation.get("collected_at"),
            "Allocation observation time mismatch")
    return {"allocation_uid": allocation.get("uid"), "host_uid": allocation["host_uid"],
            "profile_uid": allocation.get("profile_uid"), "domains": domains,
            "observation_uid": allocation.get("observation_uid"), "observed_at": allocation.get("observed_at")}


def consume(bundle, job, owner_root):
    """Import one terminal Dashboard corpus run as evidence, never as a lease."""
    validate_bundle(bundle)
    if bundle["template"] == REMOTE_TEMPLATE:
        try:
            from .rebalance_remote_corpus_evidence import consume as consume_remote
        except ImportError:
            from rebalance_remote_corpus_evidence import consume as consume_remote
        return consume_remote(bundle, job, owner_root)
    root = Path(owner_root)
    require(root.is_absolute() and root.is_dir() and not root.is_symlink(), "Direct owner root required")
    require(isinstance(job, dict) and job.get("state") == "SUCCEEDED" and job.get("reservation_active") is False,
            "Owner job is not released terminal success")
    for key in ("job_id", "run_id", "reservation_id"):
        require(isinstance(job.get(key), str) and job[key], "Missing owner " + key)
    policy, policy_digest = _owner_policy(root)
    require(job.get("policy_sha256") == policy_digest and TEMPLATE in policy.get("templates", []), "Owner policy pin mismatch")
    spec, runner = job.get("spec"), job.get("runner")
    require(isinstance(spec, dict) and isinstance(runner, dict), "Missing owner spec/run")
    require(spec.get("template") == TEMPLATE and spec.get("data_mode") == bundle["data_mode"], "Owner template/mode mismatch")
    require(spec.get("input") == bundle["input"], "Owner input pin mismatch")
    modules = spec.get("module_sha256")
    expected_modules = {"resource_workloads.py"} if bundle["data_mode"] == "stream" else {
        "resource_workloads.py", "resource_staging.py", "shared_storage.py", "fleet.py", "fleet_probe.py"}
    require(isinstance(modules, dict) and set(modules) == expected_modules, "Unexpected owner module pin")
    _sha(spec.get("code_sha256"))
    for name, value in modules.items():
        _sha(value)
        require(hashlib.sha256(_regular_bytes(root / "scripts" / name, MAX_BUNDLE_BYTES, "Owner module", confined_to=root)).hexdigest() == value,
                "Owner module bytes changed")
    require(hashlib.sha256(_regular_bytes(root / "scripts/resource_runner.py", MAX_BUNDLE_BYTES, "Owner runner", confined_to=root)).hexdigest() == spec["code_sha256"],
            "Owner runner bytes changed")
    require(spec.get("limits") == policy.get("limits"), "Owner policy limits mismatch")
    spec_hash = hashlib.sha256(json.dumps(spec, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
    require(runner.get('spec_sha256') == spec_hash, 'Owner spec hash mismatch')
    require(runner.get("run_id") == job["run_id"] and runner.get("spec") == spec and runner.get("status") == "SUCCEEDED" and
            runner.get("termination_confirmed") is True and runner.get("execution_confirmed") is True, "Owner run identity/termination mismatch")
    require(isinstance(runner.get("boot_id"), str) and runner["boot_id"], "Owner run boot required")
    expected_spec_sha = hashlib.sha256(json.dumps(spec, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    require(runner.get("spec_sha256") == expected_spec_sha, "Owner run spec digest mismatch")
    receipt = runner.get("receipt")
    require(isinstance(receipt, dict) and receipt.get("run_id") == job["run_id"] and receipt.get("code_sha256") == spec["code_sha256"] and
            receipt.get("spec_sha256") == runner.get("spec_sha256") and receipt.get("input") == bundle["input"] and
            receipt.get("sha256") == bundle["input"]["sha256"] and receipt.get("size_bytes") == bundle["input"]["size_bytes"] and
            receipt.get("limits_verified") is True and receipt.get("outcome") == "SUCCEEDED", "Owner receipt pin mismatch")
    require(receipt.get("module_sha256") == modules and receipt.get("invocation_id") == runner.get("invocation_id") and
            bool(runner.get('invocation_id')) and receipt.get('boot_id') == runner['boot_id'], "Owner code/invocation/boot mismatch")
    limit = runner.get("limit_readback")
    require(isinstance(limit, dict) and limit.get("MemoryMax") == str(spec["limits"]["memory_max_bytes"]) and
            limit.get("MemoryHigh") == str(spec["limits"]["memory_high_bytes"]) and limit.get("MemorySwapMax") == str(spec["limits"]["memory_swap_max_bytes"]) and
            limit.get("TasksMax") == str(spec["limits"]["tasks_max"]) and limit.get("CPUQuotaPerSecUSec") == "1s", "Owner limit proof mismatch")
    require(spec['limits']['cpu_quota_percent'] == 100 and spec['limits']['runtime_max_seconds'] == 120 and
            limit.get('RuntimeMaxUSec') == '2min' and limit.get('KillMode') == 'control-group' and
            limit.get('InvocationID') == runner['invocation_id'] and
            limit.get('Description') == 'resource-runner:' + job['run_id'] + ':' + spec_hash and
            isinstance(runner.get('unit'), str) and str(limit.get('ControlGroup', '')).endswith('/' + runner['unit']),
            'Owner bounded unit identity mismatch')
    workload = receipt.get("workload")
    expected_worker, expected_artifact = _expected_worker_result(bundle["expected_result"])
    require(isinstance(workload, dict) and workload.get("template") == TEMPLATE and workload.get("validated") is True and
            workload.get("result") == expected_worker, "Corpus result mismatch")
    artifact = workload.get("artifact")
    require(isinstance(artifact, dict) and artifact.get("sha256") == expected_artifact["sha256"] and
            artifact.get("size_bytes") == expected_artifact["size_bytes"] and isinstance(artifact.get("path"), str), "Corpus artifact pin mismatch")
    require(Path(artifact['path']) == root / '.cache/resource-broker/runner' / (job['run_id'] + '.artifact.json'),
            'Corpus artifact run path mismatch')
    raw = _regular_bytes(artifact["path"], 65536, "Corpus artifact", confined_to=root / '.cache/resource-broker/runner')
    require(len(raw) == artifact["size_bytes"] and hashlib.sha256(raw).hexdigest() == artifact["sha256"] and json.loads(raw) == expected_worker,
            "Corpus artifact bytes mismatch")
    staging = workload.get('staging')
    if bundle['data_mode'] == 'stream':
        require(staging is None, 'Unexpected staging for stream input')
    else:
        stage_root = root / '.cache/resource-broker/staging'
        source = bundle['input']
        require(isinstance(staging, dict) and staging.get('state') == 'COMPLETE' and
                staging.get('sha256') == source['sha256'] and staging.get('size_bytes') == source['size_bytes'] and
                staging.get('path') == str(stage_root / 'objects' / source['sha256']) and
                staging.get('manifest_path') == str(stage_root / 'manifests' / (source['sha256'] + '.json')),
                'Local staging identity mismatch')
        staged = _regular_bytes(staging['path'], MAX_BUNDLE_BYTES, 'Staged input', confined_to=stage_root)
        require(len(staged) == source['size_bytes'] and hashlib.sha256(staged).hexdigest() == source['sha256'],
                'Staged input bytes mismatch')
        manifest = json.loads(_regular_bytes(staging['manifest_path'], 65536, 'Staging manifest', confined_to=stage_root))
        require(manifest.get('schema') == 'resource-staging/1' and manifest.get('state') == 'COMPLETE' and
                all(manifest.get(key) == staging.get(key) for key in ('path', 'sha256', 'size_bytes', 'volume_uid')) and
                job['run_id'] in manifest.get('pin_ids', []), 'Staging manifest pin mismatch')
    allocation = _allocation_evidence(job.get("allocation"), root, runner.get("boot_id"))
    phase_times = receipt.get("phase_seconds")
    require(isinstance(phase_times, dict) and set(phase_times) == {"wait", "stage", "run", "verify"} and
            all(type(value) in (int, float) and value >= 0 and value < float("inf") for value in phase_times.values()), "Invalid verified phase times")
    elapsed = receipt.get("elapsed_seconds")
    require(type(elapsed) in (int, float) and elapsed >= 0 and elapsed < float("inf"), "Invalid owner workload duration")
    timings = workload.get("timings_seconds")
    require(isinstance(timings, dict) and set(timings) == {"stage", "run", "total"} and
            all(type(value) in (int, float) and value >= 0 and value < float("inf") for value in timings.values()),
            "Invalid owner workload timings")
    require(receipt.get("phase_scope") == "Worker gate wait, input integrity, staging and payload; excludes external queue",
            "Unexpected owner phase scope")
    return {"schema": "omc-rebalance-workload-evidence/1", "status": "VERIFIED", "workload_uid": bundle["workload_uid"],
            "job_id": job["job_id"], "run_id": job["run_id"], "reservation_id": job["reservation_id"],
            "template": TEMPLATE, "data_mode": bundle["data_mode"], "input": {key: bundle["input"][key] for key in ("sha256", "size_bytes")},
            "result": bundle["expected_result"], "staging": staging,
            "code_sha256": spec["code_sha256"], "module_sha256": modules,
            "policy_sha256": policy_digest, "boot_id": runner["boot_id"],
            "limits": spec["limits"], "duration_seconds": elapsed, "phase_seconds": phase_times,
            "phase_scope": receipt.get("phase_scope"), "workload_timings_seconds": workload.get("timings_seconds"), "allocation": allocation,
            "release_proof": {"state": job["state"], "reservation_active": False, "termination_confirmed": True},
            "semantic_context_digest": bundle["semantic_context_digest"], "execution_performed": True,
            "placement_executed": False, "admission_grant": "NONE"}
