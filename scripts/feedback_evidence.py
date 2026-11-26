#!/usr/bin/env python3
"""Audit one historical HOH synthetic-feedback run without executing it."""
from __future__ import annotations

import hashlib
import json
import math
import os
from pathlib import Path
import re
import stat

from .program_launch import NAME as RUN_ID


class Refused(ValueError):
    pass


MAX_JSON_BYTES = 512 * 1024
MAX_ARTIFACT_BYTES = 8 * 1024 * 1024
MAX_TOTAL_ARTIFACT_BYTES = 16 * 1024 * 1024
SHA256 = re.compile(r"[0-9a-f]{64}")
ARTIFACT_NAMES = {
    "feedback-browser.json", "feedback-desktop.png", "feedback-landscape.png",
    "feedback-large-text.png", "feedback-narrow.png", "feedback-phone.png",
    "feedback-tablet.png", "feedback-trace.zip",
}
# Frozen digest of the sorted exact IDs emitted by HOH's pinned
# verify-feedback.mjs for this historical verifier version.  The IDs remain
# owned by HOH, so this OMC audit does not restate that verifier's contract.
VERIFIER_SHA256 = "200d09af0906e4dfba025952294a5c8cd3cd5ee0b2a07a33b532b92ec7f5de6d"
EXPECTED_CHECKS_SHA256 = "1f5cf610d281e4e5e13a49c4641eb4600a2a0a600151f02695713f157ab40ed8"


def require(condition, message):
    if not condition:
        raise Refused(message)


def _sha(value, label):
    require(isinstance(value, str) and SHA256.fullmatch(value) is not None, "Invalid " + label)
    return value


def _direct_directory(path, label):
    raw = Path(path).absolute()
    for item in (raw, *raw.parents):
        require(not item.is_symlink(), label + " must not use a symlink")
        if item.parent == item:
            break
    path = raw.resolve()
    require(path.is_dir(), label + " must be a direct directory")
    return path


def _regular_bytes(path, limit, label):
    path = Path(path)
    require(path.is_file() and not path.is_symlink(), label + " must be a regular non-symlink file")
    info = os.stat(path, follow_symlinks=False)
    require(stat.S_ISREG(info.st_mode) and 0 <= info.st_size <= limit, label + " exceeds byte limit")
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        parts, remaining = [], info.st_size
        while remaining:
            block = os.read(descriptor, min(1024 * 1024, remaining))
            require(block, label + " changed while reading")
            parts.append(block)
            remaining -= len(block)
        require(not os.read(descriptor, 1), label + " changed while reading")
        after = os.fstat(descriptor)
        require((info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns) ==
                (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns, after.st_ctime_ns),
                label + " changed while reading")
        return b"".join(parts)
    finally:
        os.close(descriptor)


def _json(path, label):
    try:
        value = json.loads(_regular_bytes(path, MAX_JSON_BYTES, label))
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise Refused("Invalid " + label + " JSON") from error
    require(isinstance(value, dict), label + " must be an object")
    return value


def _artifact_file(root, name):
    require(isinstance(name, str) and name in ARTIFACT_NAMES and Path(name).name == name, "Invalid artifact name")
    target = root / name
    require(target.parent == root, "Artifact path traversal")
    return _regular_bytes(target, MAX_ARTIFACT_BYTES, "Artifact " + name)


def _artifacts(declared, root):
    require(isinstance(declared, list) and len(declared) == len(ARTIFACT_NAMES), "Wrong artifact declaration count")
    names, total, report_sha, trace_sha, report_raw = set(), 0, None, None, None
    for item in declared:
        require(isinstance(item, dict) and set(item) == {"name", "bytes", "sha256"}, "Invalid artifact declaration")
        name = item.get("name")
        require(name not in names, "Duplicate artifact declaration")
        names.add(name)
        raw = _artifact_file(root, name)
        require(type(item["bytes"]) is int and item["bytes"] == len(raw), "Artifact size mismatch")
        require(_sha(item["sha256"], "artifact digest") == hashlib.sha256(raw).hexdigest(), "Artifact digest mismatch")
        total += len(raw)
        if name == "feedback-browser.json":
            report_sha = item["sha256"]
            report_raw = raw
        if name == "feedback-trace.zip":
            trace_sha = item["sha256"]
    require(names == ARTIFACT_NAMES and total <= MAX_TOTAL_ARTIFACT_BYTES, "Artifact set or total size mismatch")
    return report_sha, trace_sha, total, report_raw


