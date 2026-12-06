"""Bounded resource/price decisions consumed by the existing MHC market.

Owner-declared profiles are estimates, not resource admission or proof of trust.
History is supplied only by the market's verified, contract-bound outcomes.
"""
from __future__ import annotations

import copy
import math
import statistics

from .resource_judgment import verdict
from .execution_contract import COST_COMPONENTS, digest, require

LEGACY_SCHEMA = "omc-resource-selection/1"
SCHEMA = "omc-resource-selection/2"
SCOPE = "BUY_TO_FINANCIAL_TERMINAL_READBACK"
MAX_MS = 86_400_000


def number(value, name, minimum=0, maximum=MAX_MS, *, integer=False):
    require(type(value) in ((int,) if integer else (int, float)) and
            math.isfinite(value) and minimum <= value <= maximum, "Invalid " + name)
    return value


def fields(value, keys, name):
    require(isinstance(value, dict) and set(value) == set(keys.split()), "Invalid " + name + " fields")


def text(value, name):
    require(isinstance(value, str) and 0 < len(value) <= 512, "Invalid " + name)


def timing_profile_digest(profile):
    """Estimate identity excludes liveness only; costs, source revision and roles remain bound."""
    return digest({key:value for key,value in profile.items()
                   if key not in {'observed_at_epoch','ttl_seconds','available'}})


def bind_timing_sample(sample, original_profile):
    """Derive v2 comparison data only from the profile committed with this outcome.

    The market caller first verifies the outcome and its original contract.
    Old stored outcomes and v1 decisions are never edited by this function.
    """
    require(sample['profile_digest'] == digest(original_profile) and
            sample['host'] == original_profile['host'] and sample['offer'] == original_profile['offer'],
            'Outcome does not bind the supplied original profile')
    stable = timing_profile_digest(original_profile)
    require(sample.get('timing_profile_digest', stable) == stable, 'Timing profile binding differs')
    return {**copy.deepcopy(sample), 'timing_profile_digest': stable,
            'timing_profile':copy.deepcopy(original_profile)}


def validate_policy(policy, offers):
    fields(policy, "schema uid revision objective allow_unknown min_samples min_success_lower_bound "
           "history_ttl_seconds history_limit max_total_ms profiles", "resource policy")
    require(policy["schema"] == "omc-resource-policy/1", "Unknown resource policy")
    text(policy["uid"], "policy UID")
    number(policy["revision"], "revision", 1, 10**9, integer=True)
    require(policy["objective"] in {"fastest", "cheapest"}, "Unknown objective")
    require(type(policy["allow_unknown"]) is bool, "Explicit cold-start policy required")
    number(policy["min_samples"], "min_samples", 1, 128, integer=True)
    number(policy["min_success_lower_bound"], "reliability threshold", 0, 1)
    number(policy["history_ttl_seconds"], "history TTL", 1, 604800, integer=True)
    number(policy["history_limit"], "history limit", 1, 128, integer=True)
    require(policy["min_samples"] <= policy["history_limit"], "Minimum samples exceed retained history")
    number(policy["max_total_ms"], "completion limit", 1, MAX_MS, integer=True)
    require(isinstance(policy["profiles"], list) and 0 < len(policy["profiles"]) <= 32, "Profile bound")
    seen = set()
    for profile in policy["profiles"]:
        fields(profile, "offer host task observed_at_epoch ttl_seconds available costs_ms transfer source", "profile")
        uid = profile["offer"]
        text(uid, "offer ID")
        require(uid in offers and uid not in seen, "Unknown or duplicate offer")
        seen.add(uid)
        offer = offers[uid]
        require(profile["host"] == offer["host"] and
                profile["task"] == offer.get("program", "research-corpus-audit/v1"), "Profile owner/task mismatch")
        number(profile["observed_at_epoch"], "profile time", 0, 10**12)
        number(profile["ttl_seconds"], "profile TTL", 1, 3600, integer=True)
        require(type(profile["available"]) is bool, "Explicit availability required")
        fields(profile["costs_ms"], "build queue execute verify rebind recovery", "cost")
        for value in profile["costs_ms"].values():
            number(value, "phase cost", integer=True)
        transfer = profile["transfer"]
        fields(transfer, "input_local input_bytes_per_second output_bytes output_bytes_per_second setup_ms", "transfer")
        require(type(transfer["input_local"]) is bool, "Explicit input locality required")
        for key in ("input_bytes_per_second", "output_bytes_per_second"):
            if transfer[key] is not None:
                number(transfer[key], key, 1, 10**15)
        number(transfer["output_bytes"], "output bytes", 0, 10**12, integer=True)
        number(transfer["setup_ms"], "setup time", integer=True)
        fields(profile["source"], "authority uri revision basis", "estimate source")
        require(profile["source"]["authority"] == "OWNER_DECLARED_ESTIMATE", "Estimate authority promotion")
        for key in ("uri", "revision", "basis"):
            text(profile["source"][key], key)
    return policy


