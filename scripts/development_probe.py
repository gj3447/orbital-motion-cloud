"""Read-only recheck probes for development-plan resource gates.

Each probe records a point-in-time readiness judgment.  A matching result is
never an admission, reservation, execution approval, or acceptance result.
"""
from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys

from . import cluster_owner, comparison_routes, program_launch


ROOT = Path(__file__).resolve().parents[1]
CHECK_ID = "eval-wsl-3g"
PROGRAM = "hoh-feedback-browser"
MEMORY_BYTES = 3 * program_launch.GIB
ROUTES = frozenset({"inspect-eval-01", "windows-metahumo-wsl"})
EVALUATION_ROUTE = "inspect-eval-01"
EVALUATION_RESERVE_BYTES = 4 * program_launch.GIB
CLI_TIMEOUT_SECONDS = 45
MAX_OUTPUT_BYTES = 1024 * 1024


def _catalog_metadata():
    catalog = program_launch.validate(program_launch.load(program_launch.DEFAULT))
    program_launch.require(PROGRAM in catalog["programs"], "Fixed HOH program is not registered")
    program = catalog["programs"][PROGRAM]
    program_launch.require(program["kind"] == "batch" and ROUTES <= set(program["profiles"]),
                           "Fixed D05 comparison routes are unavailable")
    route_nodes = {name: catalog["nodes"][name] for name in ROUTES}
    program_launch.require(route_nodes[EVALUATION_ROUTE].get("reserve_bytes") == EVALUATION_RESERVE_BYTES,
                           "Evaluation route reserve differs from the D05 contract")
    program_launch.require(all(isinstance(node.get("physical_host_uid"), str)
                               for node in route_nodes.values()),
                           "Fixed D05 physical identities are unavailable")
    return {
        "catalog_sha256": program_launch.digest(catalog),
        "program_sha256": program_launch.digest(program),
        "route_bindings": {
            name: program_launch.execution_binding(catalog, PROGRAM, name)
            for name in sorted(ROUTES)
        },
        "route_identities": {
            name: {"host_uid": node["uid"], "physical_host_uid": node["physical_host_uid"]}
            for name, node in route_nodes.items()
        },
        "evaluation_reserve_bytes": EVALUATION_RESERVE_BYTES,
    }


def _read_compare_plan():
    """Use the registered read-only CLI with a bounded caller-side wait."""
    result = subprocess.run(
        [sys.executable, "-B", str(ROOT / "cli.py"), "launch", "compare-plan", PROGRAM,
         "--memory", "3G"],
        cwd=ROOT,
        capture_output=True,
        timeout=CLI_TIMEOUT_SECONDS,
        check=False,
    )
    program_launch.require(result.returncode in (0, 2), "Compare plan did not complete")
    program_launch.require(len(result.stdout) <= MAX_OUTPUT_BYTES, "Compare plan output exceeded bound")
    value = json.loads(result.stdout)
    expected = "TWO_PHYSICAL_ROUTES" if result.returncode == 0 else "INSUFFICIENT_PHYSICAL_ROUTES"
    program_launch.require(isinstance(value, dict) and value.get("status") == expected,
                           "Compare plan returned no verified route outcome")
    return value


def _evidence(compare, metadata):
    rows = compare.get("routes")
    program_launch.require(isinstance(rows, list), "Compare plan routes are unavailable")
    evidence = []
    for row in rows:
        program_launch.require(isinstance(row, dict), "Compare route is malformed")
        name = row.get("node")
        if name not in ROUTES:
            continue
        identity = metadata["route_identities"][name]
        program_launch.require(row.get("host_uid") == identity["host_uid"] and
                               row.get("physical_host_uid") == identity["physical_host_uid"],
                               "Compare route identity differs from the catalog")
        if row.get("eligible") is True or row.get("reason") == "MEMORY_RESERVE":
            at = compare.get("checked_at_epoch")
            program_launch.require(type(at) in (int, float) and comparison_routes._fresh(
                {"at": row.get("observed_at_epoch"), "ttl": row.get("ttl_seconds")}, at),
                "Compare route observation expired")
        detail = {}
        if "owner_admission" in row:
            refusal = row["owner_admission"]
            program_launch.require(row.get("adapter") == "cluster-job" and row.get("eligible") is False
                                   and row.get("observed_at_epoch") is None and row.get("ttl_seconds") is None
                                   and cluster_owner.interpreter_refused(row.get("reason"), refusal),
                                   "Inconsistent native interpreter refusal")
            detail = {"owner_refusal_code": refusal["code"], "next_owner_action": refusal["next_action"]}
        evidence.append({
            "node": name,
            "host_uid": row.get("host_uid"),
            "physical_host_uid": row.get("physical_host_uid"),
            "eligible": row.get("eligible"),
            "reason": row.get("reason"),
            "observed_at_epoch": row.get("observed_at_epoch"),
            "ttl_seconds": row.get("ttl_seconds"),
            "execution_binding_sha256": metadata["route_bindings"][name],
            **detail,
        })
    program_launch.require({row["node"] for row in evidence} == ROUTES and len(evidence) == len(ROUTES),
                           "Compare plan did not return both fixed routes")
    return sorted(evidence, key=lambda row: row["node"])


