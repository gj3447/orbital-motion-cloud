"""Project the owner-local delivery graph into a single read-only work plan."""
from collections import Counter
from html import escape

from . import development_plan as plan


def dependency_layers(works):
    """Keep parallel branches together and retain each work's transitive prerequisites."""
    ancestors = {}
    layers = []
    while len(ancestors) < len(works):
        layer = [w for w in works if w["id"] not in ancestors and all(p in ancestors for p in w["dependsOn"])]
        plan.require(layer, "Work dependencies do not form a DAG")
        layers.append([w["id"] for w in layer])
        for work in layer:
            parents = work["dependsOn"]
            ancestors[work["id"]] = set(parents).union(*(ancestors[p] for p in parents))
    return layers, ancestors


def roadmap(model, root=plan.ROOT):
    nodes = plan.model_check(model)
    header, = (n for n in nodes.values() if n["type"] == "Plan")
    works = sorted((nodes[k] for k in header["workItems"]), key=lambda w: w["ordinal"])
    layers, ancestors = dependency_layers(works)
    plan.verify_sources(model, root)
    delegations = plan.delegated_work(nodes, root)
    criteria = {r["work"]: r for r in plan.acceptance(model, root=root, prepare_updates=True)["items"]}
    resolved = plan.resolutions(model, nodes=nodes) if "ResolutionPath" in model["@context"] else None
    resolutions = {r["work"]: r for r in resolved["items"]} if resolved else {}
    observations = {n["observes"]: n for n in nodes.values() if n["type"] == "StatusObservation"}

    items = []
    paths = {}
    steps = {}
    outputs = {}
    evidence = set(header["derivedFrom"])
    for work in works:
        uid = work["id"]
        scope = resolutions.get(uid, {"conditions": [], "paths": []})
        obs = observations.get(uid)
        criterion = criteria[uid]
        output = nodes[work["expectsOutput"]]
        outputs[output["id"]] = {**output, "consumedBy": [w["id"] for w in works if output["id"] in w["requiresOutput"]]}
        conditions = []
        for condition in scope["conditions"]:
            diagnosis = nodes[condition["diagnosis"]]
            conditions.append({**condition, "owner": nodes[condition["id"]]["actor"],
                               "nextCheck": diagnosis["nextCheck"], "evidence": diagnosis["evidence"]})
            evidence.update(diagnosis["evidence"])
        items.append({
            **{k: work[k] for k in ("id", "ordinal", "label", "assignedTo", "executionClass", "realizes", "dependsOn",
                                    "requiresOutput", "expectsOutput", "inputContract", "targetPaths", "budget",
                                    "onFailure", "stopWhen", "userDecision", "derivedFrom", "evidence")},
            "delegatesTo": work.get("delegatesTo", []), "implementationUnits": work.get("implementationUnits", []),
            "acceptance": {**criterion, "negativeCases": nodes[work["acceptance"]]["negativeCases"]},
            "observation": {k: obs[k] for k in ("id", "observedOn", "progress", "summary", "evidence")} if obs else None,
            "conditions": conditions, "activePaths": [p["id"] for p in scope["paths"]],
        })
        evidence.update(work["derivedFrom"] + work["evidence"])
        if obs:
            evidence.update(obs["evidence"])
        for key in ("proof", "previousProof"):
            if key in criterion:
                evidence.add(criterion[key])
        for path in scope["paths"]:
            paths[path["id"]] = {"forWork": uid, **{k: path[k] for k in ("label", "addresses", "goal", "steps", "evidence")}}
            evidence.update(path["evidence"])
            for step_id in path["steps"]:
                if step_id not in steps:
                    step = resolved["steps"][step_id]
                    steps[step_id] = {**step, "workItems": []}
                    evidence.update(step["evidence"])
                memberships = steps[step_id]["workItems"]
                if uid not in memberships:
                    memberships.append(uid)

    units = {n["id"]: n for n in nodes.values() if n["type"] == "ImplementationUnit"}
    handoffs = plan.repository_handoffs(model, header["workItems"], nodes)
    definitions = {uid: nodes[uid] for w in works for uid in w["realizes"]}
    for definition in definitions.values():
        evidence.update(definition["derivedFrom"])
    for row in [*units.values(), *handoffs]:
        evidence.update(row["evidence"])
    owners = {}
    for role in (n for n in nodes.values() if n["type"] == "RoleBoundary"):
        owner = nodes[role["owner"]]
        owners[owner["id"]] = {**owner, "roleBoundary": {
            k: role[k] for k in ("id", "checkout", "responsibilities", "excludes", "derivedFrom")}}
        evidence.update(role["derivedFrom"])
    finals = []
    terminal_ids = header.get("terminalOutputs", [uid for uid, out in outputs.items() if not out["consumedBy"]])
    for output_id in terminal_ids:
        producer = outputs[output_id]["expectedProducer"]
        finals.append({"output": output_id, "producer": producer,
                       "prerequisiteWork": [uid for layer in layers for uid in layer if uid in ancestors[producer]]})
    states = Counter(row["state"] for row in steps.values())
    continuation = {}
    if "continuationPolicy" in header:
        policy = nodes[header["continuationPolicy"]]
        continuation["continuationPolicy"] = {**policy, "transitions": [nodes[uid] for uid in policy["transitions"]]}
        evidence.update(policy["derivedFrom"])
    return {
        "schema": "omc-development-roadmap/1", "scope": "RECORDED_OWNER_PLAN", "runtimeEffects": False,
        "plan": {k: header[k] for k in ("id", "label", "scope", "authority", "attributedTo", "derivedFrom")},
        "latestWorkObservationDate": max((r["observation"]["observedOn"] for r in items if r["observation"]), default=None),
        "terminalOutputBasis": "DECLARED" if "terminalOutputs" in header else "DERIVED_FROM_HANDOFFS",
        **continuation,
        "dependencyLayers": layers, "terminalDeliverables": finals,
        "summary": {"workItems": len(works), "activeSteps": len(steps) if resolved else None,
                    "verifiedSteps": states["VERIFIED"] if resolved else None,
                    "exhaustedSteps": states["EXHAUSTED"] if resolved else None,
                    "remainingSteps": len(steps) - states["VERIFIED"] - states["EXHAUSTED"] if resolved else None,
                    "acceptanceStates": dict(Counter(v["state"] for v in criteria.values())),
                    "implementationStates": dict(Counter(u["implementationStatus"] for u in units.values()))},
        "frontier": resolved["frontier"] if resolved else None, "workItems": items, "outputs": outputs,
        "resolutionPaths": paths, "resolutionSteps": steps, "implementationUnits": units,
        "definitionsInPlan": definitions,
        "delegations": delegations,
        "owners": owners,
        "pendingRepositoryHandoffs": handoffs,
        "sources": {uid: {"sourceKind": nodes[uid]["sourceKind"], **plan.source_projection(nodes[uid])}
                    for uid in sorted(evidence)},
    }

def mermaid(view):
    """Draw producer-to-consumer work edges; rounded endpoints own terminal deliverables."""
    works = view["workItems"]
    keys = {work["id"]: f"w{i}" for i, work in enumerate(works, 1)}
    endpoints = {row["producer"] for row in view["terminalDeliverables"]}
    lines = ["flowchart LR"]
    for work in works:
        uid = work["id"]
        label = escape(" ".join((uid.rsplit(":", 1)[-1].upper() + " " + work["label"]).split()))
        shape = f'(["{label}"])' if uid in endpoints else f'["{label}"]'
        lines.append(f"  {keys[uid]}{shape}")
    for work in works:
        lines.extend(f"  {keys[parent]} --> {keys[work['id']]}" for parent in work["dependsOn"])
    return "\n".join(lines)
