"""Read the complete dev-01 admission view for the bounded inventory canary."""
from __future__ import annotations

import math
import subprocess
from pathlib import Path
import time

from . import program_launch as launch
from .rebalance_corpus import read_bytes


ROOT = Path(__file__).resolve().parents[1]
LABEL = "omc-inventory-canary-20261203"
RAM_BYTES = 128 * 1024**2
DISK_BYTES = 16 * 1024**2
TTL_SECONDS = 30
WAIT_BLOCKERS = {
    "cpu-load", "memory-reserve", "ram-budget-exhausted", "ram-reserve",
    "GLOBAL_SLOTS_FULL", "PROJECT_LANE_OCCUPIED", "ELIGIBLE_FIFO_WAITERS",
}


def _project():
    return launch.scratch_project_identity(ROOT)


def _registered_runner(catalog):
    node = catalog["nodes"]["dev-01"]
    launch.require(node["uid"] == "host:dev-01" and node["adapter"] == "scratch" and
                   node["authority"] == "Dimension Walker", "Registered dev-01 owner differs")
    runner = Path(node["runner"])
    return str(runner), launch.sha(read_bytes(runner, limit=1024**2))


def _codes(value):
    launch.require(isinstance(value, list) and all(isinstance(code, str) and code for code in value),
                   "Canary blocker list differs")
    launch.require(len(value) == len(set(value)), "Canary blocker list is duplicated")
    return sorted(set(value))


def classify(preview, catalog, *, now):
    """Classify a read-only native preview without creating a scratch request."""
    try:
        _, runner_sha = _registered_runner(catalog)
        launch.require(isinstance(preview, dict) and
                       preview.get("schema") == "omc-scratch-admission-preview/1" and
                       preview.get("status") in {"READY", "BLOCKED"},
                       "Canary preview differs")
        diagnostic = preview.get("diagnostic")
        launch.require(isinstance(diagnostic, dict) and
                       diagnostic.get("schema") == "omc-scratch-admission-diagnostic/1" and
                       diagnostic.get("owner") == "MANAGED_SCRATCH" and
                       diagnostic.get("label") == LABEL and
                       diagnostic.get("project") == _project() and
                       diagnostic.get("requested_ram_bytes") == RAM_BYTES and
                       diagnostic.get("reservation_created") is False,
                       "Canary diagnostic differs")
        observed = diagnostic.get("observed_epoch")
        launch.require(type(observed) in (int, float) and math.isfinite(observed) and
                       0 <= now - observed <= TTL_SECONDS, "Canary preview is stale")
        cpu_memory = diagnostic.get("cpu_memory_headroom")
        ram = diagnostic.get("ram_admission")
        submission = diagnostic.get("submission")
        storage = diagnostic.get("storage_budget")
        launch.require(isinstance(cpu_memory, dict) and isinstance(ram, dict) and
                       isinstance(submission, dict) and isinstance(storage, dict) and
                       storage.get("requested_bytes") == DISK_BYTES and
                       storage.get("reservation_created") is False and
                       storage.get("status") in {"READY", "BLOCKED", "UNAVAILABLE", "UNKNOWN"},
                       "Canary preview capacity differs")
        blockers = _codes(cpu_memory.get("blockers")) + _codes(ram.get("blockers")) + _codes(submission.get("blockers"))
        blockers = sorted(set(blockers))
        storage_status = storage["status"]
        gate = {"Root reserve exhausted": "storage-root-reserve", "Thin pool is critical": "storage-thin-pool"}
        if storage_status == "BLOCKED":
            blockers.append(gate.get(storage.get("reason"), "storage-budget"))
        evidence = {
            "runtime_effects": False, "runner_sha256": runner_sha,
            "project": diagnostic["project"], "label": LABEL, "ram_bytes": RAM_BYTES, "disk_bytes": DISK_BYTES,
            "slots_available": diagnostic.get("slots_available"), "load1": cpu_memory.get("load1"),
            "limits": {k: cpu_memory.get(k) for k in ("max_load1", "min_available_memory_bytes")},
            "uncommitted_ram_bytes": ram.get("uncommitted_bytes"),
            "blockers": blockers, "storage_status": storage_status,
            **({'storage_reason': storage["reason"]} if isinstance(storage.get("reason"), str) else {}),
            "can_attempt_admission": preview["status"] == "READY",
            "submission_can_attempt_admission": submission.get("can_attempt_admission"),
            "reservation_created": False, "observed_epoch": observed,
            "valid_until_epoch": observed + TTL_SECONDS,
            "cpu_memory_headroom": cpu_memory, "ram_admission": ram,
        }
        if preview["status"] == "READY":
            launch.require(not blockers and storage_status == "READY" and
                           submission.get("can_attempt_admission") is True,
                           "Ready canary preview is contradictory")
            return {"schema": "omc-development-canary-probe/1", "status": "MATCH",
                    "reason": "CANARY_ADMISSION_READY", "evidence": evidence}
        if storage_status in {"UNAVAILABLE", "UNKNOWN"}:
            return {"schema": "omc-development-canary-probe/1", "status": "UNKNOWN",
                    "reason": "CANARY_STORAGE_PREVIEW_" + storage_status, "evidence": evidence}
        if blockers and set(blockers) <= WAIT_BLOCKERS | {"storage-budget", *gate.values()}:
            return {"schema": "omc-development-canary-probe/1", "status": "WAITING",
                    "reason": "WAIT_" + "_".join(blockers), "evidence": evidence}
        return {"schema": "omc-development-canary-probe/1", "status": "UNKNOWN",
                "reason": "UNRECOGNIZED_ADMISSION_BLOCKER", "evidence": evidence}
    except (KeyError, OSError, TypeError, ValueError, subprocess.SubprocessError) as error:
        return {"schema": "omc-development-canary-probe/1", "status": "UNKNOWN",
                "reason": "CANARY_ADMISSION_UNVERIFIED", "detail": str(error)[:200],
                "evidence": {"runtime_effects": False}}


def observe(*, now=time.time):
    try:
        catalog = launch.validate(launch.load(launch.DEFAULT))
        _, original_sha = _registered_runner(catalog)
        preview = launch.scratch_admission_preview(catalog, label=LABEL, ram_bytes=RAM_BYTES,
                                                   disk_bytes=DISK_BYTES, cwd=ROOT)
        observation = classify(preview, catalog, now=now())
        if observation["status"] != "UNKNOWN":
            launch.require(observation["evidence"]["runner_sha256"] == original_sha,
                           "Canary runner changed during observation")
        return observation
    except (OSError, KeyError, TypeError, ValueError, subprocess.SubprocessError) as error:
        return {"schema": "omc-development-canary-probe/1", "status": "UNKNOWN",
                "reason": "CANARY_ADMISSION_UNAVAILABLE", "detail": str(error)[:200],
                "evidence": {"runtime_effects": False}}
