"""Rank current batch routes from receipt-bound dispatch timing observations.

This module only changes a ready planner decision when every currently eligible
route has two recent, distinct, compatible successful samples. It neither
creates reservations nor submits work.
"""
from __future__ import annotations

import math
from statistics import median

from . import launch_phases, program_launch as launch

SELECTION_SCHEMA = "omc-launch-timing-selection/1"
MAX_AGE_SECONDS = 7 * 24 * 60 * 60


def _sha(value):
    return isinstance(value, str) and launch.SHA.fullmatch(value) is not None


def _timing(record, host, *, name, program_sha256, route_binding_sha256,
            host_uid, adapter, input_sha256, input_present, memory_bytes, now, expected_stdout_sha256):
    """Return measured seconds or the reason this stored run cannot be reused."""
    if record.get("schema") != "omc-program-run/1":
        return "MALFORMED_RECORD"
    if (record.get("status") != "SUCCEEDED" or type(record.get("returncode")) is not int
            or record["returncode"] != 0 or record.get("transport_error") is not None):
        return "UNSUCCESSFUL"
    if "lifecycle" in record:
        phases = record["lifecycle"].get("phases", {}) if isinstance(record["lifecycle"], dict) else {}
        collection = phases.get("result_collection") if isinstance(phases, dict) else None
        if not isinstance(collection, dict) or collection.get("status") != "COLLECTED":
            return "RESULT_COLLECTION_UNCONFIRMED"
        if record["lifecycle"].get("schema") == "omc-launch-lifecycle/2":
            stage = phases.get("archive_stage")
            if not isinstance(stage, dict) or stage.get("status") != "STAGED":
                return "ARCHIVE_STAGE_UNCONFIRMED"
            receipt = record.get("owner_receipt")
            task = receipt.get("task_result") if isinstance(receipt, dict) else None
            if isinstance(task, dict) and "state" in task and task["state"] != "success":
                return "OWNER_VERIFICATION_UNCONFIRMED"
        if launch_phases.needs_external_collection(record) and not launch_phases.collected(record, now):
            return "EXTERNAL_COLLECTION_UNCONFIRMED"
    request, plan = record.get("request"), record.get("plan")
    if not isinstance(request, dict) or not isinstance(plan, dict):
        return "MALFORMED_REQUEST_OR_PLAN"
    if request.get("program") != name or request.get("program_sha256") != program_sha256:
        return "PROGRAM_CHANGED"
    if plan.get("program") != request.get("program"):
        return "PLAN_PROGRAM_MISMATCH"
    if request.get("input_sha256") != input_sha256 or request.get("input_present") is not input_present:
        return "INPUT_CHANGED"
    if plan.get("memory_bytes") != memory_bytes:
        return "MEMORY_CHANGED"
    requested_route = request.get("on")
    if requested_route not in (None, host):
        return "REQUESTED_OTHER_ROUTE"
    request_binding = request.get("execution_binding_sha256")
    if not _sha(request_binding):
        return "MISSING_REQUEST_BINDING"
    if requested_route == host and request_binding != route_binding_sha256:
        return "REQUEST_BINDING_CHANGED"
    if (plan.get("selected") != host or record.get("node") != host
            or record.get("execution_host_uid") != host_uid
            or record.get("execution_owner") != adapter):
        return "EXECUTION_ROUTE_MISMATCH"
    if expected_stdout_sha256 is not None:
        if request.get("expected_stdout_sha256") != expected_stdout_sha256:
            return "OUTPUT_CONTRACT_CHANGED"
        lifecycle = record.get("lifecycle")
        phases = lifecycle.get("phases", {}) if isinstance(lifecycle, dict) else {}
        verification = phases.get("verification") if isinstance(phases, dict) else None
        if not isinstance(verification, dict) or verification.get("status") != "VERIFIED":
            return "OUTPUT_VERIFICATION_UNCONFIRMED"
        snapshot = phases.get("input_snapshot")
        if not isinstance(snapshot, dict) or (input_present and
                (snapshot.get("status") != "SNAPSHOTTED" or snapshot.get("input_sha256") != input_sha256)):
            return "INPUT_SNAPSHOT_CHANGED"
        if not input_present and snapshot.get("status") != "NOT_APPLICABLE":
            return "INPUT_SNAPSHOT_CHANGED"
        timing = record.get("verified_timing")
        schema = "omc-launch-verified-timing/1"
    else:
        timing = record.get("dispatch_timing")
        schema = launch.DISPATCH_TIMING_SCHEMA
    if not isinstance(timing, dict) or set(timing) != {
        "schema", "elapsed_seconds", "observed_at", "route_binding_sha256",
        *({"expected_stdout_sha256", "scope"} if expected_stdout_sha256 is not None else set())
    }:
        return "MISSING_VERIFIED_TIMING" if expected_stdout_sha256 is not None else "MISSING_DISPATCH_TIMING"
    elapsed = timing.get("elapsed_seconds")
    if (timing.get("schema") != schema or type(elapsed) not in (int, float)
            or not 0 < elapsed <= MAX_AGE_SECONDS
            or not _sha(timing.get("route_binding_sha256"))):
        return "MALFORMED_VERIFIED_TIMING" if expected_stdout_sha256 is not None else "MALFORMED_DISPATCH_TIMING"
    if expected_stdout_sha256 is not None and timing.get("expected_stdout_sha256") != expected_stdout_sha256:
        return "OUTPUT_CONTRACT_CHANGED"
    if timing["route_binding_sha256"] != route_binding_sha256:
        return "ROUTE_BINDING_CHANGED"
    if expected_stdout_sha256 is not None:
        try:
            reconstructed = launch.verified_total_timing(lifecycle, timing["observed_at"], route_binding_sha256,
                                                         expected_stdout_sha256)
        except (ValueError, KeyError, TypeError):
            return "OUTPUT_VERIFICATION_UNCONFIRMED"
        if reconstructed != timing:
            return "VERIFIED_PHASES_CHANGED"
    observed_at = timing.get("observed_at")
    if not (type(observed_at) in (int, float)
            and now - MAX_AGE_SECONDS <= observed_at <= now):
        return "STALE_SAMPLE"
    return float(elapsed)


