"""Build the next development work packets from the owner graph and observe changes."""
import hashlib
import json
import re
import time
from datetime import datetime, timezone

from . import development_plan as plan

SCHEMA = "omc-development-loop/1"
FINGERPRINT_VERSION = 2
POLL_SECONDS = 30
UNCHANGED_LIMIT = 3
MAX_WAIT_SECONDS = 3600


def digest(value):
    raw = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(raw.encode()).hexdigest()


def read_probe(check_id):
    if check_id in {"d04-owner-route", "d04-feedback-worker"}:
        from .development_d04_probe import observe
        return observe(owner_route=check_id == "d04-owner-route")
    if check_id == "dev01-storage-canary-admission":
        from .development_canary_probe import observe
        return observe()
    if check_id == "hoh-deadline-worker":
        from .development_hoh_probe import observe
        return observe()
    if check_id == "wsl-retained-2g":
        from .development_capacity_probe import observe
        return observe()
    if check_id == "wsl-w08-rollout":
        from .development_capacity_probe import observe_original
        return observe_original()
    if check_id == "eval-wsl-3g":
        from .development_probe import evaluate
        return evaluate(check_id)
    raise ValueError("Unknown development probe")


def signal(observation, *, include_retained_capacity=True):
    """Compare the decision and its bindings, ignoring sample clocks and incidental Git commits."""
    evidence = observation.get("evidence", {})
    if observation["check"] in {"d04-owner-route", "d04-feedback-worker"}:
        fields = ("run_id", "expected_worker_sha256", "hoh_worker_sha256", "host_uid", "dispatch_mode",
                  "policy_sha256", "entrypoint_sha256", "worker_sha256")
        # Keep previously stored D04 cursors verifiable in their original field layout.
        if "observed_python_sha256" in evidence or "expected_python_sha256" in evidence:
            fields += ("enrolled_policy_sha256", "expected_python_sha256", "observed_python_sha256")
        if "request_review" in evidence:
            fields += ("request_review",)
        if "rollout_impact" in evidence:
            fields += ("rollout_impact",)
        return (observation["check"], observation["status"], observation["reason"],
                tuple(evidence.get(k) for k in fields))
    routes = [(r["node"], r.get("host_uid"), r.get("physical_host_uid"), r.get("execution_binding_sha256"),
               r.get("eligible"), r.get("reason")) for r in evidence.get("routes", [])]
    if observation["check"] == "hoh-deadline-worker" and observation.get("scoped_campaign"):
        issued = observation["scoped_campaign"]
        return (observation["check"], observation["status"], observation["reason"], issued["ledger_sha256"],
                issued["worker_revision"], issued["worker_sha256"], tuple(issued["issued_run_ids"]))
    if observation["check"] == "dev01-storage-canary-admission":
        return (observation["check"], observation["status"], observation["reason"],
                evidence.get("project"), evidence.get("runner_sha256"), evidence.get("ram_bytes"))
    if observation["check"] == "wsl-retained-2g":
        binding = (observation["check"], observation["status"], observation["reason"],
                   evidence.get("execution_binding_sha256"), evidence.get("input_sha256"))
        if not include_retained_capacity:
            return binding
        storage = evidence.get("retained_storage", {})
        return (*binding, tuple(storage.get(field) for field in ("retained_bytes", "retained_limit_bytes",
                                                                 "reserved_disk_bytes", "requested_disk_bytes")))
    if observation["check"] == "wsl-w08-rollout":
        return (observation["check"], observation["status"], observation["reason"],
                tuple(evidence.get(field) for field in ("execution_binding_sha256", "current_binding_sha256",
                    "record_status", "next_action", "route_status", "admission_preview", "route_reason")))
    return (observation["check"], observation["status"], observation["reason"],
            observation.get("main", {}).get("sha256"), observation.get("candidate", {}).get("sha256"),
            evidence.get("program_sha256"), routes)


def fingerprint(report):
    include_capacity = report.get("fingerprintVersion", 1) == FINGERPRINT_VERSION
    signals = {uid: signal(obs, include_retained_capacity=include_capacity)
               for uid, obs in report["observations"].items()}
    fields = [report["workItems"], report["steps"], report["repositoryHandoffs"],
              report["verifiedPrerequisites"], report["sources"], signals]
    if "continuation" in report:
        fields.extend([report["planId"], report["graphDigest"], report["continuation"]])
    return digest(fields)


