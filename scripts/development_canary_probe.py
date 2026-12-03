"""Read the dev-01 native admission view for the bounded inventory canary."""
from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path
import subprocess
import time

from . import program_launch as launch
from .rebalance_corpus import read_bytes


ROOT = Path(__file__).resolve().parents[1]
LABEL = "omc-inventory-canary-20261203"
RAM_BYTES = 128 * 1024**2
MAX_OUTPUT_BYTES = 1024 * 1024
TTL_SECONDS = 30
WAIT_BLOCKERS = {
    "cpu-load", "ram-reserve", "GLOBAL_SLOTS_FULL", "PROJECT_LANE_OCCUPIED", "ELIGIBLE_FIFO_WAITERS",
}


def _project(root=ROOT):
    result = subprocess.run(["git", "-C", str(root), "rev-parse", "--path-format=absolute", "--git-common-dir"],
                            capture_output=True, text=True, timeout=10, check=False)
    launch.require(result.returncode == 0 and not result.stderr.strip(), "OMC Git common directory is unavailable")
    common = Path(result.stdout.strip()).resolve()
    launch.require(common.name == ".git" and common.is_dir() and not common.is_symlink() and
                   common.parent.is_dir() and not common.parent.is_symlink(),
                   "OMC common directory differs")
    return hashlib.sha256(str(common).encode()).hexdigest()[:20]


def _registered_runner(catalog):
    node = catalog["nodes"]["dev-01"]
    launch.require(node["uid"] == "host:dev-01" and node["adapter"] == "scratch" and
                   node["authority"] == "Dimension Walker", "Registered dev-01 owner differs")
    runner = Path(node["runner"])
    return str(runner), launch.sha(read_bytes(runner, limit=1024**2))


def classify(value, catalog, *, now):
    """Classify an owner view without creating the canary it describes."""
    try:
        _, runner_sha = _registered_runner(catalog)
        launch.require(isinstance(value, dict) and value.get("schema") == "storage-jobs/v1" and
                       type(value.get("observed_epoch")) in (int, float) and
                       math.isfinite(value["observed_epoch"]) and 0 <= now - value["observed_epoch"] <= TTL_SECONDS,
                       "Owner jobs observation is stale or invalid")
        submission = value["submission"]
        launch.require(isinstance(submission, dict) and submission.get("project") == _project() and
                       submission.get("label") == LABEL and submission.get("requested_ram_bytes") == RAM_BYTES and
                       submission.get("reservation_created") is False and
                       isinstance(submission.get("can_attempt_admission"), bool) and
                       isinstance(submission.get("blockers"), list) and
                       all(isinstance(row, str) and row for row in submission["blockers"]) and
                       len(submission["blockers"]) == len(set(submission["blockers"])),
                       "Canary admission view differs")
        blockers = sorted(set(submission["blockers"]))
        evidence = {
            "runtime_effects": False, "runner_sha256": runner_sha,
            "project": submission["project"], "label": LABEL, "ram_bytes": RAM_BYTES,
            "blockers": blockers,
            "can_attempt_admission": submission["can_attempt_admission"], "reservation_created": False,
            "load1": value.get("resource_headroom", {}).get("load1"),
            "limits": value.get("resource_headroom", {}).get("limits"),
            "uncommitted_ram_bytes": value.get("ram_admission", {}).get("uncommitted_bytes"),
            "observed_epoch": value["observed_epoch"], "valid_until_epoch": value["observed_epoch"] + TTL_SECONDS,
        }
        if submission["can_attempt_admission"]:
            launch.require(not blockers, "Owner admission view is contradictory")
            return {"schema": "omc-development-canary-probe/1", "status": "MATCH",
                    "reason": "CANARY_ADMISSION_READY", "evidence": evidence}
        if blockers and set(blockers) <= WAIT_BLOCKERS:
            return {"schema": "omc-development-canary-probe/1", "status": "WAITING",
                    "reason": "WAIT_" + "_".join(sorted(blockers)), "evidence": evidence}
        return {"schema": "omc-development-canary-probe/1", "status": "UNKNOWN",
                "reason": "UNRECOGNIZED_ADMISSION_BLOCKER", "evidence": evidence}
    except (KeyError, OSError, TypeError, ValueError, subprocess.SubprocessError) as error:
        return {"schema": "omc-development-canary-probe/1", "status": "UNKNOWN",
                "reason": "CANARY_ADMISSION_UNVERIFIED", "detail": str(error)[:200],
                "evidence": {"runtime_effects": False}}


def observe(*, now=time.time):
    try:
        catalog = launch.validate(launch.load(launch.DEFAULT))
        runner, original_sha = _registered_runner(catalog)
        result = subprocess.run([runner, "jobs", "--for-label", LABEL, "--ram-bytes", str(RAM_BYTES)],
                                cwd=ROOT, capture_output=True, timeout=20, check=False)
        launch.require(result.returncode == 0 and len(result.stdout) <= MAX_OUTPUT_BYTES and not result.stderr,
                       "Native jobs view did not complete")
        observation = classify(json.loads(result.stdout), catalog, now=now())
        if observation["status"] != "UNKNOWN":
            launch.require(observation["evidence"]["runner_sha256"] == original_sha, "Canary runner changed during observation")
        return observation
    except (OSError, KeyError, TypeError, ValueError, subprocess.SubprocessError) as error:
        return {"schema": "omc-development-canary-probe/1", "status": "UNKNOWN",
                "reason": "CANARY_ADMISSION_UNAVAILABLE", "detail": str(error)[:200],
                "evidence": {"runtime_effects": False}}
