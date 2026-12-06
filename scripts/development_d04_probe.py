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


def owner_identity(node, hash_python, read_worker):
    if (node["uid"] != HOST or node["authority"] != "Dimension Walker" or node["adapter"] != "cluster-job"
            or node["wsl_distribution"] != "OMC-CI" or node["python"] != "/usr/bin/python3"
            or len(node["ssh"]) != 1 or not re.fullmatch("[0-9a-f]{64}", node["python_sha256"])):
        raise ValueError("Expected enrolled D04 WSL runtime")
    observed = hash_python(node)
    result = {"host_uid": HOST, "enrolled_policy_sha256": node["policy_sha256"],
              "expected_python_sha256": node["python_sha256"], "observed_python_sha256": observed}
    if observed == node["python_sha256"]:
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


def observe():
    from .rebalance_corpus import read_bytes

    try:
        source = active_source(ROOT)
        worker = ROOT.parent / "HOH/scripts/feedback-cluster-worker.py"
        local_sha = hashlib.sha256(read_bytes(worker, limit=64*1024)).hexdigest()
        # Use the catalog's enrolled reader even when the shared coding checkout is behind.
        sampled = time.time()
        raw = subprocess.check_output([sys.executable, "-E", "-s", "-B", str(Path(__file__).resolve())], cwd=source,
                                      stderr=subprocess.PIPE, timeout=40)
        if len(raw) > 64*1024 or active_source(ROOT) != source or hashlib.sha256(
                read_bytes(worker, limit=64*1024)).hexdigest() != local_sha:
            raise ValueError("Worker or active resource source changed during observation")
        receipt = json.loads(raw)
        result = classify(receipt, local_sha)
        result["evidence"]["rollout_impact"] = receipt["rollout_impact"]
        result["evidence"]["valid_until_epoch"] = sampled + 30
        return result
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as error:
        return {"status": "UNKNOWN", "reason": "D04_WORKER_UNOBSERVED",
                "detail": type(error).__name__, "evidence": {"run_id": RUN}}


if __name__ == "__main__":
    source = active_source(ROOT)
    if Path.cwd().resolve() != source:
        raise SystemExit("Expected the enrolled resource source as working directory")
    sys.path.insert(0, str(source))
    from scripts import cluster_owner, program_launch
    from deploy.install_cluster_runner import rollout_impact
    catalog = program_launch.validate(program_launch.load(program_launch.DEFAULT))
    node = catalog["nodes"]["windows-metahumo-wsl"]
    receipt = owner_identity(node, lambda n: interpreter_digest(n, program_launch.SSH),
                             cluster_owner.feedback_worker_identity)
    receipt["rollout_impact"] = impact_summary(rollout_impact(catalog, "windows-metahumo-wsl",
                                                              program_launch.DEFAULT.parent / "runs"))
    print(json.dumps(receipt))