def changes(before, after):
    def by_id(rows):
        return {row["id"]: row for row in rows}
    def changed_keys(old, new):
        return sorted(k for k in old.keys() | new.keys() if old.get(k) != new.get(k))
    def ready(report):
        return {row["id"] for row in report["steps"] if row["readiness"] == "READY"}
    return {"newlyReady": sorted(ready(after) - ready(before)),
            "changedSteps": changed_keys(by_id(before["steps"]), by_id(after["steps"])),
            "changedWorkItems": changed_keys(by_id(before["workItems"]), by_id(after["workItems"])),
            "changedHandoffs": changed_keys(by_id(before["repositoryHandoffs"]), by_id(after["repositoryHandoffs"])),
            "changedProofs": changed_keys(before["verifiedPrerequisites"], after["verifiedPrerequisites"]),
            "changedSources": changed_keys(before["sources"], after["sources"]),
            "changedObservations": changed_keys(
                {k: signal(v) for k, v in before["observations"].items()},
                {k: signal(v) for k, v in after["observations"].items()})}


def assess(model, name=None, *, probe=False, reader=read_probe, root=plan.ROOT):
    # Verify the pinned sources and the delivered output against their owner contracts.
    plan.verify_sources(model, root)
    plan.verify_delegations(model, root)
    remaining = plan.remaining(model, name)
    criteria = {item["work"]: item for item in plan.acceptance(model, name, root, prepare_updates=True)["items"]}
    nodes = {node["id"]: node for node in model["@graph"]}
    work_items = []
    for item in remaining["workItems"]:
        work = nodes[item["id"]]
        output = nodes[work["expectsOutput"]]
        work_items.append({
            **item, "owner": work["assignedTo"], "ownerRepository": nodes[work["assignedTo"]]["repository"],
            "targetPaths": work["targetPaths"], "delegatesTo": [
                {field: nodes[uid][field] for field in ("id", "graphPath", "externalPlan", "externalIds")}
                for uid in work.get("delegatesTo", [])],
            "inputContract": work["inputContract"], "requiresOutput": work["requiresOutput"],
            "requiredOutput": {"id": output["id"], "fields": output["requiredFields"]},
            "budget": work["budget"], "onFailure": work["onFailure"], "stopWhen": work["stopWhen"],
            "acceptance": criteria[work["id"]], "negativeCases": nodes[work["acceptance"]]["negativeCases"],
        })

    steps = []
    observations = {}
    review = []
    for row in remaining["steps"]:
        uid = row["id"]
        step = {**row, "workItems": [w["id"] for w in row["workItems"]],
                "paths": [path["id"] for path in row["paths"]],
                "owner": {**row["owner"], "repository": nodes[row["owner"]["id"]]["repository"]}}
        check = nodes[uid].get("resumeProbe")
        if check:
            step["resumeProbe"] = check
            if probe and row["readiness"] in {"WAITING_OWNER", "WAITING_RESOURCE"}:
                observation = reader(check)
                plan.require(observation["status"] in {"MATCH", "WAITING", "UNKNOWN"}, "Invalid probe status")
                observations[uid] = {"check": check, **observation}
        steps.append(step)

    # A later owner probe can take longer than an earlier resource observation's TTL.
    checked_at = time.time()
    for uid, observation in observations.items():
        if observation["status"] == "MATCH":
            expires = observation.get("evidence", {}).get("valid_until_epoch")
            if expires is not None and checked_at > expires:
                observation.update(status="UNKNOWN", reason="RESOURCE_OBSERVATION_EXPIRED")
            else:
                review.append(uid)
    # A shared predecessor gets one packet even when several work items depend on it.
    groups = remaining["groups"]
    frontier = sorted((row for row in steps if not row["unmet"]),
                      key=lambda row: (-len(row["workItems"]), row["id"]))
    handoffs = remaining["repositoryHandoffs"]
    due_outputs = [uid for uid, item in criteria.items() if item["state"] == "REVIEW_REQUIRED"]
    if groups["READY"]:
        state = "READY_FOR_OWNER_WORK"
    elif review:
        state = "REVIEW_OBSERVATION"
    elif due_outputs:
        state = "REVIEW_ACCEPTANCE"
    elif steps or handoffs:
        state = "AWAITING_EVIDENCE"
    else:
        state = "REVIEW_ACCEPTANCE"

    sources = dict(remaining["sources"])
    # An already verified predecessor can receive new proof without a change in readiness.
    verified = {}
    seen = set()
    parents = [path["goal"] for item in work_items for path in item["paths"]]
    while parents:
        uid = parents.pop()
        if uid in seen:
            continue
        seen.add(uid)
        predecessor = nodes[uid]
        parents.extend(predecessor.get("requiresStep", []))
        if predecessor["stepState"] == "VERIFIED":
            proof = predecessor["proof"]
            verified[uid] = proof
            sources[proof] = plan.source_projection(nodes[proof])
    result = {
        "schema": SCHEMA, "scope": [work["id"] for work in work_items], "probesEnabled": probe,
        "state": state, "graphDigest": digest(model), "groups": groups,
        "frontier": [row["id"] for row in frontier], "reviewSteps": review, "reviewOutputs": due_outputs,
        "workItems": work_items, "steps": steps, "repositoryHandoffs": handoffs,
        "progress": {"activeSteps":len(seen), "verifiedSteps":len(verified), "remainingSteps":len(steps),
                     "exhaustedSteps":sum(nodes[uid]["stepState"] == "EXHAUSTED" for uid in seen)},
        "verifiedPrerequisites": verified, "sources": sources, "observations": observations, "workloadsSubmitted": 0,
    }
    # A refreshed timestamp or drifting free memory must not wake the same blocked step.
    # When a signal matches, the full evidence is available for review in this report.
    result["fingerprintVersion"] = FINGERPRINT_VERSION
    result["stateFingerprint"] = fingerprint(result)
    return result