def evaluate(check_id):
    """Return one D05 route-readiness check without changing owner state."""
    if check_id != CHECK_ID:
        return {"schema": "omc-development-probe/1", "check_id": check_id, "status": "UNKNOWN",
                "reason": "UNKNOWN_CHECK_ID", "evidence": {"runtime_effects": False}}
    try:
        metadata = _catalog_metadata()
        compare = _read_compare_plan()
        program_launch.require(compare.get("schema") == "omc-comparison-routes/1" and
                               compare.get("program") == PROGRAM and
                               compare.get("memory_bytes") == MEMORY_BYTES and
                               compare.get("catalog_sha256") == metadata["catalog_sha256"] and
                               compare.get("reservation_created") is False,
                               "Compare plan differs from the fixed D05 contract")
        routes = _evidence(compare, metadata)
    except subprocess.TimeoutExpired:
        return {"schema": "omc-development-probe/1", "check_id": CHECK_ID, "status": "UNKNOWN",
                "reason": "COMPARE_PLAN_TIMEOUT", "evidence": {"runtime_effects": False}}
    except (OSError, KeyError, ValueError, TypeError) as error:
        return {"schema": "omc-development-probe/1", "check_id": CHECK_ID, "status": "UNKNOWN",
                "reason": "COMPARE_PLAN_UNVERIFIED", "detail": str(error)[:200],
                "evidence": {"runtime_effects": False}}

    eligible = [row for row in routes if row["eligible"] is True]
    parents = {row["physical_host_uid"] for row in eligible}
    missing = [row for row in routes if row["eligible"] is not True]
    known_waiting = {"MEMORY_RESERVE", "OWNER_BATCH_HEADROOM", "DISK_RESERVE", "OWNER_BUSY"}
    unknown_row = next((row for row in missing
                        if not row.get("owner_refusal_code") and
                        (not isinstance(row["reason"], str) or row["reason"] not in known_waiting)), None)
    if (compare.get("status") == "TWO_PHYSICAL_ROUTES" and
            len(eligible) == len(ROUTES) and len(parents) == len(ROUTES)):
        status, reason = "MATCH", "TWO_DISTINCT_ELIGIBLE_PHYSICAL_PARENTS"
    elif unknown_row is not None:
        status, reason = "UNKNOWN", unknown_row["reason"] or "ROUTE_OBSERVATION_UNAVAILABLE"
    elif any(row.get("owner_refusal_code") == "INTERPRETER_CHANGED" for row in missing):
        status, reason = "WAITING", "WAITING_INTERPRETER_REVISION"
    else:
        status = "WAITING"
        reason = (next((row["reason"] for row in missing if row["reason"] in known_waiting),
                       "PHYSICAL_ROUTE_COMPARISON_INCOMPLETE"))
    return {
        "schema": "omc-development-probe/1",
        "check_id": CHECK_ID,
        "status": status,
        "reason": reason,
        "evidence": {
            "runtime_effects": False,
            "program": PROGRAM,
            "memory_bytes": MEMORY_BYTES,
            "catalog_sha256": metadata["catalog_sha256"],
            "program_sha256": metadata["program_sha256"],
            "checked_at_epoch": compare.get("checked_at_epoch"),
            "comparison_status": compare.get("status"),
            "reservation_created": compare.get("reservation_created"),
            "evaluation_reserve_bytes": metadata["evaluation_reserve_bytes"],
            "routes": routes,
            **({"valid_until_epoch": min(row["observed_at_epoch"] + row["ttl_seconds"] for row in routes)}
               if status == "MATCH" else {}),
        },
    }
