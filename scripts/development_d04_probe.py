"""Read the interpreter and worker identities for the fixed D04 WSL campaign."""
import base64
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
RUN = "d04-test-credit-20261126-01"
HOST = "host:windows-metahumo-wsl"
# HOH ffe86bc, scripts/feedback-cluster-worker.py, as quoted for this campaign.
EXPECTED = "ea097246e3e74158cc2fb4e3b4263eef8db71f4e056c7a49b56867cc6a9c3b61"


def active_source(root):
    # activate_resource_release.py publishes this pointer for native catalog consumers.
    pointer = Path.home() / ".local/state/omc/resource-source"
    if not pointer.is_symlink():
        if pointer.exists():
            raise ValueError("Unexpected resource-source registration")
        return root
    source = pointer.resolve(strict=True)
    def git_dir(path):
        raw = subprocess.check_output(["git", "-C", str(path), "rev-parse", "--path-format=absolute",
                                       "--git-common-dir"], timeout=5, text=True, stderr=subprocess.PIPE)
        return Path(raw.strip()).resolve(strict=True)
    if git_dir(source) != git_dir(root):
        raise ValueError("Registered release belongs to another repository")
    return source


def interpreter_digest(node, ssh):
    # This fixed, unprivileged command must not execute the Python being measured.
    command = "& wsl.exe -d OMC-CI -u nobody --exec /usr/bin/sha256sum -- /usr/bin/python3; exit $LASTEXITCODE"
    encoded = base64.b64encode(command.encode("utf-16le")).decode("ascii")
    raw = subprocess.check_output([*ssh, node["ssh"][0],
                                   "powershell.exe -NoProfile -NonInteractive -EncodedCommand " + encoded],
                                  input=b"", stderr=subprocess.PIPE, timeout=12)
    match = re.fullmatch(rb"([0-9a-f]{64})  /usr/bin/python3\r?\n", raw)
    if not match:
        raise ValueError("Invalid enrolled interpreter readback")
    return match[1].decode("ascii")


def require_wsl_route(node):
    if (node["uid"] != HOST or node["authority"] != "Dimension Walker" or node["adapter"] != "cluster-job"
            or node["wsl_distribution"] != "OMC-CI" or node["python"] != "/usr/bin/python3"
            or len(node["ssh"]) != 1 or not re.fullmatch("[0-9a-f]{64}", node["python_sha256"])):
        raise ValueError("Expected enrolled D04 WSL runtime")


def owner_identity(node, hash_python, read_worker, *, read_status=None):
    require_wsl_route(node)
    observed = hash_python(node)
    result = {"host_uid": HOST, "enrolled_policy_sha256": node["policy_sha256"],
              "expected_python_sha256": node["python_sha256"], "observed_python_sha256": observed}
    if observed == node["python_sha256"]:
        if read_status is not None:
            from scripts.cluster_owner import require_fresh_observation

            status = read_status(node)
            if (status.get("schema") != "omc-cluster-status/1" or status.get("host_uid") != HOST
                    or any(status.get(key) != node[key] for key in ("policy_sha256", "runner_sha256", "python_sha256"))
                    or hash_python(node) != observed):
                raise ValueError("Owner changed during status readback")
            require_fresh_observation(status)
            result["owner_status_checked_at_epoch"] = time.time()
            result["owner_status_verified"] = True
            result["owner_status_observed_at_epoch"] = status["observed_at_epoch"]
            return result
        worker = read_worker(node)
        if (worker["host_uid"] != HOST or worker["policy_sha256"] != node["policy_sha256"]
                or hash_python(node) != observed):
            raise ValueError("Owner identity changed during worker readback")
        result.update({k: worker[k] for k in ("policy_sha256", "dispatch_mode", "entrypoint_sha256", "worker_sha256")})
    return result