def bhgman_work(report):
    """Keep each acceptance criterion with its dependent work and the owner's next decision."""
    from . import omc_trinity
    catalog = omc_trinity.load()
    areas = omc_trinity.areas(catalog)
    work = [{key: item[key] for key in (
        "id", "label", "owner", "ownerRepository", "dependsOn", "requiresOutput", "delegatesTo", "inputContract", "targetPaths",
        "requiredOutput", "acceptance", "negativeCases", "budget", "onFailure", "stopWhen",
    )} for item in report["workItems"]]
    operating_areas = {}
    for item in work:
        item["operatingAreas"] = [area["id"] for area in areas if item["id"] in area.get("workItem", [])]
    linked = {uid for item in work for uid in item["operatingAreas"]}
    for area in areas:
        if area["id"] in linked:
            operating_areas[area["id"]] = {
                "label": area["label"], "question": area["question"], "decisionPart": area["decisionPart"],
                "controllerGroup": area["controllerGroup"], "program": area["program"],
                "parts": [{k: part[k] for k in ("id", "role", "path", "symbol")} for part in area["parts"]],
            }
    steps = {step["id"]: step for step in report["steps"]}
    frontier = []
    for uid in report["frontier"]:
        step = steps[uid]
        next_action = {
            "READY": "OWNER_WORK", "WAITING_USER": "USER_DECISION",
            "WAITING_OWNER": "OWNER_EVIDENCE", "WAITING_RESOURCE": "RESOURCE_EVIDENCE",
        }[step["readiness"]]
        if uid in report["reviewSteps"]:
            next_action = "REVIEW_OBSERVATION"
        frontier.append({
            **{key: step[key] for key in (
                "id", "label", "workItems", "owner", "readiness", "requires", "passCondition", "evidence",
            )},
            "nextAction": next_action, "resumeProbe": step.get("resumeProbe"),
            "observation": report["observations"].get(uid),
        })
    return {
        "schema": "omc-bhgman-work/1", "scope": report["scope"], "graphDigest": report["graphDigest"],
        "stateFingerprint": report["stateFingerprint"],
        "observedAt": report.get("observedAt"), "probesEnabled": report["probesEnabled"], "state": report["state"],
        "workItems": work, "frontier": frontier, "reviewOutputs": report["reviewOutputs"],
        "operatingAreas": operating_areas, "operatingCatalogDigest": digest(catalog),
        **({"progress":report["progress"]} if "progress" in report else {}),
        "deferred": [{key: step[key] for key in ("id", "label", "workItems", "owner", "unmet", "passCondition", "evidence")}
                     for step in report["steps"] if step["unmet"]],
        "verifiedPrerequisites": report["verifiedPrerequisites"],
        "repositoryHandoffs": report["repositoryHandoffs"], "sources": report["sources"],
        "workloadsSubmitted": report["workloadsSubmitted"],
    }


def previous_cursor(path):
    if path is None:
        return None
    with path.open("rb") as stream:
        raw = stream.read(2 * 1024**2 + 1)
    plan.require(len(raw) <= 2 * 1024**2, "Loop report too large")
    previous = json.loads(raw, object_pairs_hook=plan.unique_object)
    plan.require(isinstance(previous, dict) and previous.get("schema") == SCHEMA and
                 isinstance(previous.get("stateFingerprint"), str) and
                 re.fullmatch(r"[0-9a-f]{64}", previous["stateFingerprint"]), "Invalid prior loop report")
    if "continuation" in previous or "checkpointDigest" in previous:
        stored = {k: v for k, v in previous.items() if k != "checkpointDigest"}
        plan.require(previous.get("checkpointDigest") == digest(stored), "Continuation checkpoint digest differs")
    version = previous.get("fingerprintVersion", 1)
    plan.require(type(version) is int and version in (1, FINGERPRINT_VERSION),
                 "Invalid prior loop report fingerprint version")
    try:
        verified = fingerprint(previous) == previous["stateFingerprint"]
    except (AttributeError, KeyError, TypeError) as error:
        raise ValueError("Invalid prior loop report structure") from error
    plan.require(verified, "Prior loop report fingerprint differs")
    if version == 1:
        previous["fingerprintVersion"] = FINGERPRINT_VERSION
        previous["stateFingerprint"] = fingerprint(previous)
    return previous