def _report(raw, report_sha, trace_sha):
    try:
        report = json.loads(raw)
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise Refused("Invalid Feedback report JSON") from error
    require(isinstance(report, dict), "Feedback report must be an object")
    require(report.get("status") == "PASS" and report.get("errors") == [], "Feedback report did not pass")
    require(report.get("scope") == "REAL_UI_AND_FILESTORE_SYNTHETIC_PROFILE_NO_MODEL", "Unexpected feedback report scope")
    checks = report.get("checks")
    require(isinstance(checks, list) and all(isinstance(item, str) for item in checks) and len(checks) == len(set(checks)),
            "Feedback checks must be unique")
    check_digest = hashlib.sha256(json.dumps(sorted(checks), ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()
    require(check_digest == EXPECTED_CHECKS_SHA256, "Feedback required checks differ")
    require(report.get("traceSha256") == trace_sha, "Trace digest does not match report")
    hashes = report.get("sourceHashes")
    require(isinstance(hashes, dict) and hashes.get("backend/ts/scripts/verify-feedback.mjs") == VERIFIER_SHA256,
            "Verifier revision differs from the expected check set")
    require(all(isinstance(path, str) and path and not path.startswith("/") and ".." not in path.split("/") and
                _sha(value, "source digest") for path, value in hashes.items()), "Invalid source authority digest")
    return {"report_sha256": report_sha, "trace_sha256": trace_sha, "check_count": len(checks), "checks_sha256": check_digest,
            "source_digest_count": len(hashes), "source_digest": hashlib.sha256(json.dumps(hashes, sort_keys=True, separators=(",", ":")).encode()).hexdigest()}


def _execution_profile(run_root, run, receipt, request, result, proof, selected):
    """Return a stable profile only when the outbound owner request is preserved."""
    from . import owner_receipt

    owner = selected.get("observation", {}).get("owner_identity")
    require(isinstance(owner, dict) and set(owner) == {"host_uid", "policy_sha256", "runner_sha256", "python_sha256"},
            "Historical owner identity is incomplete")
    host_uid = proof["host_uid"]
    require(owner["host_uid"] == host_uid == run.get("execution_host_uid"), "Historical execution host differs")
    for field in ("policy_sha256", "runner_sha256", "python_sha256"):
        require(_sha(owner[field], "owner " + field) == _sha(receipt.get(field), "receipt " + field),
                "Historical owner " + field + " differs")
    require(request.get("binding_schema") == "omc-launch-intent/2" and
            request.get("program") == "hoh-feedback-browser" and request.get("on") == run.get("node") and
            request.get("input_present") is True and _sha(request.get("input_sha256"), "launch input digest") == proof["input_sha256"],
            "Historical launch intent differs")
    require(type(request.get("memory")) is int and request["memory"] > 0 and request["memory"] == receipt.get("memory_bytes"),
            "Historical memory request differs")
    require(all(type(receipt.get(field)) is int and receipt[field] > 0 for field in ("disk_bytes", "timeout_seconds")),
            "Historical disk or timeout bound is unavailable")
    require(receipt.get("task") == "feedback-browser" and receipt.get("archive_sha256") == proof["archive_sha256"] and
            receipt.get("revision") == proof["revision"], "Historical task identity differs")
    require(_sha(request.get("program_sha256"), "program digest") and _sha(request.get("execution_binding_sha256"), "execution binding digest"),
            "Historical launch binding is unavailable")
    for field in ("candidateDigest", "runtimeLockSha256", "browserSha256", "nodeSha256"):
        _sha(result.get(field), field)
    binding = run.get("native_request_binding")
    require(isinstance(binding, dict), "Historical native request binding is unavailable")
    encoded = json.dumps(binding, sort_keys=True, separators=(",", ":")).encode()
    binding_sha256 = hashlib.sha256(encoded).hexdigest()
    native_binding = _json(run_root / ("native-request-" + binding_sha256 + ".json"), "Historical native request binding")
    require(native_binding == binding, "Historical native request binding differs")
    expected = binding.get("expected", {})
    expected_fields = {
        "key", "task", "host_uid", "policy_sha256", "runner_sha256", "python_sha256",
        "input_sha256", "request_sha256", "archive_sha256", "revision", "memory_bytes",
        "disk_bytes", "timeout_seconds",
    }
    require(isinstance(expected, dict) and set(expected) == expected_fields,
            "Historical native request expected fields are incomplete")
    require(_sha(expected.get("request_sha256"), "native request digest"),
            "Historical native request digest is unavailable")
    try:
        owner_receipt.verify(receipt, binding)
    except (ValueError, KeyError, TypeError) as error:
        raise Refused("Historical owner receipt does not match native request binding") from error
    return {
        "schema": "omc-feedback-execution-profile/1",
        "host_uid": host_uid, "physical_host_uid": None,
        "policy_sha256": owner["policy_sha256"], "runner_sha256": owner["runner_sha256"],
        "python_sha256": owner["python_sha256"], "program": request["program"], "task": receipt["task"],
        "input_sha256": proof["input_sha256"], "memory_bytes": receipt["memory_bytes"],
        "disk_bytes": receipt["disk_bytes"], "timeout_seconds": receipt["timeout_seconds"],
        "archive_sha256": proof["archive_sha256"], "revision": proof["revision"],
        "candidate_sha256": result["candidateDigest"], "runtime_lock_sha256": result["runtimeLockSha256"],
        "browser_sha256": result["browserSha256"], "node_sha256": result["nodeSha256"],
        "verifier_sha256": VERIFIER_SHA256, "source_sha256": proof["source_digest"],
        "program_sha256": request["program_sha256"], "execution_binding_sha256": request["execution_binding_sha256"],
        "source_scope": result["sourceScope"],
    }, binding_sha256, expected["request_sha256"]


def audit(run_dir: Path, artifacts_dir: Path):
    """Return a compact, non-secret historical observation or raise Refused."""
    run_root, artifact_root = _direct_directory(run_dir, "Run directory"), _direct_directory(artifacts_dir, "Artifacts directory")
    run = _json(run_root / "run.json", "Run")
    input_raw = _regular_bytes(run_root / "input", MAX_JSON_BYTES, "Input")
    try:
        input_value = json.loads(input_raw)
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise Refused("Invalid Input JSON") from error
    require(isinstance(input_value, dict), "Input must be an object")
    settlement = input_value.get("settlement_binding")
    allowed_input = {"archive_sha256", "revision"} | ({"settlement_binding"} if settlement is not None else set())
    require(set(input_value) == allowed_input, "Unexpected feedback input fields")
    if settlement is not None:
        require(isinstance(settlement, dict) and set(settlement) == {"schema", "job_id", "terms_digest"} and
                settlement["schema"] == "mhc-hoh-test-credit-binding/1" and
                isinstance(settlement["job_id"], str) and RUN_ID.fullmatch(settlement["job_id"]) and
                _sha(settlement["terms_digest"], "settlement terms digest"), "Invalid TEST_CREDIT binding")
    result = _json(artifact_root / "result.json", "Collected result")
    run_id = run.get("run_id")
    require(isinstance(run_id, str) and RUN_ID.fullmatch(run_id) and run_root.name == run_id, "Run identity mismatch")
    receipt = run.get("owner_receipt")
    request = run.get("request")
    require(isinstance(request, dict), "Missing launch request")
    require(run.get("schema") == "omc-program-run/1" and run.get("execution_owner") == "cluster-job" and
            request.get("program") == "hoh-feedback-browser" and run.get("status") == "SUCCEEDED" and
            type(run.get("returncode")) is int and run["returncode"] == 0 and run.get("transport_error") is None,
            "Run was not a successful native observation")
    require(isinstance(receipt, dict) and receipt.get("schema") == "omc-cluster-run/1" and receipt.get("key") == run_id and
            receipt.get("task") == "feedback-browser" and receipt.get("status") == "SUCCEEDED" and type(receipt.get("returncode")) is int and receipt["returncode"] == 0,
            "Owner receipt does not bind run")
    if settlement is not None:
        require(settlement["job_id"] == run_id and receipt.get("settlement_binding") == settlement,
                "Owner settlement binding differs from the original run")
        require(all(type(receipt.get(field)) in (int, float) and math.isfinite(receipt[field])
                    for field in ("started_at_epoch", "finished_at_epoch")) and
                receipt["finished_at_epoch"] >= receipt["started_at_epoch"], "Invalid owner execution timestamps")
    task = receipt.get("task_result")
    require(isinstance(task, dict) and task.get("schema") == "hoh-feedback-cluster-result/1", "Missing HOH task result")
    require(result == task and result.get("mode") == "verify" and result.get("state") == "PASS", "Collected result identity/status mismatch")
    require(result.get("settlementBinding") == settlement, "HOH result settlement binding mismatch")
    require(input_value.get("archive_sha256") == result.get("archiveSha256") == receipt.get("archive_sha256") and
            input_value.get("revision") == result.get("baseCommit") == receipt.get("revision"), "Archive or revision pin mismatch")
    require(hashlib.sha256(input_raw).hexdigest() == request.get("input_sha256") == receipt.get("input_sha256"),
            "Input byte digest mismatch")
    require(isinstance(result.get("baseCommit"), str) and re.fullmatch("[0-9a-f]{40}", result["baseCommit"]),
            "Invalid application revision")
    for field in ("archiveSha256", "candidateDigest", "runtimeLockSha256", "browserSha256", "nodeSha256"):
        _sha(result.get(field), field)
    if settlement is not None:
        termination=receipt.get("termination")
        require(isinstance(termination,dict) and termination.get("confirmed") is True and
                termination.get("cgroup_empty") is True and isinstance(termination.get("unit"),dict),
                "Owner termination and reservation release are not confirmed")
        _sha(result.get("workerSha256"), "workerSha256")
    require(result.get("sourceScope") == "BASE_COMMIT_PLUS_ISOLATED_OWNED_PATCH_NOT_CLEAN_COMMIT", "Unexpected source authority scope")
    require(result.get("focusedTests") == "PASS" and result.get("typecheck") == "PASS", "Required verifier state missing")
    require(type(result.get("browserChecks")) is int and result["browserChecks"] > 0, "Invalid browser check count")
    require(all(type(result.get(key)) in (int, float) and math.isfinite(result[key]) for key in ("startedAt", "finishedAt")) and
            result["finishedAt"] >= result["startedAt"] and type(receipt.get("elapsed_seconds")) in (int, float) and
            math.isfinite(receipt["elapsed_seconds"]) and receipt["elapsed_seconds"] >= 0, "Invalid native duration")
    plan = run.get("plan")
    require(isinstance(plan, dict) and isinstance(plan.get("candidates"), list), "Invalid historical plan")
    node = run.get("node")
    host_uid = receipt.get("host_uid")
    require(isinstance(node, str) and node and node == plan.get("selected") and request.get("on") in (None, node)
            and isinstance(host_uid, str) and host_uid and result.get("node") == host_uid,
            "Historical plan host identity mismatch")
    selected = [row for row in plan["candidates"] if isinstance(row, dict) and row.get("node") == node]
    require(len(selected) == 1 and selected[0].get("host_uid") == host_uid and selected[0].get("eligible") is True,
            "Historical plan host identity mismatch")
    selected = selected[0]
    report_sha, trace_sha, total, report_raw = _artifacts(result.get("artifacts"), artifact_root)
    report = _report(report_raw, report_sha, trace_sha)
    require(result["browserChecks"] == report["check_count"], "Browser check count does not match unique required checks")
    proof = {"status": "HISTORICAL_VERIFIED", "sample_kind": "NATIVE_SINGLE_RUN_NOT_PAIRED_COORDINATOR_MEASUREMENT",
            "run_id": run_id, "host_uid": receipt.get("host_uid"), "physical_host_binding": "UNVERIFIED_BY_THIS_AUDIT",
            "archive_sha256": result["archiveSha256"], "revision": result["baseCommit"], "candidate_digest": result["candidateDigest"],
            "input_sha256": hashlib.sha256(input_raw).hexdigest(),
            "settlement_binding": settlement,
            **({"worker_sha256": result["workerSha256"], "owner_started_at_epoch": receipt["started_at_epoch"],
                "owner_finished_at_epoch": receipt["finished_at_epoch"]} if settlement is not None else {}),
            "source_authority": "HOH_HISTORICAL_OWNER_OBSERVATION", "source_scope": result["sourceScope"],
            "runtime_lock_sha256": result["runtimeLockSha256"], "native_elapsed_seconds": receipt["elapsed_seconds"], "artifact_count": len(ARTIFACT_NAMES), "artifact_bytes": total, **report}
    try:
        profile, binding_sha256, request_sha256 = _execution_profile(
            run_root, run, receipt, request, result, proof, selected
        )
        proof["execution_profile"] = profile
        proof["native_request_binding_sha256"] = binding_sha256
        proof["native_request_sha256"] = request_sha256
    except (Refused, KeyError, TypeError, ValueError) as error:
        proof["execution_profile"] = None
        proof["execution_profile_reason"] = str(error)
    return proof