def impact_summary(impact):
    groups = ("affected_waiting", "unsettled", "already_mismatched")
    if impact["node"] != "windows-metahumo-wsl" or not all(
            isinstance(impact[key], list) and all(isinstance(uid, str) and uid for uid in impact[key])
            for key in groups):
        raise ValueError("Unexpected rollout impact evidence")
    ids = {key: sorted(impact[key]) for key in groups}
    if len(set().union(*ids.values())) != sum(map(len, ids.values())):
        raise ValueError("Duplicate rollout impact identity")
    if impact["status"] != ("PENDING_REQUESTS" if ids["affected_waiting"] or ids["unsettled"]
                             else "CLEAR_AT_OBSERVATION"):
        raise ValueError("Inconsistent worker rotation impact")
    raw = json.dumps(ids, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    return {"status": impact["status"], **{key: len(ids[key]) for key in groups},
            "request_set_sha256": hashlib.sha256(raw).hexdigest()}


def classify(receipt, local_sha):
    fields = ("enrolled_policy_sha256", "expected_python_sha256", "observed_python_sha256")
    if receipt["host_uid"] != HOST or not all(re.fullmatch("[0-9a-f]{64}", receipt[k]) for k in fields):
        raise ValueError("Invalid interpreter identity")
    evidence = {"run_id": RUN, "host_uid": HOST, "expected_worker_sha256": EXPECTED,
                "hoh_worker_sha256": local_sha, **{k: receipt[k] for k in fields}}
    if receipt["observed_python_sha256"] != receipt["expected_python_sha256"]:
        return {"status": "WAITING", "reason": "WAITING_INTERPRETER_REVISION", "evidence": evidence}
    if receipt["policy_sha256"] != receipt["enrolled_policy_sha256"] or receipt["dispatch_mode"] not in (
            "FEEDBACK_EXTENSION", "DIRECT_TASK_WORKER", "DIRECT_OWNER_WORKER"):
        raise ValueError("Unexpected feedback owner or dispatch mode")
    fields = ("entrypoint_sha256", "worker_sha256")
    if not all(isinstance(receipt[k], str) and re.fullmatch("[0-9a-f]{64}", receipt[k]) for k in fields):
        raise ValueError("Invalid feedback identity")
    evidence.update({k: receipt[k] for k in ("policy_sha256", "dispatch_mode", *fields)})
    if local_sha != EXPECTED:
        status, reason = "WAITING", "HOH_CAMPAIGN_WORKER_CHANGED"
    elif receipt["worker_sha256"] != EXPECTED:
        status, reason = "WAITING", "WAITING_WORKER_REVISION"
    else:
        status, reason = "MATCH", "FIXED_WORKER_MATCHES"
    return {"status": status, "reason": reason, "evidence": evidence}


def original_recovery(record, directory, review):
    """Show the available evidence for same-ID reconciliation, separately from a two-run rollout."""
    from scripts import owner_receipt

    scope = record.get("owner_ledger_scope_sha256")
    scope_recorded = (record.get("owner_ledger_scope_schema") == "omc-cluster-ledger-scope/1"
                      and isinstance(scope, str) and re.fullmatch("[0-9a-f]{64}", scope) is not None)
    result = {"ledger_scope_recorded": scope_recorded, "terminal_receipt_verified": False}
    if (review["originalCatalog"]["binding"].get("requestMatches") is not True
            or review["input"]["status"] != "MATCH"
            or review.get("originalOwner") != {"uid": HOST, "adapter": "cluster-job"}):
        return {**result, "action": "RECOVER_ORIGINAL_REQUEST_BINDING"}
    try:
        binding = owner_receipt.from_record(record, "cluster-job", directory)
        expected = binding["expected"]
        node = review["originalCatalog"]["binding"]["node"]
        if (binding.get("legacy_receipt") or expected["host_uid"] != HOST
                or any(expected[k] != node[k] for k in ("policy_sha256", "runner_sha256", "python_sha256"))
                or not re.fullmatch("[0-9a-f]{64}", expected["request_sha256"])):
            raise ValueError("Original request identity differs")
        # A native request describes what was sent. The owner supplies the outcome.
        return {**result, "action": "RECONCILE_SAME_ID_ON_ENROLLED_OWNER",
                "original_request_sha256": expected["request_sha256"]}
    except (KeyError, OSError, ValueError, TypeError):
        return {**result, "action": "RECOVER_ORIGINAL_REQUEST_BINDING"}


def review_requests(impact, catalog, runs, launch, review):
    """Keep the local original ID and next owner action. Never probe or replay a queued job."""
    rows = []
    pending = [(group, key) for group in ("unsettled", "affected_waiting") for key in sorted(impact[group])]
    # The consumer bounds its child report to 64 KiB. Keep all counts and the complete set digest.
    for group, key in pending[:16]:
        directory = launch.run_directory(runs, key, create=False)
        record = launch.saved_run_record(directory)
        request = record["request"]
        alias = record.get("node") or request.get("on") or "windows-metahumo-wsl"
        result = review(catalog, runs, request["program"], key, alias)
        row = {"group": group, "run_id": key, "node": alias, "program": request["program"],
               "review_status": result["status"], "catalog_sha256": request["catalog_sha256"]}
        if result["status"] == "REVIEWED":
            row.update(next_action=result["nextAction"], local_status=result["record"]["status"],
                       input_status=result["input"]["status"],
                       original_request_matches=result["originalCatalog"]["binding"].get("requestMatches"))
            if group == "unsettled":
                row["native_recovery"] = original_recovery(record, directory, result)
        rows.append(row)
    return {"requests": rows, "omitted": len(pending) - len(rows)}


def classify_owner(receipt):
    evidence = {key: receipt[key] for key in ("host_uid", "enrolled_policy_sha256", "expected_python_sha256",
                                              "observed_python_sha256", "request_review")}
    if evidence["host_uid"] != HOST or not all(re.fullmatch("[0-9a-f]{64}", evidence[k])
            for k in ("enrolled_policy_sha256", "expected_python_sha256", "observed_python_sha256")):
        raise ValueError("Invalid registered WSL identity")
    same = evidence["expected_python_sha256"] == evidence["observed_python_sha256"]
    if same != (receipt.get("owner_status_verified") is True):
        raise ValueError("Interpreter or native owner status unverified")
    if same:
        seen = receipt["owner_status_observed_at_epoch"]
        checked = receipt["owner_status_checked_at_epoch"]
        if not 0 <= checked - seen <= 30:
            raise ValueError("Owner status expired during readback")
        evidence["owner_status_observed_at_ms"] = int(seen * 1000)
        evidence["owner_status_checked_at_ms"] = int(checked * 1000)
        evidence["valid_until_epoch"] = seen + 30
    return {"status": "MATCH" if same else "WAITING",
            "reason": "ENROLLED_OWNER_RESPONDED" if same else "WAITING_INTERPRETER_REVISION",
            "evidence": {"run_id": RUN, **evidence,
                         "owner_status_verified": same,
                         "next_owner_action": "REVIEW_ORIGINAL_REQUESTS" if same else "RESTORE_ENROLLED_WSL_READER"}}


def observe(*, owner_route=False):
    from .rebalance_corpus import read_bytes

    try:
        source = active_source(ROOT)
        worker = ROOT.parent / "HOH/scripts/feedback-cluster-worker.py"
        local_sha = None if owner_route else hashlib.sha256(read_bytes(worker, limit=64*1024)).hexdigest()
        # Use the catalog's enrolled reader even when the shared coding checkout is behind.
        sampled = time.time()
        raw = subprocess.check_output([sys.executable, "-E", "-s", "-B", str(Path(__file__).resolve()),
                                       "owner" if owner_route else "worker"], cwd=source,
                                      stderr=subprocess.PIPE, timeout=40)
        if len(raw) > 64*1024 or active_source(ROOT) != source or (not owner_route and hashlib.sha256(
                read_bytes(worker, limit=64*1024)).hexdigest() != local_sha):
            raise ValueError("Worker or active resource source changed during observation")
        receipt = json.loads(raw)
        result = classify_owner(receipt) if owner_route else classify(receipt, local_sha)
        result["evidence"]["rollout_impact"] = receipt["rollout_impact"]
        evidence = result["evidence"]
        evidence["valid_until_epoch"] = min(sampled + 30, evidence.get("valid_until_epoch", sampled + 30))
        return result
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as error:
        return {"status": "UNKNOWN", "reason": "D04_OWNER_UNOBSERVED" if owner_route else "D04_WORKER_UNOBSERVED",
                "detail": type(error).__name__, "evidence": {"run_id": RUN}}


if __name__ == "__main__":
    source = active_source(ROOT)
    if Path.cwd().resolve() != source:
        raise SystemExit("Expected the enrolled resource source as working directory")
    sys.path.insert(0, str(source))
    from scripts import cluster_owner, program_launch
    from scripts import versioned_rollout
    # This script's directory supplies the preview model. The enrolled release supplies the catalog reader.
    from rollout_impact import feedback_recovery_impact
    catalog = program_launch.validate(program_launch.load(program_launch.DEFAULT))
    node = catalog["nodes"]["windows-metahumo-wsl"]
    owner_route = sys.argv[1:] == ["owner"]
    receipt = owner_identity(node, lambda n: interpreter_digest(n, program_launch.SSH),
                             cluster_owner.feedback_worker_identity,
                             read_status=cluster_owner.query if owner_route else None)
    runs = program_launch.DEFAULT.parent / "runs"
    operation, impact = feedback_recovery_impact(catalog, "windows-metahumo-wsl", runs,
                                                receipt["observed_python_sha256"])
    receipt["rollout_impact"] = {"operation": operation, **impact_summary(impact)}
    if owner_route:
        receipt["request_review"] = review_requests(impact, catalog, runs, program_launch, versioned_rollout.review)
    print(json.dumps(receipt))
