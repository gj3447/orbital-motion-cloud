"""Resume the fixed D04 recovery checkpoint on owner registration or local receipt changes."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
if __package__ in (None, ""):
    sys.path.insert(0, str(ROOT))

from scripts import cluster_owner, d04_settlement, development_d04_probe as probe, development_loop as loop
from scripts import development_plan as plan, feedback_evidence, owner_receipt, program_launch as launch
from scripts import rollout_impact, versioned_rollout
from scripts.memory_tier import atomic, read_regular
from scripts.resource_state import location

ORIGINAL = "hoh-paper-archive-166deab-public"
REQUEST = "35a2bf31292b96e3b80f202b33fabb4a5bdea747a056fe45b8e10191adc789c8"
ALIAS = "windows-metahumo-wsl"
SCOPE = [plan.NS + "d04"]
OWNER_STEP = plan.NS + "resolution-step:d04-owner-route"
TERMINAL = {"SUCCEEDED", "FAILED", "CANCELLED"}
AREA = location(ROOT) / "ops/development-resume-loop"
CHECKPOINT = AREA / "d04-follow.json"
IDENTITY_INTERVAL = 3600
RETRY_INTERVAL = 900
ARCHIVE = "4f6aea7a8c108ae19c791e7175c08dacdd785803abdacc18baf45a9106de66e5"
REVISION = "8767780de62339c2c26a23a6865d378ea41fc4e8"
CANDIDATE = "f70d7cb44e68aa8ca51a41aba29735033ffce29b34daf2f73ae6cb9c61417825"
ARTIFACTS = ROOT.parent / "HOH/.usl/local/feedback-20261110/remote" / probe.RUN


def scoped_cursor(path):
    report = loop.previous_cursor(path)
    launch.require(report["scope"] == SCOPE and report["probesEnabled"] is True,
                   "Expected a D04 owner-probed checkpoint")
    return report


def load_run(runs, key, optional=False):
    if optional and not os.path.lexists(runs / key / "run.json"):
        return None
    record = launch.saved_run_record(launch.run_directory(runs, key, create=False))
    launch.require(record.get("run_id") == key, "Local run ID differs")
    return record


def read_inputs(catalog_path, graph):
    catalog = launch.validate(launch.load(catalog_path))
    node = catalog["nodes"][ALIAS]
    runs = catalog_path.parent / "runs"
    original = load_run(runs, ORIGINAL)
    campaign = load_run(runs, probe.RUN, optional=True)
    # Compare the WSL enrollment and native records, ignoring unrelated catalog or log edits.
    result = ARTIFACTS / "result.json"
    wallet = d04_settlement.reserved_job() if campaign else None
    inputs = {"settlement": launch.digest([wallet[1], wallet[2]]) if wallet else None,
              "hohResult": launch.sha(read_regular(result, 2*1024**2)) if result.exists() else None,
              "owner": launch.digest(node), "original": launch.digest(original),
              "campaign": launch.digest(campaign), "graph": loop.digest(plan.load(graph)),
              "observerRelease": str(ROOT)}
    return inputs, node


def terminal_receipt(record, directory, request_sha=REQUEST):
    receipt = record.get("owner_receipt") or {}
    binding = owner_receipt.from_record(record, "cluster-job", directory)
    launch.require(binding["expected"]["request_sha256"] == request_sha and
                   binding["expected"]["host_uid"] == probe.HOST and receipt.get("status") in TERMINAL,
                   "Expected the fixed original native terminal receipt")
    owner_receipt.verify(receipt, binding)
    launch.require((receipt.get("termination") or {}).get("confirmed") is True,
                   "Original owner termination unconfirmed")
    launch.require((record["status"] == "SUCCEEDED") == (receipt["status"] == "SUCCEEDED"),
                   "Saved status differs from native terminal result")
    return "EFFECT_UNKNOWN" if receipt.get("effect_status") == "UNKNOWN" else receipt["status"]


def original_binding(record, directory):
    """Verify the original outbound request and input saved before transport."""
    binding = owner_receipt.from_record(record, "cluster-job", directory)
    outbound = directory / ("native-request-" + launch.digest(binding) + ".json")
    launch.require(json.loads(read_regular(outbound, 8192)) == binding
                   and binding["expected"]["request_sha256"] == REQUEST
                   and launch.sha(read_regular(directory / "input", 512*1024)) == binding["expected"]["input_sha256"],
                   "Separate reader result lacks matching original outbound evidence")
    return binding


def original_handoff(record, directory):
    binding = original_binding(record, directory)
    status = terminal_receipt(record, directory)
    if status == "EFFECT_UNKNOWN":
        return status
    return status if collected_outputs_match(record, directory, binding["output_limit"]) else None


def collected_outputs_match(record, directory, limit):
    hashes = record.get("owner_output_sha256")
    if (not isinstance(hashes, dict) or set(hashes) != {"stdout", "stderr"}
            or record["owner_receipt"].get("missing_output_files")
            or any(record.get(name+"_sha256", digest) != digest for name, digest in hashes.items())):
        return False
    try:
        return all(launch.sha(read_regular(directory / name, limit)) == digest for name, digest in hashes.items())
    except FileNotFoundError:
        return False


def check_original(catalog_path):
    """Audit the fixed local handoff without contacting the WSL owner or advancing the cursor."""
    runs = catalog_path.parent / "runs"
    directory = launch.run_directory(runs, ORIGINAL, create=False)
    record = load_run(runs, ORIGINAL)
    binding = original_binding(record, directory)
    terminal = record["status"] in TERMINAL
    outcome = terminal_receipt(record, directory) if terminal else None
    outputs = collected_outputs_match(record, directory, binding["output_limit"]) if terminal else None
    launch.require(record == load_run(runs, ORIGINAL), "Original run changed during readback")
    status = "WAITING_OWNER_RECEIPT"
    if terminal:
        status = "VERIFIED" if outputs else "WAITING_OUTPUT_EVIDENCE"
        if outcome == "EFFECT_UNKNOWN":
            status = outcome
    return {"run_id": ORIGINAL, "local_status": record["status"], "request_sha256": REQUEST,
            "input_sha256": binding["expected"]["input_sha256"], "terminal_receipt_verified": terminal,
            "native_outcome": outcome, "collected_outputs_verified": outputs,
            "status": status}


def reconcile_original(catalog_path, inputs, observation):
    evidence = observation.get("evidence", {})
    if observation.get("status") != "MATCH" or evidence.get("owner_status_verified") is not True:
        return observation.get("reason", "WAITING_OWNER")
    reviewed = next((r for r in evidence["request_review"]["requests"] if r["run_id"] == ORIGINAL), None)
    runs = catalog_path.parent / "runs"
    directory = launch.run_directory(runs, ORIGINAL, create=False)
    with launch.run_lock(directory / ".lock"):
        record = load_run(runs, ORIGINAL)
        if record["status"] in TERMINAL:
            closed = original_handoff(record, directory)
            if closed is not None:
                return "ORIGINAL_" + closed
            # A legacy terminal record or lost local stream needs the same enrolled
            # owner's reply again. The original outbound binding was checked above.
        elif record["status"] not in {"UNKNOWN", "START_INTENT", "RUNNING"}:
            return "REVIEW_ORIGINAL_STATE"
        else:
            recovery = (reviewed or {}).get("native_recovery", {})
            if (recovery.get("action") != "RECONCILE_SAME_ID_ON_ENROLLED_OWNER"
                    or recovery.get("original_request_sha256") != REQUEST):
                return "REVIEW_ORIGINAL_BINDING"
        catalog = launch.validate(launch.load(catalog_path))
        node = launch.original_node(catalog, record)
        if (node != catalog["nodes"][ALIAS] or launch.digest(node) != inputs["owner"]
                or node["uid"] != probe.HOST or evidence.get("host_uid") != probe.HOST
                or node["policy_sha256"] != evidence.get("enrolled_policy_sha256")
                or node["python_sha256"] != evidence.get("observed_python_sha256")
                or launch.digest(record) != inputs["original"] or time.time() >= evidence["valid_until_epoch"]):
            return "RECHECK_OWNER_AND_INTENT"
        binding = owner_receipt.from_record(record, "cluster-job", directory)
        launch.require(binding["expected"]["request_sha256"] == REQUEST, "Original request digest changed")
        result = reconcile_bound(node, record, directory, binding)
        return "WAITING_ORIGINAL_TERMINATION" if result is None else "ORIGINAL_" + result


def reconcile_bound(node, record, directory, binding):
    # The caller holds the run lock. Stage output until the native receipt proves release.
    request_sha = binding["expected"]["request_sha256"]
    with tempfile.TemporaryDirectory(dir=directory) as scratch:
        temporary = Path(scratch)
        result = cluster_owner.reconcile(node, {**record, "native_request_binding": binding}, temporary)
        if result["status"] not in TERMINAL:
            return None
        status = terminal_receipt(result, temporary, request_sha)
        if (record["run_id"] == ORIGINAL and status != "EFFECT_UNKNOWN"
                and not collected_outputs_match(result, temporary, binding["output_limit"])):
            return "OUTPUTS_UNCONFIRMED"
        for name in ("stdout", "stderr"):
            atomic(directory / name, read_regular(temporary / name, binding["output_limit"]))
            result[name] = str(directory / name)
        launch.save_reconciled(directory / "run.json", result)
    saved = load_run(directory.parent, record["run_id"])
    terminal_receipt(saved, directory, request_sha)
    if (record["run_id"] == ORIGINAL and status != "EFFECT_UNKNOWN"
            and not collected_outputs_match(saved, directory, binding["output_limit"])):
        return "OUTPUTS_UNCONFIRMED"
    return status


def campaign_readback(catalog_path, inputs, worker):
    catalog = launch.validate(launch.load(catalog_path))
    node = catalog["nodes"][ALIAS]
    evidence = worker["evidence"]
    launch.require(launch.digest(node) == inputs["owner"] and evidence["host_uid"] == node["uid"] == probe.HOST
                   and evidence["policy_sha256"] == node["policy_sha256"]
                   and evidence["worker_sha256"] == probe.EXPECTED and time.time() < evidence["valid_until_epoch"],
                   "Fixed D04 owner or worker changed")
    record = load_run(catalog_path.parent / "runs", probe.RUN, optional=True)
    if record is None:
        admission = launch.plan(catalog, "hoh-feedback-browser", 3*launch.GIB, on=ALIAS,
                                admission_label=launch.owner_label(probe.RUN))
        launch.require(admission["reservation_created"] is False, "Unexpected reservation in admission plan")
        preview = admission["admission_preview"]["status"]
        fits = admission.get("selected") == ALIAS and admission["status"] == "READY" and preview == "PREVIEW_FITS"
        if not fits:
            return {"outcome": "D04_WAITING_FOR_ADMISSION", "admission": preview}, True
        # An older or different campaign cannot prove absence. Never resubmit on NOT_FOUND.
        try:
            remote = cluster_owner.query(node, "show", probe.RUN)
        except ValueError as error:
            if str(error) != "Cluster query failed: No such file or directory":
                raise
            return {"outcome": "D04_ADMISSION_FITS", "admission": preview,
                    "remoteReadback": "NO_RECORD_REPORTED", "priorEffectVerified": False}, False
        launch.require(remote.get("key") == probe.RUN and remote.get("host_uid") == probe.HOST,
                       "Wrong D04 native readback")
        return {"outcome": "D04_AWAITING_LOCAL_BINDING", "admission": preview,
                "remoteStatus": remote.get("status")}, False
    directory = catalog_path.parent / "runs" / probe.RUN
    if record["status"] in {"START_INTENT", "UNKNOWN", "RUNNING"}:
        with launch.run_lock(directory / ".lock"):
            record = load_run(directory.parent, probe.RUN)
            if record["status"] not in TERMINAL:
                binding = owner_receipt.from_record(record, "cluster-job", directory)
                expected = binding["expected"]
                data = read_regular(directory / "input", 512 * 1024)
                terms = json.loads(data).get("settlement_binding") or {}
                launch.require(record["request"]["program"] == "hoh-feedback-browser"
                               and launch.original_node(catalog, record) == node
                               and expected["archive_sha256"] == ARCHIVE and expected["revision"] == REVISION
                               and expected["input_sha256"] == launch.sha(data)
                               and terms.get("job_id") == probe.RUN and expected["host_uid"] == probe.HOST,
                               "D04 original request or settlement binding differs")
                if time.time() >= evidence["valid_until_epoch"]:
                    return {"outcome": "RECHECK_OWNER_AND_INTENT"}, True
                if reconcile_bound(node, record, directory, binding) is None:
                    return {"outcome": "D04_AWAITING_NATIVE_TERMINATION"}, True
                record = load_run(directory.parent, probe.RUN)
    if record["status"] != "SUCCEEDED":
        return {"outcome": "D04_OWNER_RUN_" + record["status"]}, False
    return historical_campaign(catalog_path)


def historical_campaign(catalog_path):
    if not (ARTIFACTS / "result.json").is_file():
        return {"outcome": "D04_AWAITING_HOH_ARTIFACTS"}, False
    proof = feedback_evidence.audit(catalog_path.parent / "runs" / probe.RUN, ARTIFACTS)
    binding = proof.get("settlement_binding") or {}
    launch.require(proof.get("status") == "HISTORICAL_VERIFIED" and proof.get("run_id") == probe.RUN
                   and proof.get("host_uid") == probe.HOST and proof.get("worker_sha256") == probe.EXPECTED
                   and proof.get("archive_sha256") == ARCHIVE and proof.get("revision") == REVISION
                   and proof.get("candidate_digest") == CANDIDATE and binding.get("job_id") == probe.RUN,
                   "HOH proof does not match the fixed D04 settlement input")
    outcome = d04_settlement.finish(proof, catalog_path.parent / "runs" / probe.RUN, ARTIFACTS)
    return {"outcome": outcome, "termsDigest": binding["terms_digest"]}, False


def next_step(catalog_path, inputs, report):
    runs = catalog_path.parent / "runs"
    directory = launch.run_directory(runs, ORIGINAL, create=False)
    original = load_run(runs, ORIGINAL)
    # A registered separate reader can publish a validated result in this same local
    # ledger while the primary execution owner is unavailable. Keep that evidence.
    closed = None
    if original["status"] in TERMINAL:
        closed = original_handoff(original, directory)
        if closed == "EFFECT_UNKNOWN":
            return {"outcome": "ORIGINAL_EFFECT_UNKNOWN"}, False
        submitted = load_run(runs, probe.RUN, optional=True)
        if closed and submitted and submitted["status"] == "SUCCEEDED" and (ARTIFACTS / "result.json").is_file():
            detail, transient = historical_campaign(catalog_path)
            return {**detail, "originalOutcome": "ORIGINAL_" + closed}, transient
    obs = report["observations"].get(OWNER_STEP)
    if obs is None:
        obs = probe.observe(owner_route=True)
    if closed and obs["status"] != "MATCH":
        return {"outcome": obs["reason"], "originalOutcome": "ORIGINAL_" + closed}, obs["status"] == "UNKNOWN"
    outcome = "ORIGINAL_" + closed if closed else reconcile_original(catalog_path, inputs, obs)
    if outcome not in {"ORIGINAL_" + status for status in TERMINAL}:
        return {"outcome": outcome}, (obs["status"] == "UNKNOWN" or outcome in {
            "RECHECK_OWNER_AND_INTENT", "WAITING_ORIGINAL_TERMINATION", "ORIGINAL_OUTPUTS_UNCONFIRMED"})
    worker = probe.observe()
    if worker["status"] == "MATCH":
        detail, transient = campaign_readback(catalog_path, inputs, worker)
    else:
        detail, transient = {"outcome": worker["reason"]}, worker["status"] == "UNKNOWN"
    return {**detail, "originalOutcome": outcome}, transient


def same_recovery_queue(catalog_path, observed_python, previous):
    """Recheck the local rollover dependencies without polling any of their owners."""
    catalog = launch.validate(launch.load(catalog_path))
    runs = catalog_path.parent / "runs"
    operation, impact = rollout_impact.feedback_recovery_impact(catalog, ALIAS, runs, observed_python)
    summary = {"operation": operation, **probe.impact_summary(impact)}
    if summary != previous.get("rollout_impact"):
        return False
    rows = probe.review_requests(impact, catalog, runs, launch, versioned_rollout.review)
    return rows == previous.get("request_review")


def cycle(checkpoint, catalog_path, graph, *, seed=None, retry=False):
    with launch.run_lock(checkpoint.with_suffix(".lock")):
        installed = checkpoint.exists()
        after = checkpoint if installed else seed
        launch.require(after is not None, "Initialize with the existing D04 checkpoint")
        previous = scoped_cursor(after)
        state = previous.get("d04Follow", {})
        if installed and state.get("outcome") == "D04_SETTLED":
            return state
        before, node = read_inputs(catalog_path, graph)
        retries = state.get("retries", 0)
        now = time.time()
        same = installed and state.get("inputs") == before
        retry_due = (retry and state.get("transient") and retries < 3 and now >= state.get("retryAfter", 0))
        if same and not retry_due:
            # A remote package or a dependent job on another host can change while
            # the D04 files stay fixed. Only re-enter recovery on a changed signal.
            if (not retry or state.get("outcome") != "WAITING_INTERPRETER_REVISION"
                    or now < state["nextIdentityCheck"]):
                return state
            probe.require_wsl_route(node)
            state["nextIdentityCheck"] = now + IDENTITY_INTERVAL
            try:
                seen = probe.interpreter_digest(node, launch.SSH)
                state.pop("identityCheckError", None)
            except (OSError, ValueError, subprocess.SubprocessError) as exc:
                seen = None
                state["identityCheckError"] = type(exc).__name__
            evidence = previous["observations"].get(OWNER_STEP, {}).get("evidence", {})
            changed = seen is not None and seen != state.get("observedPython")
            if seen is not None and not changed:
                try:
                    changed = not same_recovery_queue(catalog_path, seen, evidence)
                    state.pop("queueCheckError", None)
                except (OSError, KeyError, ValueError, TypeError) as exc:
                    state["queueCheckError"] = type(exc).__name__
            if not changed:
                atomic(checkpoint, (json.dumps(previous, ensure_ascii=False) + "\n").encode())
                return state

        report = previous
        try:
            report = loop.run(graph, "d04", probe=True, after=after)
            result, transient = next_step(catalog_path, before, report)
        except (OSError, KeyError, TypeError, ValueError, subprocess.SubprocessError) as exc:
            result = {"outcome": "OWNER_READBACK_PENDING", "detail": str(exc)[:200]}
            transient = True
        if result.get("originalOutcome"):
            directory = catalog_path.parent / "runs" / ORIGINAL
            current = load_run(directory.parent, ORIGINAL)
            terminal_receipt(current, directory)
            before["original"] = launch.digest(current)
        obs = report["observations"].get(OWNER_STEP, {})
        result.update(inputs=before, transient=transient, retries=retries+1 if retry_due and same else 0,
                      retryAfter=now+RETRY_INTERVAL, nextIdentityCheck=now+IDENTITY_INTERVAL,
                      observedPython=obs.get("evidence", {}).get("observed_python_sha256"),
                      observedAt=report["observedAt"], totalObservations=report["loop"]["totalObservations"])
        report["d04Follow"] = result
        atomic(checkpoint, (json.dumps(report, ensure_ascii=False) + "\n").encode())
        return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed", type=Path, help="Initialize from a validated D04 loop cursor")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--retry", action="store_true", help="Retry a transient observation when due")
    group.add_argument("--status", action="store_true", help="Read the last persistent result without probing")
    group.add_argument("--check-original", action="store_true", help="Audit the original ID and local output bytes only")
    args = parser.parse_args()
    if args.check_original:
        print(json.dumps(check_original(launch.DEFAULT), ensure_ascii=False, indent=2))
        return
    if args.status:
        print(json.dumps(scoped_cursor(CHECKPOINT)["d04Follow"], ensure_ascii=False, indent=2))
        return
    state = cycle(CHECKPOINT, launch.DEFAULT, ROOT / plan.GRAPH, seed=args.seed, retry=args.retry)
    print(json.dumps(state, ensure_ascii=False))


if __name__ == "__main__":
    main()
