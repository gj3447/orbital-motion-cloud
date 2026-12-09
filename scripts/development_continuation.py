"""Whole-plan completion gates and durable, owner-scoped continuation."""
from datetime import datetime, timezone
from functools import lru_cache
import json
from pathlib import Path
import subprocess
import time

from . import development_plan as plan
from . import development_loop as loop
from .memory_tier import atomic
from .program_launch import run_lock
from .resource_state import location

DEFAULT = location(plan.ROOT) / "ops/development-resume-loop/whole-plan.json"
ACTIONS = {"READY_FOR_OWNER_WORK": "OWNER_WORK", "REVIEW_OBSERVATION": "VALIDATE_OBSERVATION",
           "REVIEW_ACCEPTANCE": "REVIEW_OUTPUT", "AWAITING_EVIDENCE": "WAIT_FOR_CHANGE", "PLAN_COMPLETE": "END"}
ACCEPTED = {"OWNER_ACCEPTED", "LOCAL_PROPOSAL_VERIFIED"}


def validate_policy(header, nodes, context):
    expected = {"requiredCriteria": "AcceptanceCriterion", "requiredUnits": "ImplementationUnit",
                "requiredHandoffs": "RepositoryHandoff", "transitions": "LoopTransition"}
    for key in ("continuationPolicy", *expected, "reviewOwner"):
        plan.require(context.get(key) == {"@id": "dp:" + key, "@type": "@id"}, "Continuation IRI mapping: " + key)
    policies = [n for n in nodes.values() if n["type"] == "ContinuationPolicy"]
    plan.require(len(policies) == 1 and header.get("continuationPolicy") == policies[0]["id"], "Plan continuation policy")
    policy = policies[0]
    for key, kind in expected.items():
        plan.require(isinstance(policy.get(key), list) and set(policy[key]) == {
            n["id"] for n in nodes.values() if n["type"] == kind}, "Continuation coverage: " + key)
    rules = [nodes[uid] for uid in policy["transitions"]]
    plan.require(len(rules) == len(ACTIONS) and {r.get("onState"): r.get("nextAction") for r in rules} == ACTIONS
                 and all(isinstance(r.get("resumeWhen"), str) and r["resumeWhen"].strip() for r in rules),
                 "Continuation state transitions")
    # These describe the installed observer's limits. Per-work effect budgets stay with their owners.
    for key, value in (("pollSeconds", loop.POLL_SECONDS), ("unchangedLimit", loop.UNCHANGED_LIMIT),
                       ("maxWaitSeconds", loop.MAX_WAIT_SECONDS)):
        plan.require(type(policy.get(key)) is int and policy[key] == value, "Continuation observer limit: " + key)
    plan.require((policy.get("budgetRule"), policy.get("uncertainEffectRule")) ==
                 ("INHERIT_OWNER_LEDGER", "READ_ORIGINAL_OPERATION_ID"), "Owner budget and recovery contract")
    plan.require(policy.get("derivedFrom") and policy.get("attributedTo"), "Continuation policy provenance")


