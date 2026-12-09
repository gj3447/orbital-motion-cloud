"""Read the two owner-scoped verification designs. This module performs no device operations."""
import hashlib
import json
import re
from datetime import date
from pathlib import PurePosixPath
from urllib.parse import urlsplit

from . import development_plan as plan


BINDINGS = {
    "ORIGINAL_REQUEST": ("hostUid", "subjectKey", "subjectSha256", "inputSha256"),
    "FOCUSED_VITEST": ("hostUid", "subjectKey", "subjectSha256", "caseName", "caseTimeoutMs",
                       "preparationId", "packageLockSha256", "archiveSha256"),
}


def ordered_checks(goal, checks):
    """Walk prerequisites once, in their declared order, and reject cycles."""
    ordered = {}
    visiting = set()

    def visit(uid):
        plan.require(uid in checks, "Verification check belongs to a different plan")
        plan.require(uid not in visiting, "Verification check cycle")
        if uid in ordered:
            return
        visiting.add(uid)
        node = checks[uid]
        for dep in node["requiresCheck"]:
            visit(dep)
        visiting.remove(uid)
        ordered[uid] = node

    visit(goal)
    plan.require(len(ordered) == len(checks), "Unreachable verification check")
    return list(ordered.values())


def validate(nodes, context, used_sources):
    plans = {n["id"]: n for n in nodes.values() if n["type"] == "VerificationPlan"}
    checks = [n for n in nodes.values() if n["type"] == "VerificationCheck"]
    if not plans and not checks:
        return
    conditions = {n["observes"]: set(n.get("blockedBy", []) + n.get("verificationGaps", []) + n.get("historicalBlockers", []))
                  for n in nodes.values() if n["type"] == "StatusObservation"}
    for kind in ("VerificationPlan", "VerificationCheck"):
        plan.require(context.get(kind) == "dp:" + kind, "Verification type context")
    for field in ("goalCheck", "forVerification", "requiresCheck", "bindingSource", "relatedSteps"):
        plan.require(context.get(field) == {"@id": "dp:" + field, "@type": "@id"}, "Verification relation context")
    for row in [*plans.values(), *checks]:
        plan.require(isinstance(row.get("assignedTo"), str) and isinstance(row.get("attributedTo"), str)
                     and isinstance(row.get("evidence"), list) and row["evidence"], "Verification owner or evidence")
        used_sources.update(row["evidence"])
        guidance = row.get("guidance")
        plan.require(isinstance(guidance, list) and guidance and all(isinstance(url, str) and
                     urlsplit(url).scheme == "https" and urlsplit(url).hostname and not any(c.isspace() for c in url)
                     for url in guidance) and len(set(guidance)) == len(guidance), "Verification guidance")
    for row in checks:
        plan.require(isinstance(row.get("forVerification"), str) and row["forVerification"] in plans and
                     isinstance(row.get("requiresCheck"), list), "Verification membership or prerequisites")
        plan.require(all(isinstance(row.get(key), str) and row[key].strip()
                         for key in ("nextCheck", "completion", "onFailure", "recheckWhen")), "Verification check contract")
        fields = row.get("requiredFields")
        plan.require(isinstance(fields, list) and fields and all(isinstance(f, str) and f.strip() for f in fields)
                     and len(set(fields)) == len(fields), "Verification evidence fields")
    for row in plans.values():
        plan.require(isinstance(row.get("asOf"), str) and date.fromisoformat(row["asOf"]).isoformat() == row["asOf"],
                     "Verification design date")
        plan.require(row.get("status") == "PROPOSED" and row.get("runtimeEffects") is False, "Verification plan is advisory")
        plan.require(all(isinstance(row.get(f), list) and row[f] for f in ("relatedWork", "addresses", "relatedSteps"))
                     and isinstance(row.get("goalCheck"), str) and isinstance(row.get("bindingSource"), str),
                     "Verification plan relations")
        covered = [conditions.get(work, set()).intersection(row["addresses"]) for work in row["relatedWork"]]
        plan.require(all(covered) and set.union(*covered) == set(row["addresses"]), "Verification work and conditions differ")
        source = nodes[row["bindingSource"]]
        plan.require(source.get("sourceKind") == "OWNER_DOCUMENT" and source.get("sourceStatus") == "PINNED_BYTES"
                     and source["id"] in row["evidence"], "Verification subject needs pinned owner inputs")
        kind = row.get("verificationKind")
        plan.require(kind in BINDINGS, "Unknown verification kind")
        binding_fields = set(row).intersection(set().union(*BINDINGS.values()))
        plan.require(binding_fields == set(BINDINGS[kind]), "Wrong verification binding fields")
        for field in BINDINGS[kind]:
            value = row[field]
            if field.endswith("Sha256"):
                plan.require(isinstance(value, str) and re.fullmatch("[0-9a-f]{64}", value), "Verification digest")
            elif field == "caseTimeoutMs":
                plan.require(type(value) is int and value > 0, "Verification case timeout")
            else:
                plan.require(isinstance(value, str) and value.strip(), "Empty verification binding")
        if kind == "FOCUSED_VITEST":
            file, sep, line = row["subjectKey"].rpartition(":")
            plan.require(sep and file.endswith(".test.ts") and not PurePosixPath(file).is_absolute()
                         and ".." not in PurePosixPath(file).parts and re.fullmatch("[1-9][0-9]*", line),
                         "Verification case selector")
        plan.require(all(isinstance(row.get(f), str) and row[f].strip()
                         for f in ("budget", "inputContract", "successCondition")), "Verification plan contract")
        members = {c["id"]: c for c in checks if c["forVerification"] == row["id"]}
        ordered_checks(row["goalCheck"], members)