def choose(catalog, name, decision, records, *, input_sha256, input_present, now,
           expected_stdout_sha256=None):
    """Attach timing evidence and optionally reorder an existing batch decision."""
    launch.require(name in catalog["programs"], "Program not registered")
    program = catalog["programs"][name]
    launch.require(program["kind"] == "batch", "Timing selection requires a batch program")
    launch.require(isinstance(decision, dict) and decision.get("program") == name
                   and isinstance(decision.get("candidates"), list), "Planner decision does not match program")
    launch.require(isinstance(records, list) and len(records) <= launch.MAX_TIMING_RUNS, "Timing records exceed bound")
    launch.require(_sha(input_sha256) and type(input_present) is bool,
                   "Input identity is unavailable")
    launch.require(expected_stdout_sha256 is None or _sha(expected_stdout_sha256),
                   "Expected stdout contract is unavailable")
    launch.require(type(now) in (int, float) and math.isfinite(now), "Invalid timing selection time")

    result = dict(decision)
    eligible = [row["node"] for row in result["candidates"]
                if isinstance(row, dict) and row.get("eligible") is True
                and isinstance(row.get("node"), str)]
    original_selected = result.get("selected")
    if result.get("status") == "READY":
        launch.require(original_selected in eligible, "Ready planner selected an ineligible route")
    elif result.get("status") == "WAITING":
        launch.require(original_selected is None and not eligible, "Waiting planner has a route")
    else:
        launch.require(False, "Unknown planner decision status")
    routes = {
        host: {
            "status": "NO_MATCHING_SAMPLES",
            "sample_run_ids": [],
            "rejected": [],
        }
        for host in eligible
    }
    selection = {
        "schema": SELECTION_SCHEMA,
        "applied": False,
        "reason": "NO_ELIGIBLE_CANDIDATES" if not eligible else "INCOMPLETE_ROUTE_COVERAGE",
        "original_selected": original_selected,
        "original_selection_policy": result.get("selection_policy"),
        "current_eligible_routes": eligible,
        "unit": "seconds",
        "timing_scope": ("VERIFIED_TOTAL_SECONDS" if expected_stdout_sha256 is not None
                         else "DISPATCH_SECONDS"),
        "routes": routes,
    }
    if not eligible:
        result["timing_selection"] = selection
        return result

    program_sha256 = launch.digest(program)
    route_bindings = {host: launch.execution_binding(catalog, name, host) for host in eligible}
    samples = {host: [] for host in eligible}
    seen_ids = set()
    for index, record in enumerate(records):
        if not isinstance(record, dict):
            continue
        host, run_id = record.get("node"), record.get("run_id")
        if not isinstance(host, str) or host not in routes:
            continue
        if not isinstance(run_id, str) or not launch.NAME.fullmatch(run_id):
            routes[host]["rejected"].append({"record_index": index, "reason": "INVALID_RUN_ID"})
            continue
        if run_id in seen_ids:
            routes[host]["rejected"].append({"run_id": run_id, "reason": "DUPLICATE_RUN_ID"})
            continue
        seen_ids.add(run_id)
        value = _timing(
            record, host, name=name, program_sha256=program_sha256,
            route_binding_sha256=route_bindings[host],
            host_uid=catalog["nodes"][host]["uid"],
            adapter=catalog["nodes"][host]["adapter"],
            input_sha256=input_sha256, input_present=input_present,
            memory_bytes=result["memory_bytes"], now=now,
            expected_stdout_sha256=expected_stdout_sha256,
        )
        if isinstance(value, str):
            routes[host]["rejected"].append({"run_id": run_id, "reason": value})
        else:
            phases = launch_phases.phase_seconds(record, route_bindings[host], now - MAX_AGE_SECONDS)
            samples[host].append((run_id, value, phases))

    verified = expected_stdout_sha256 is not None
    metric = "median_verified_total_seconds" if verified else "median_dispatch_seconds"
    policy = "MEASURED_VERIFIED_TOTAL_MEDIAN" if verified else "MEASURED_DISPATCH_MEDIAN"
    complete = True
    for host in eligible:
        rows = samples[host]
        routes[host]["sample_run_ids"] = sorted(run_id for run_id, _, _ in rows)
        if len(rows) >= 2:
            routes[host]["status"] = "MEASURED"
            routes[host][metric] = median(value for _, value, _ in rows)
            breakdown = {}
            for phase in ("archive_stage", "owner_dispatch", "result_collection", "verification", "external_collection"):
                measured = [(uid, phases[phase]) for uid, _, phases in rows if phase in phases]
                if len(measured) >= 2:
                    breakdown[phase] = {"median_seconds": median(seconds for _, seconds in measured),
                                        "sample_run_ids": sorted(uid for uid, _ in measured)}
            routes[host]["coordinator_phases"] = breakdown
        else:
            routes[host]["status"] = "INSUFFICIENT_SAMPLES" if rows else "NO_MATCHING_SAMPLES"
            complete = False
    if not complete:
        result["timing_selection"] = selection
        return result

    # Use the combined cost only when all comparable samples include the external stage.
    # The dispatch already includes native execution and transport.
    costs = [phases for rows in samples.values() for _, _, phases in rows]
    if (all("archive_stage" in phases for phases in costs)
            and len({"external_collection" in phases for phases in costs}) == 1):
        metric = "median_staged_verified_total_seconds" if verified else "median_staged_dispatch_seconds"
        policy = "MEASURED_STAGED_VERIFIED_TOTAL_MEDIAN" if verified else "MEASURED_STAGED_DISPATCH_MEDIAN"
        selection["timing_scope"] = "STAGE_PLUS_" + selection["timing_scope"]
        if "external_collection" in costs[0]:
            selection["timing_scope"] += "_PLUS_EXTERNAL_COLLECTION"
        for host, rows in samples.items():
            routes[host][metric] = median(value + phases["archive_stage"] + phases.get("external_collection", 0)
                                          for _, value, phases in rows)
    lowest = min(routes[host][metric] for host in eligible)
    tied = [host for host in eligible if routes[host][metric] == lowest]
    selected = tied[0]
    reason = policy
    if len(tied) > 1:
        tied_rows = (row for row in result["candidates"] if row["node"] in tied)
        selected = (original_selected if original_selected in tied
                    else min(tied_rows, key=lambda row: launch.candidate_rank(catalog, row))["node"])
        reason = "MEASURED_TIE_DEFAULT_RANK"
    selection.update(applied=True, reason=reason)
    selected_route = next(row for row in result["candidates"] if row["node"] == selected)
    result.update(selected=selected, selection_policy=policy,
                  admission_preview=launch.admission_preview(selected_route),
                  timing_selection=selection)
    return result
