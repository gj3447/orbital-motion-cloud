"""Read-only readiness check for comparing one registered batch program by route.

This module deliberately has no submission, reservation, or execution path.
It asks the existing program-launch planner about every profile of exactly one
registered program, then separates executable profiles from profiles proven to
be on distinct physical hosts.
"""
from __future__ import annotations

import math
import re
import time

from . import cluster_owner, program_launch


def physical_host_uid(node):
    """Return a declared physical host identity or leave the mapping unknown.

    A catalog node UID is an execution identity. It can name a VM, WSL guest,
    container, or physical machine, so it cannot be used as a physical-host
    fallback. `physical_host_uid` is the catalog's explicit identity binding.
    """
    value = node.get("physical_host_uid")
    if not isinstance(value, str) or not re.fullmatch(r"(?:ailab:)?host:[^\s:]+", value):
        return None
    return value


def _fresh(observation, checked_at):
    if not isinstance(observation, dict):
        return False
    at, ttl = observation.get("at"), observation.get("ttl")
    return (type(at) in (int, float) and math.isfinite(at) and
            type(ttl) is int and 1 <= ttl <= 30 and
            0 <= checked_at - at <= ttl)


def comparison_routes(catalog, name, memory=None, *, planner=program_launch.plan):
    """Assess all profiles for a same-program paired-route comparison.

    `planner` is normally :func:`program_launch.plan`. Tests may pass a pure
    planner with the same `catalog, name, memory, on` calling convention.
    """
    catalog = program_launch.validate(catalog)
    program_launch.require(name in catalog["programs"], "Program not registered")
    program = catalog["programs"][name]
    program_launch.require(program["kind"] == "batch", "Comparison requires a registered batch program")

    # `on=None` is intentional. A caller cannot turn this into a selected-node
    # availability check while calling it a route-level comparison.
    plan = planner(catalog, name, memory=memory, on=None)
    program_launch.require(isinstance(plan, dict) and plan.get("program") == name and
                           isinstance(plan.get("candidates"), list), "Planner did not return this program's candidates")
    returned = {row.get("node"): row for row in plan["candidates"] if isinstance(row, dict)}
    expected = set(program["profiles"])
    program_launch.require(set(returned) == expected and len(plan["candidates"]) == len(expected), "Planner did not assess every registered program profile")
    program_launch.require(plan.get("reservation_created") is False,
                           "Planner reservation state is not explicitly empty")
    checked_at = time.time()

    routes, known_physical = [], set()
    for node_name in sorted(expected):
        planned, node = returned[node_name], catalog["nodes"][node_name]
        row = {"node": node_name, "host_uid": node["uid"], "adapter": node["adapter"],
               "physical_host_uid": physical_host_uid(node), "eligible": False, "reason": None}
        observation = planned.get("observation")
        if isinstance(observation, dict):
            row["observed_at_epoch"] = observation.get("at")
            row["ttl_seconds"] = observation.get("ttl")
        if planned.get("host_uid") != node["uid"]:
            row["reason"] = "HOST_IDENTITY_MISMATCH"
        elif planned.get("eligible") is not True:
            row["reason"] = planned.get("reason") or "PLANNER_INELIGIBLE"
            refusal = planned.get("owner_admission")
            if (node["adapter"] == "cluster-job" and planned.get("eligible") is False
                    and "observation" not in planned and cluster_owner.interpreter_refused(row["reason"], refusal)):
                row["owner_admission"] = dict(cluster_owner.INTERPRETER_REFUSAL)
        elif not isinstance(observation, dict) or observation.get("reservation") is not False:
            row["reason"] = "RESERVATION_PRESENT_OR_UNKNOWN"
        elif not _fresh(observation, checked_at):
            row["reason"] = "STALE_OBSERVATION"
        elif row["physical_host_uid"] is None:
            row["reason"] = "PHYSICAL_HOST_UNKNOWN"
        else:
            row["eligible"] = True
            known_physical.add(row["physical_host_uid"])
        routes.append(row)

    status = "TWO_PHYSICAL_ROUTES" if len(known_physical) >= 2 else "INSUFFICIENT_PHYSICAL_ROUTES"
    return {"schema": "omc-comparison-routes/1", "program": name, "memory_bytes": memory if memory is not None else program["memory_bytes"],
            "checked_at_epoch": checked_at, "status": status, "reservation_created": False,
            "eligible_physical_hosts": sorted(known_physical), "catalog_sha256": program_launch.digest(catalog),
            "routes": routes,
            "scope": "registered same-program profile readiness only; no execution, package equivalence, owner admission, or HOH scope certification"}