def binding_groups(nodes):
    groups = {}
    for node in nodes.values():
        if node["type"] == "VerificationPlan":
            groups.setdefault(node["bindingSource"], []).append(node)
    return groups


def match_bindings(raw, plans):
    packet = json.loads(raw, object_pairs_hook=plan.unique_object)
    expected = {n["id"]: {key: n[key] for key in ("verificationKind", *BINDINGS[n["verificationKind"]])}
                for n in plans}
    plan.require(isinstance(packet, dict) and packet.get("schema") == "omc-verification-inputs/1"
                 and packet.get("bindings") == expected, "Pinned verification subjects differ")
    observed = packet.get("observedOn")
    plan.require(isinstance(observed, str) and date.fromisoformat(observed).isoformat() == observed and
                 all(observed <= n["asOf"] for n in plans), "Verification inputs postdate the design")
    observations = packet.get("observations")
    plan.require(isinstance(observations, dict) and observations.keys() == expected.keys()
                 and all(isinstance(v, dict) and v for v in observations.values()), "Verification input observations differ")
    return packet


def focus(model, name=None, root=plan.ROOT):
    nodes = plan.model_check(model)
    plans = [n for n in nodes.values() if n["type"] == "VerificationPlan"]
    if name is not None:
        plans = [n for n in plans if name in (n["id"], n["id"].removeprefix(plan.NS+"verification:"))]
        plan.require(plans, "Unknown verification plan: " + name)
    sources = set()
    result = []
    groups = binding_groups(nodes)
    packets = {}
    for source_id in {n["bindingSource"] for n in plans}:
        source = nodes[source_id]
        raw = (root / source["path"]).read_bytes()
        plan.require(len(raw) == source["bytes"] and hashlib.sha256(raw).hexdigest() == source["sha256"],
                     "Verification input file changed")
        packets[source_id] = match_bindings(raw, groups[source_id])
    for row in plans:
        members = {n["id"]: n for n in nodes.values() if n["type"] == "VerificationCheck" and n["forVerification"] == row["id"]}
        ordered = ordered_checks(row["goalCheck"], members)
        states = [{k: nodes[uid][k] for k in ("id", "label", "stepState", "assignedTo", "completion")}
                  for uid in row["relatedSteps"]]
        packet = packets[row["bindingSource"]]
        result.append({**row, "relatedStepStates": states, "checks": ordered, "inputObservedOn": packet["observedOn"],
                       "recordedObservation": packet["observations"][row["id"]]})
        sources.update(row["evidence"])
        for check in ordered:
            sources.update(check["evidence"])
    return {"schema":"omc-focused-verification-plans/1", "scope":"DESIGN_AND_RECORDED_INPUTS",
            "runtimeEffects":False, "plans":result, "sources":{u:plan.source_projection(nodes[u]) for u in sorted(sources)}}