def decide(nodes, policy, report):
    """Close a condition with one verified applicable goal. Other branches can still advance."""
    plan.require(set(policy["requiredCriteria"]) == {w["acceptance"]["criterion"] for w in report["workItems"]}
                 and report["workItems"], "Incomplete whole-plan acceptance scope")
    pending_criteria, conditions, owner_reviews = [], [], []
    needed = set()
    exhausted_paths = set()
    @lru_cache(maxsize=None)
    def exhausted(uid):
        step = nodes[uid]
        return step["stepState"] == "EXHAUSTED" or any(exhausted(dep) for dep in step.get("requiresStep", ()))

    accepted = {w["id"] for w in report["workItems"] if w["acceptance"]["state"] in ACCEPTED}
    unfinished = [uid for uid in policy["requiredUnits"] if nodes[uid]["implementationStatus"] != "IMPLEMENTED"]
    unit_reviews = [{"id": uid, "work": nodes[uid]["implementsWork"], "owner": nodes[uid]["unitOwner"],
                     "completion": nodes[uid]["completion"], "targetPaths": nodes[uid]["targetPaths"],
                     "evidence": nodes[uid]["evidence"]}
                    for uid in unfinished if all(nodes[d]["implementationStatus"] == "IMPLEMENTED"
                                                  for d in nodes[uid].get("unitDependsOn", ()))]
    for work in report["workItems"]:
        paths = {p["id"]: p for p in work["paths"]}
        open_conditions = []
        for condition in work["conditions"]:
            options = [paths[uid] for uid in condition["pathIds"]]
            if any(nodes[path["goal"]]["stepState"] == "VERIFIED" for path in options):
                continue
            open_conditions.append(condition["id"])
            for path in options:
                if exhausted(path["goal"]):
                    exhausted_paths.add(path["id"])
                else:
                    needed.update(path["stepIds"])
        if open_conditions:
            conditions.append({"work": work["id"], "conditions": open_conditions})
        if work["id"] not in accepted:
            pending_criteria.append(work["acceptance"]["criterion"])
            if (not open_conditions and set(work["dependsOn"]) <= accepted
                    and not set(nodes[work["id"]].get("implementationUnits", ())).intersection(unfinished)):
                owner_reviews.append(work["id"])
    pending_handoffs = [u for u in policy["requiredHandoffs"] if nodes[u]["stepState"] != "VERIFIED"]
    ready = [u for u in report["groups"]["READY"] if u in needed]
    review = [u for u in report["reviewSteps"] if u in needed]
    owner_reviews = sorted(set(owner_reviews) | set(report["reviewOutputs"]))
    complete = not (pending_criteria or conditions or unfinished or pending_handoffs)
    if complete:
        state = "PLAN_COMPLETE"
    elif ready or unit_reviews:
        state = "READY_FOR_OWNER_WORK"
    elif review:
        state = "REVIEW_OBSERVATION"
    elif owner_reviews:
        state = "REVIEW_ACCEPTANCE"
    else:
        state = "AWAITING_EVIDENCE"
    rule, = (nodes[uid] for uid in policy["transitions"] if nodes[uid]["onState"] == state)
    return {"policy": policy["id"], "state": state, "transition": rule["id"], "nextAction": rule["nextAction"],
            "instruction": rule["label"], "resumeWhen": rule["resumeWhen"], "complete": complete,
            "budgetRule": policy["budgetRule"], "uncertainEffectRule": policy["uncertainEffectRule"],
            "readySteps": ready, "implementationReviews": unit_reviews, "reviewSteps": review, "reviewWork": owner_reviews,
            "waiting": {k: [u for u in ids if u in needed] for k, ids in report["groups"].items() if k != "READY"},
            "pendingCriteria": pending_criteria, "openConditions": conditions,
            "unfinishedUnits": unfinished, "pendingHandoffs": pending_handoffs, "exhaustedPaths": sorted(exhausted_paths)}


def advance(graph, checkpoint, *, probe=False, wait_seconds=0, observation_limit=None):
    """Run one bounded assessment and atomically publish it beside the previous cursor."""
    checkpoint = Path(checkpoint).absolute()
    plan.require(checkpoint.resolve() == checkpoint, "Expected a direct checkpoint path")
    checkpoint.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with run_lock(checkpoint.with_name(checkpoint.name + ".lock")):
        previous = loop.previous_cursor(checkpoint) if checkpoint.exists() else None
        if previous is not None:
            plan.require("continuation" in previous and previous.get("probesEnabled") is probe,
                         "Continue needs its own checkpoint with the original observation mode")
            if observation_limit is None:
                observation_limit = previous.get("observationLimit")
        def bound_model():
            model = plan.load(graph)
            nodes = plan.model_check(model)
            header, = (n for n in nodes.values() if n["type"] == "Plan")
            plan.require("continuationPolicy" in header, "Graph has no whole-plan continuation policy")
            if previous:
                plan.require(previous["planId"] == header["id"] and set(previous["scope"]) == set(header["workItems"]),
                             "Continue checkpoint plan or scope differs")
            return model, nodes, header

        first = bound_model()
        def observe():
            nonlocal first
            model, nodes, header = first or bound_model()
            first = None
            result = loop.assess(model, probe=probe)
            for item in result["workItems"]:
                work = nodes[item["id"]]
                item["reviewContractSha256"] = plan.review_contract_digest(work, nodes[work["expectsOutput"]],
                                                                          nodes[work["acceptance"]])
            decision = decide(nodes, nodes[header["continuationPolicy"]], result)
            result.update(planId=header["id"], continuation=decision, state=decision["state"])
            result["stateFingerprint"] = loop.fingerprint(result)
            plan.require(loop.digest(plan.load(graph)) == result["graphDigest"], "Plan changed during continuation")
            result["observedAt"] = datetime.now(timezone.utc).isoformat()
            return result
        def save(report):
            report["observationLimit"] = observation_limit
            report.pop("checkpointDigest", None)
            report["checkpointDigest"] = loop.digest(report)
            raw = (json.dumps(report, ensure_ascii=False) + "\n").encode()
            plan.require(len(raw) <= 2*1024**2, "Continuation checkpoint too large")
            atomic(checkpoint, raw)

        result = loop.watch(observe, wait_seconds, previous, observation_limit=observation_limit, on_wait=save)
        if (observation_limit is not None and result["loop"]["totalObservations"] >= observation_limit
                and not result["continuation"]["complete"]):
            result["loop"]["stopReason"] = "OBSERVATION_BUDGET_EXHAUSTED"
        save(result)
    return result