def reliability(samples, minimum):
    """Wilson 95% lower bound for this bounded, workload-specific sample.

    It describes observed completion outcomes, not independent hardware failures.
    """
    n = len(samples)
    successes = sum(row["outcome"] == "VERIFIED_SUCCESS" for row in samples)
    if not n:
        return {"status": "UNKNOWN", "samples": 0, "successes": 0, "lower_bound": None}
    p, z = successes / n, 1.959963984540054
    lower = (p + z*z/(2*n) - z*math.sqrt(p*(1-p)/n + z*z/(4*n*n))) / (1 + z*z/n)
    return {"status": "ESTIMATED" if n >= minimum else "INSUFFICIENT",
            "samples": n, "successes": successes, "lower_bound": round(max(0, lower), 8)}


def transfer_cost(profile, input_bytes):
    transfer = profile["transfer"]
    milliseconds = transfer["setup_ms"]
    for size, rate in ((0 if transfer["input_local"] else input_bytes, transfer["input_bytes_per_second"]),
                       (transfer["output_bytes"], transfer["output_bytes_per_second"])):
        if size:
            require(rate is not None, "UNKNOWN_TRANSFER_RATE")
            milliseconds += math.ceil(1000 * size / rate)
    return milliseconds


def select(policy, offers, contexts, samples, *, requester, cap, now, decision_version=2):
    """Pure plan. Different task semantics can never compete in one decision."""
    require(type(decision_version) is int and decision_version in (1,2), 'Unknown decision version')
    validate_policy(policy, offers)
    number(now, "decision time", 0, 10**12)
    number(cap, "price cap", 1, 100, integer=True)
    require(isinstance(contexts, dict) and contexts, "No authorized candidates")
    tasks = {context["task"] for context in contexts.values()}
    require(len(tasks) == 1, "Different task semantics cannot compete")
    require(len(samples) <= 4096, "Outcome history bound")
    sample_ids = set()
    for sample in samples:
        text(sample["id"], "outcome ID")
        require(sample["id"] not in sample_ids, "Duplicate outcome identity")
        sample_ids.add(sample["id"])
        require(sample["outcome"] in {"VERIFIED_SUCCESS", "OWNER_FAILED", "VERIFICATION_REJECTED"}, "Unverified feedback outcome")
        number(sample["observed_at_epoch"], "outcome time", 0, 10**12)
        if sample["elapsed_ms"] is not None:
            number(sample["elapsed_ms"], "observed elapsed", integer=True)
        number(sample["baseline_total_ms"], "prior baseline", integer=True)
        if 'timing_profile_digest' in sample or 'timing_profile' in sample:
            require('timing_profile_digest' in sample and 'timing_profile' in sample,
                    'Incomplete timing profile evidence')
            bind_timing_sample(sample,sample['timing_profile'])
    rows = []
    for profile in policy["profiles"]:
        name = profile["offer"]
        if name not in contexts:
            continue
        offer, context = offers[name], contexts[name]
        reasons = []
        age = now - profile["observed_at_epoch"]
        if not 0 <= age <= profile["ttl_seconds"]:
            reasons.append("STALE_PROFILE")
        if not profile["available"]:
            reasons.append("UNAVAILABLE")
        if offer["provider"] == requester:
            reasons.append("SELF_PAYMENT")
        if offer["price"] > cap:
            reasons.append("PRICE_CAP")
        require(context["task"] == profile["task"], "Candidate task differs")
        number(context["input_bytes"], "input bytes", 0, 10**12, integer=True)
        relevant = sorted((sample for sample in samples
            if sample["context_digest"] == digest(context) and sample["host"] == profile["host"] and
            0 <= now - sample["observed_at_epoch"] <= policy["history_ttl_seconds"]),
            key=lambda sample: (sample["observed_at_epoch"], sample["id"]))[-policy["history_limit"]:]
        trust = reliability(relevant, policy["min_samples"])
        if trust["status"] == "UNKNOWN":
            if not policy["allow_unknown"]:
                reasons.append("UNKNOWN_RELIABILITY")
        elif trust["status"] == "INSUFFICIENT":
            reasons.append("INSUFFICIENT_RELIABILITY")
        elif trust["lower_bound"] < policy["min_success_lower_bound"]:
            reasons.append("RELIABILITY_THRESHOLD")
        costs = dict(profile["costs_ms"])
        try:
            costs["transfer"] = transfer_cost(profile, context["input_bytes"])
            require(set(costs) == set(COST_COMPONENTS) | {"recovery"}, "OMC cost vocabulary drift")
            baseline = sum(costs.values())
            number(baseline, "total estimate", integer=True)
        except ValueError as error:
            if str(error) != "UNKNOWN_TRANSFER_RATE":
                raise
            reasons.append(str(error))
            costs["transfer"], baseline = None, None
        profile_hash = digest(profile)
        timing_hash = timing_profile_digest(profile)
        # Reuse comparable whole-operation residuals, never add a total to execute.
        comparable = [sample for sample in relevant if verdict('market', {
            'same_offer': sample['offer'] == name,
            'matching_profile': sample['profile_digest'] == profile_hash or
                                (decision_version == 2 and sample.get('timing_profile_digest') == timing_hash),
            'measured_success': sample['outcome'] == 'VERIFIED_SUCCESS' and sample['elapsed_ms'] is not None,
        }) == 'REUSE_RESIDUAL']
        residual = (int(statistics.median(sample["elapsed_ms"] - sample["baseline_total_ms"]
                                         for sample in comparable)) if comparable else 0)
        predicted = None if baseline is None else max(0, baseline + residual)
        if predicted is not None and predicted > policy["max_total_ms"]:
            reasons.append("COMPLETION_LIMIT")
        rows.append({"offer": name, "host": profile["host"], "task": profile["task"],
                     "price": offer["price"], "asset": "ALPHA_LOCAL_ONLY", "eligible": not reasons,
                     "reasons": reasons, "cost_ms": costs, "baseline_total_ms": baseline,
                     "predicted_total_ms": predicted, "residual_ms": residual,
                     "profile_digest": profile_hash, "context": copy.deepcopy(context),
                     "context_digest": digest(context), "reliability": trust,
                     "reliability_evidence": [s["id"] for s in relevant],
                     "timing_evidence": [s["id"] for s in comparable]})
        if decision_version == 2:
            rows[-1]["timing_profile_digest"] = timing_hash
    eligible = [row for row in rows if row["eligible"]]
    key = (lambda row: (row["predicted_total_ms"], row["price"], row["offer"])) if policy["objective"] == "fastest" else (
           lambda row: (row["price"], row["predicted_total_ms"], row["offer"]))
    chosen = min(eligible, key=key)["offer"] if eligible else None
    return {"schema": LEGACY_SCHEMA if decision_version == 1 else SCHEMA, "scope": SCOPE, "authority": "SECONDARY_AI",
            "policy": copy.deepcopy(policy), "policy_digest": digest(policy),
            "requester": requester, "cap": cap, "evaluated_at_epoch": now,
            "status": "PROPOSED" if chosen else "BLOCKED", "selected": chosen, "candidates": rows,
            "outcomes": copy.deepcopy(samples), "admission": "OWNER_REQUIRED"}


def verify_decision(decision, offers):
    """Recompute all candidate values, exclusions and chosen offer from pinned inputs."""
    require(isinstance(decision, dict) and decision.get("schema") in (LEGACY_SCHEMA,SCHEMA), "Unknown decision")
    contexts = {row["offer"]: row["context"] for row in decision["candidates"]}
    require(len(contexts) == len(decision["candidates"]), "Duplicate candidate identity")
    rebuilt = select(decision["policy"], offers, contexts, decision["outcomes"],
                     requester=decision["requester"], cap=decision["cap"], now=decision["evaluated_at_epoch"],
                     decision_version=1 if decision["schema"] == LEGACY_SCHEMA else 2)
    require(rebuilt == decision, "Decision values/provenance differ from source")
    return next((row for row in decision["candidates"] if row["offer"] == decision["selected"]), None)
