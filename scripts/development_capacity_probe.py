"""Read the fixed HOH workload's WSL storage preview without requesting a new measurement."""
import json
import math
import subprocess
import sys
import time

from . import cluster_owner, program_launch as launch

PROGRAM = "hoh-feedback-browser"
NODE = "windows-metahumo-wsl"
MEMORY_BYTES = 3 * launch.GIB
DISK_BYTES = 2 * launch.GIB
FIXED_INPUT_SHA256 = "c665103028671d1cbc7f2f8ce86d62e2bd5388f2d929e840c16a9d79698328c3"
REFERENCE_RUN = "w08-feedback-cancel-20261123-02"


def _result(status, reason, evidence=None):
    return {"status": status, "reason": reason, "evidence": evidence or {}}


def _duration(value):
    return type(value) in (float, int) and math.isfinite(value) and value >= 0


def classify(plan, catalog, input_sha256, *, now, elapsed):
    """Bind the planner's answer to the input, exact registered owner and native disk budget."""
    require = launch.require
    try:
        node = catalog["nodes"][NODE]
        program = catalog["programs"][PROGRAM]
        require(node["uid"] == "host:" + NODE and node["authority"] == "Dimension Walker" and
                node["adapter"] == "cluster-job" and node["disk_request_version"] == 1 and
                NODE in program["profiles"] and min(program["max_disk_bytes"], node["max_run_bytes"]) == DISK_BYTES,
                "Registered WSL owner or disk contract changed")
        require(input_sha256 == FIXED_INPUT_SHA256 and plan["schema"] == "omc-program-plan/1" and
                plan["program"] == PROGRAM and type(plan["memory_bytes"]) is int and plan["memory_bytes"] == MEMORY_BYTES and
                plan["catalog_sha256"] == launch.digest(catalog) and plan["reservation_created"] is False and
                _duration(now) and _duration(elapsed), "Fixed input or capacity plan changed")
        row, = plan["candidates"]
        require(row["node"] == NODE and row["host_uid"] == node["uid"], "Capacity route changed")
        ready = plan["status"] == "READY"
        preview = plan["admission_preview"]["status"]
        if ready:
            ticket = launch.run_ticket(catalog, PROGRAM, NODE, MEMORY_BYTES, input_sha256, True, None)
            require(plan["selected"] == NODE and row["eligible"] is True and
                    launch.digest(plan["run_ticket"]) == launch.digest(ticket),
                    "Selected route or ticket differs")
            observation = row["observation"]
            expected = {key: node[key] for key in ("policy_sha256", "runner_sha256", "python_sha256")}
            require(observation["owner_identity"] == {**expected, "host_uid": node["uid"]} and
                    observation["reservation"] is False and _duration(observation["at"]) and
                    type(observation["ttl"]) is int and 1 <= observation["ttl"] <= 30 and
                    0 <= now - observation["at"] <= observation["ttl"], "Owner observation differs or expired")
            storage = observation["retained_storage"]
        else:
            require(plan["status"] == "WAITING" and plan["selected"] is None and row["eligible"] is False and
                    "run_ticket" not in plan and preview == "NO_SELECTED_ROUTE" and
                    row.get("reason") == "Retained owner storage budget",
                    "No current owner capacity verdict")
            storage = row["owner_admission"]["retained_storage"]
        require(storage["schema"] == "omc-retained-storage-preflight/1" and type(storage["requested_disk_bytes"]) is int and
                storage["requested_disk_bytes"] == DISK_BYTES, "Wrong capacity request")
        evidence = {"program_sha256": launch.digest(program), "execution_binding_sha256": launch.execution_binding(catalog, PROGRAM, NODE),
                    "host_uid": node["uid"], "policy_sha256": node["policy_sha256"], "input_sha256": input_sha256,
                    "reservation_created": False, "plan_status": plan["status"], "admission_preview": preview,
                    "retained_storage": storage}
        if ready and storage["status"] == "NEEDS_OWNER_MEASUREMENT":
            require(preview == "RECHECK_REQUIRED", "Contradictory measurement request")
            return _result("WAITING", "NEEDS_OWNER_MEASUREMENT", evidence)
        age = storage["observation_age_seconds"]
        require(_duration(age), "Missing complete retained sample")
        # The native preview already included time from status observation to planning.
        # At readback, charge the remaining time or, for a refusal, the entire CLI call.
        extra = elapsed
        if ready:
            delay = storage["status_observation_elapsed_seconds"]
            require(_duration(delay) and delay <= age and delay <= now - observation["at"],
                    "Invalid retained sample time")
            extra = max(0, now - observation["at"] - delay)
        require(age + extra <= cluster_owner.RETAINED_STORAGE_OBSERVATION_TTL_SECONDS, "Retained sample expired")
        used, limit, reserved = (storage[key] for key in ("retained_bytes", "retained_limit_bytes", "reserved_disk_bytes"))
        require(all(type(n) is int and n >= 0 for n in (used, limit, reserved)), "Incomplete retained accounting")
        free = max(0, limit - used - reserved)
        require(type(storage["available_bytes"]) is int and storage["available_bytes"] == free, "Capacity arithmetic differs")
        if ready:
            require(preview == "PREVIEW_FITS" and storage["status"] == "FITS" and free >= DISK_BYTES,
                    "Unconfirmed capacity fit")
            evidence["valid_until_epoch"] = min(observation["at"] + observation["ttl"],
                                                now + cluster_owner.RETAINED_STORAGE_OBSERVATION_TTL_SECONDS - age - extra)
            return _result("MATCH", "FITS", evidence)
        require(storage["status"] == "BLOCKED" and free < DISK_BYTES, "Unconfirmed retained capacity refusal")
        return _result("WAITING", "BLOCKED", evidence)
    except (KeyError, ValueError, TypeError, AttributeError) as error:
        return {**_result("UNKNOWN", "CAPACITY_PLAN_UNVERIFIED"), "detail": str(error)[:200]}


def observe():
    try:
        catalog = launch.validate(launch.load(launch.DEFAULT))
        directory = launch.run_directory(launch.DEFAULT.parent / "runs", REFERENCE_RUN, create=False)
        input_path = directory / "input"
        def input_digest():
            return launch.sha(launch.workload_input(catalog["programs"][PROGRAM], input_path))
        expected = input_digest()
        launch.require(expected == FIXED_INPUT_SHA256, "Fixed HOH input unavailable")
        started = time.monotonic()
        result = subprocess.run([sys.executable, "-B", str(launch.ROOT / "cli.py"), "launch", "plan", PROGRAM,
                                 "--on", NODE, "--memory", "3G", "--input", str(input_path)],
                                cwd=launch.ROOT, capture_output=True, timeout=45)
        launch.require(len(result.stdout) <= 1024**2 and input_digest() == expected, "Capacity plan input changed")
        plan = json.loads(result.stdout)
        launch.require((result.returncode, plan["status"]) in {(0, "READY"), (2, "WAITING")}, "Capacity planner unavailable")
        return classify(plan, catalog, expected, now=time.time(), elapsed=time.monotonic() - started)
    except (OSError, KeyError, ValueError, TypeError, subprocess.SubprocessError) as error:
        return {**_result("UNKNOWN", "CAPACITY_PLAN_UNAVAILABLE"), "detail": str(error)[:200]}
