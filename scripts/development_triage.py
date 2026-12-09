"""Join engineering estimates to unresolved conditions in the owner plan."""
from collections import Counter

from . import development_plan as plan


def triage(model, name=None):
    nodes = plan.model_check(model)
    resolved = plan.resolutions(model, name, nodes=nodes)
    ratings = {n["assesses"]: n for n in nodes.values() if n["type"] == "ResolutionAssessment"}
    designs = [n for n in nodes.values() if n["type"] == "VerificationPlan"]
    issues = {}
    for work in resolved["items"]:
        paths = {p["id"]: p for p in work["paths"]}
        for condition in work["conditions"]:
            alternatives = [paths[key] for key in condition["paths"]]
            if any(p["goalVerified"] for p in alternatives):
                continue
            uid = condition["id"]
            blocker = nodes[uid]
            finding = nodes[condition["diagnosis"]]
            issue = issues.setdefault(uid, {
                "id": uid, "label": blocker["label"], "owner": blocker["actor"],
                "needsUserDecision": blocker["needsUserDecision"], "diagnosis": finding["id"],
                "basisKind": finding["basisKind"], "symptom": finding["symptom"], "clearWhen": finding["clearWhen"],
                "asOf": finding["asOf"], "evidence": finding["evidence"], "workItems": [],
            })
            issue["workItems"].append({"id": work["work"], "relation": condition["relation"],
                                       "paths": condition["paths"]})

    work_ids = [w["work"] for w in resolved["items"]]
    for handoff in plan.repository_handoffs(model, work_ids, nodes):
        issues[handoff["id"]] = {
            "id": handoff["id"], "label": handoff["label"], "owner": handoff["ownerRepository"],
            "basisKind": "REPOSITORY_HANDOFF", "clearWhen": handoff["completion"], "evidence": handoff["evidence"],
            "workItems": [{"id": uid, "relation": "relatedWork"} for uid in handoff["relatedWork"] if uid in work_ids],
        }

    counts = {axis: Counter() for axis in ("checkDifficulty", "closureDifficulty")}
    source_ids = set()
    for issue in issues.values():
        affected_work = {w["id"] for w in issue["workItems"]}
        issue["verificationPlans"] = sorted(p["id"] for p in designs if issue["id"] in p["addresses"]
                                            and affected_work.intersection(p["relatedWork"]))
        source_ids.update(issue["evidence"])
        rating = ratings.get(issue["id"])
        state = "UNASSESSED"
        if rating:
            issue["assessment"] = rating
            source_ids.update(rating["evidence"])
            latest = max([issue.get("asOf", "")] + [nodes[k].get("observedOn", "") for k in issue["evidence"]])
            state = "REVIEW_REQUIRED" if rating["asOf"] < latest else "ASSESSED"
        issue["assessmentState"] = state
        for axis, counter in counts.items():
            counter[rating[axis] if state == "ASSESSED" else state] += 1
    return {"schema": "omc-development-triage/1", "scope": "OPEN_RECORDED_CONDITIONS_AND_HANDOFFS",
            "runtimeEffects": False, "total": len(issues), **counts,
            "items": sorted(issues.values(), key=lambda row: row["id"]),
            "sources": {uid: plan.source_projection(nodes[uid]) for uid in sorted(source_ids)}}