def local_inputs(graph, root=plan.ROOT):
    """Cheap wake-up hints. Every real round rechecks source bytes and published owner verdicts."""
    from . import omc_definitions
    paths = {Path(graph), root / "APOSTLE_MODULE.json", root / omc_definitions.MODEL}
    refs = {}
    try:
        model = plan.load(graph)
        plan.model_check(model)
        roles = {r["owner"]: r["checkout"] for r in model["@graph"] if r["type"] == "RoleBoundary"}
        for row in model["@graph"]:
            if row["type"] == "SourceArtifact" and row.get("sourceKind") == "OWNER_REVIEW":
                checkout = root / roles[row["reviewOwner"]]
                if checkout not in refs:
                    ref = subprocess.run(["git", "-C", str(checkout), "rev-parse", "--verify", "refs/remotes/origin/main"],
                                         capture_output=True, timeout=10)
                    refs[checkout] = ref.stdout if ref.returncode == 0 else None
            elif row["type"] == "SourceArtifact" and row.get("path"):
                paths.add(root / row["path"])
            elif row["type"] == "ExistingWork":
                paths.add(root / row["graphPath"])
            elif row["type"] == "WorkItem":
                paths.update(root / path for path in row["targetPaths"])
        definitions = omc_definitions.load(root)
        paths.update(root / row["path"] for row in definitions["@graph"] if row["type"] == "Source")
    except (OSError, KeyError, TypeError, ValueError, subprocess.SubprocessError):
        # Keep watching the model files when a publisher is partway through a revision.
        pass
    signature = []
    for path in sorted(paths):
        try:
            st = path.stat()
            signal = (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns, st.st_mode)
        except OSError:
            signal = None
        signature.append((path, signal))
    return signature, refs


def follow(graph, checkpoint, *, observation_limit=None):
    """Wait for local changes without spending observation rounds or repeating a handoff."""
    def cursor_signal():
        try:
            st = Path(checkpoint).stat()
            return st.st_ino, st.st_ctime_ns, st.st_size
        except OSError:
            return None

    prior_inputs = last = None
    repairing = False
    while True:
        inputs = local_inputs(graph), cursor_signal() if repairing else None
        if inputs != prior_inputs:
            busy = False
            try:
                report = advance(graph, checkpoint, observation_limit=observation_limit)
                packet = handoff(report, checkpoint)
            except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as error:
                busy = isinstance(error.__context__, BlockingIOError)
                packet = {"schema": "omc-plan-continuation/1", "checkpoint": str(checkpoint),
                          "state": "REVIEW_PLAN_INPUT", "detail": str(error)[:240], "workloadsSubmitted": 0}
            stamp = packet.get("stateFingerprint", packet.get("detail"))
            exhausted = packet.get("loop", {}).get("stopReason") == "OBSERVATION_BUDGET_EXHAUSTED"
            # On an input error, also wake up if another reader repairs the cursor.
            repairing = packet["state"] == "REVIEW_PLAN_INPUT"
            prior_inputs = None if busy else (inputs[0], cursor_signal() if repairing else None)
            if stamp != last or exhausted:
                yield packet
            if packet.get("complete") or exhausted:
                return
            last = stamp
        time.sleep(loop.POLL_SECONDS)


def handoff(report, checkpoint):
    """Compact owner packets; the complete scope, proof sources and counters remain in the cursor."""
    decision = report["continuation"]
    steps = {row["id"]: row for row in report["steps"]}
    work = {row["id"]: row for row in report["workItems"]}
    queue = [*decision["readySteps"], *decision["reviewSteps"]]
    if report["loop"]["stopReason"] == "OBSERVATION_BUDGET_EXHAUSTED" and report["loop"]["observations"] == 0:
        decision = {**decision, "state": "OBSERVATION_BUDGET_EXHAUSTED", "complete": False,
                    "transition": None, "readySteps": [], "implementationReviews": [], "reviewSteps": [], "reviewWork": [],
                    "lastEvaluatedState": decision["state"], "nextAction": "REVIEW_OBSERVATION_LIMIT",
                    "instruction": "이전 판정이 저장돼 있다. 새 관측에는 남은 관측 예산이 필요하다.",
                    "resumeWhen": "명시적으로 갱신한 관측 한도가 기존 누계보다 클 때 같은 커서에서 재개한다."}
        queue = []
    return {"schema": "omc-plan-continuation/1", "checkpoint": str(checkpoint), "plan": report["planId"],
            "graphDigest": report["graphDigest"], "stateFingerprint": report["stateFingerprint"],
            "observedAt": report["observedAt"], "loop": report["loop"], "observationLimit": report.get("observationLimit"), **decision,
            "ownerPackets": [steps[uid] for uid in queue],
            "repositoryHandoffs": report["repositoryHandoffs"],
            "workContracts": {uid: {k: w[k] for k in ("owner", "ownerRepository", "dependsOn", "inputContract", "targetPaths",
                                                       "requiredOutput", "requiresOutput", "reviewContractSha256", "budget",
                                                       "onFailure", "stopWhen", "acceptance", "negativeCases")}
                              for uid, w in work.items()},
            "changes": report.get("changes", {}), "workloadsSubmitted": report["workloadsSubmitted"]}