def watch(observe, wait_seconds, previous=None, *, clock=time.monotonic, sleep=time.sleep, observation_limit=None, on_wait=None):
    """Stop on a relevant change, actionable result, time limit, or unchanged evidence."""
    plan.require(type(wait_seconds) is int and 0 <= wait_seconds <= MAX_WAIT_SECONDS,
                 f"Wait must be between 0 and {MAX_WAIT_SECONDS} seconds")
    deadline = clock() + wait_seconds
    observations = 0
    baseline = previous
    prior_loop = previous.get("loop", {}) if previous is not None else {}
    plan.require(isinstance(prior_loop, dict), "Invalid loop cursor counters")
    prior_rounds = prior_loop.get("observations", 1 if previous is not None else 0)
    prior_total = prior_loop.get("totalObservations", prior_rounds)
    unchanged = prior_loop.get("unchangedObservations", prior_rounds)
    plan.require(type(prior_total) is int and type(unchanged) is int and 0 <= unchanged <= prior_total,
                 "Invalid observation counters in loop cursor")
    if observation_limit is not None:
        plan.require(type(observation_limit) is int and observation_limit > 0, "Invalid cumulative observation limit")
        if prior_total >= observation_limit:
            return {**previous, "loop": {**prior_loop, "observations": 0, "stopReason": "OBSERVATION_BUDGET_EXHAUSTED"}}
    while True:
        result = observe()
        observations += 1
        if previous is not None:
            plan.require(set(previous.get("scope", [])) == set(result["scope"])
                         and previous.get("probesEnabled") is result["probesEnabled"], "Loop cursor scope or probe mode differs")
        if result.get("continuation", {}).get("complete") is True:
            if baseline is not None and result["stateFingerprint"] != baseline["stateFingerprint"]:
                result["changes"] = changes(baseline, result)
                unchanged = 0
            unchanged += 1
            reason = "PLAN_COMPLETE"
            break
        if baseline is not None and result["stateFingerprint"] != baseline["stateFingerprint"]:
            unchanged = 1
            result["changes"] = changes(baseline, result)
            reason = "EVIDENCE_CHANGED"
            break
        unchanged += 1
        if (previous is None or "continuation" in result) and result["state"] != "AWAITING_EVIDENCE":
            reason = result["state"]
            break
        baseline = result
        if observation_limit is not None and prior_total + observations >= observation_limit:
            reason = "OBSERVATION_BUDGET_EXHAUSTED"
            break
        if not wait_seconds:
            reason = "SAME_EVIDENCE" if previous else "SINGLE_OBSERVATION"
            break
        if unchanged >= UNCHANGED_LIMIT:
            reason = "UNCHANGED_LIMIT"
            break
        delay = deadline - clock()
        if delay <= 0:
            reason = "TIME_LIMIT"
            break
        if delay < POLL_SECONDS and result["probesEnabled"]:
            # Do not repeat a physical probe before the next observation interval.
            reason = "TIME_LIMIT"
            break
        if on_wait is not None:
            result["loop"] = {"stopReason": "POLLING", "observations": observations,
                              "totalObservations": prior_total + observations, "unchangedObservations": unchanged,
                              "waitSeconds": wait_seconds, "pollSeconds": POLL_SECONDS, "unchangedLimit": UNCHANGED_LIMIT}
            on_wait(result)
        sleep(min(delay, POLL_SECONDS))
    result["loop"] = {"stopReason": reason, "observations": observations,
                      "totalObservations": prior_total + observations, "unchangedObservations": unchanged,
                      "waitSeconds": wait_seconds, "pollSeconds": POLL_SECONDS,
                      "unchangedLimit": UNCHANGED_LIMIT}
    return result


def run(graph, name=None, *, probe=False, wait_seconds=0, after=None):
    previous = previous_cursor(after)

    def observe():
        model = plan.load(graph)
        if previous is not None:
            scope = {n["id"] for n in model["@graph"] if n["type"] == "WorkItem"
                     and (name is None or name in (n["id"], n["id"].removeprefix(plan.NS)))}
            plan.require(set(previous["scope"]) == scope and previous.get("probesEnabled") is probe,
                         "Loop cursor scope or probe mode differs")
        result = assess(model, name, probe=probe)
        plan.require(digest(plan.load(graph)) == result["graphDigest"],
                     "Development graph changed during observation; re-read the updated plan")
        result["observedAt"] = datetime.now(timezone.utc).isoformat()
        return result

    return watch(observe, wait_seconds, previous)
