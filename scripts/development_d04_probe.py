"""Read the three worker identities relevant to the one fixed D04 WSL campaign."""
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys
import time

from .rebalance_corpus import read_bytes

ROOT = Path(__file__).resolve().parents[1]
RUN = "d04-test-credit-20261126-01"
HOST = "host:windows-metahumo-wsl"
# HOH ffe86bc, scripts/feedback-cluster-worker.py, as quoted for this campaign.
EXPECTED = "ea097246e3e74158cc2fb4e3b4263eef8db71f4e056c7a49b56867cc6a9c3b61"
OWNER_READ = """
import json
from scripts import cluster_owner, program_launch
catalog = program_launch.validate(program_launch.load(program_launch.DEFAULT))
print(json.dumps(cluster_owner.feedback_worker_identity(catalog['nodes']['windows-metahumo-wsl'])))
"""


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


def classify(receipt, local_sha):
    if receipt["host_uid"] != HOST or receipt["dispatch_mode"] not in (
            "FEEDBACK_EXTENSION", "DIRECT_TASK_WORKER", "DIRECT_OWNER_WORKER"):
        raise ValueError("Unexpected feedback owner or dispatch mode")
    fields = ("policy_sha256", "entrypoint_sha256", "worker_sha256")
    if not all(isinstance(receipt[k], str) and re.fullmatch("[0-9a-f]{64}", receipt[k]) for k in fields):
        raise ValueError("Invalid feedback identity")
    evidence = {"run_id": RUN, "expected_worker_sha256": EXPECTED, "hoh_worker_sha256": local_sha,
                **{k: receipt[k] for k in ("host_uid", "dispatch_mode", *fields)}}
    if local_sha != EXPECTED:
        status, reason = "WAITING", "HOH_CAMPAIGN_WORKER_CHANGED"
    elif receipt["worker_sha256"] != EXPECTED:
        status, reason = "WAITING", "WAITING_WORKER_REVISION"
    else:
        status, reason = "MATCH", "FIXED_WORKER_MATCHES"
    return {"status": status, "reason": reason, "evidence": evidence}


def observe():
    try:
        source = active_source(ROOT)
        worker = ROOT.parent / "HOH/scripts/feedback-cluster-worker.py"
        local_sha = hashlib.sha256(read_bytes(worker, limit=64*1024)).hexdigest()
        # Use the catalog's enrolled reader even when the shared coding checkout is behind.
        sampled = time.time()
        raw = subprocess.check_output([sys.executable, "-E", "-s", "-B", "-c", OWNER_READ], cwd=source,
                                      stderr=subprocess.PIPE, timeout=40)
        if len(raw) > 64*1024 or active_source(ROOT) != source or hashlib.sha256(
                read_bytes(worker, limit=64*1024)).hexdigest() != local_sha:
            raise ValueError("Worker or active resource source changed during observation")
        result = classify(json.loads(raw), local_sha)
        result["evidence"]["valid_until_epoch"] = sampled + 30
        return result
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as error:
        return {"status": "UNKNOWN", "reason": "D04_WORKER_UNOBSERVED",
                "detail": type(error).__name__, "evidence": {"run_id": RUN}}
