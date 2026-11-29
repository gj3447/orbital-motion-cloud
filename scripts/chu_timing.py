"""Read-only aggregation of CHU owner phase evidence for a later plan.

The producer in :mod:`chu_phase_evidence` is the sole authority that re-reads
the CHU archive, receipt, and collected artifact bytes.  This module only
filters that producer's attested samples against the candidate plan contract.
"""
from __future__ import annotations

import math
from pathlib import Path
import statistics

from . import async_phase_evidence
from . import program_launch as launch


SAMPLE_SCHEMA = "omc-chu-async-timing-sample/1"
NEXT_SCHEMA = "omc-chu-async-next-plan/1"
MAX_SAMPLES = 16


def _sha(value, label):
    launch.require(isinstance(value, str) and launch.SHA.fullmatch(value), label + " must be SHA-256")


def _token(value, label):
    launch.require(isinstance(value, str) and launch.NAME.fullmatch(value), label + " is invalid")


def _summary(samples):
    audits = [sample["audit"] for sample in samples]
    phase_medians, gap_median = async_phase_evidence.phase_timing_summary(audits)
    return {
        "coordinator_elapsed_seconds_median": statistics.median(
            audit["coordinator_elapsed_seconds"] for audit in audits),
        "phase_seconds_median": phase_medians,
        "coordinator_phase_gap_seconds_median": gap_median,
    }


def next_chu_timing(samples, *, runs_root, expected_program_sha256, expected_input_sha256,
                    expected_archive_sha256, expected_revision, expected_host_uid,
                    expected_execution_binding_sha256, expected_memory_bytes, now):
    """Aggregate only matching, producer-attested CHU phase samples.

    ``stage_reused`` is retained as an observed property.  It never labels a
    sample cold or warm, and it does not alter the coordinator-time estimate.
    """
    _sha(expected_program_sha256, "Expected program digest")
    _sha(expected_input_sha256, "Expected input digest")
    _sha(expected_archive_sha256, "Expected archive digest")
    launch.require(isinstance(expected_revision, str) and len(expected_revision) == 40 and
                   all(char in "0123456789abcdef" for char in expected_revision), "Expected revision is invalid")
    launch.require(isinstance(expected_host_uid, str) and expected_host_uid.startswith("host:"),
                   "Expected host identity is invalid")
    _sha(expected_execution_binding_sha256, "Expected execution binding")
    launch.require(type(expected_memory_bytes) is int and expected_memory_bytes == 4 * 1024**3,
                   "Expected CHU memory contract is invalid")
    launch.require(type(now) in (int, float) and math.isfinite(now), "Current time is invalid")
    launch.require(isinstance(samples, list) and len(samples) <= MAX_SAMPLES, "CHU timing sample count is invalid")
    from . import chu_phase_evidence

    eligible, held, identities = [], [], set()
    for index, row in enumerate(samples):
        if not isinstance(row, dict) or set(row) != {"record_path"}:
            held.append({"sample_index": index, "reason": "INVALID_SAMPLE_FIELDS"})
            continue
        path = row["record_path"]
        try:
            sample = chu_phase_evidence.read_chu_timing_sample(
                Path(path), runs_root=Path(runs_root), expected_program_sha256=expected_program_sha256,
                expected_input_sha256=expected_input_sha256, now=now)
            if sample.get("status") != "ELIGIBLE":
                held.append({"sample_index": index, "record_path": path,
                             "reason": sample.get("hold_reasons", ["PRODUCER_HELD"])[0]})
                continue
            required = {"schema", "status", "run_id", "attempt_id", "program_sha256", "input_sha256",
                        "archive_sha256", "revision", "host_uid", "execution_binding_sha256", "memory_bytes", "stage_reused",
                        "phases", "audit", "hold_reasons"}
            launch.require(set(sample) == required and sample["schema"] == SAMPLE_SCHEMA and
                           sample["status"] == "ELIGIBLE" and sample["audit"].get("eligible_for_next_selection") is True,
                           "CHU producer sample contract differs")
            _token(sample["run_id"], "CHU run ID")
            _token(sample["attempt_id"], "CHU attempt ID")
            launch.require((sample["program_sha256"], sample["input_sha256"], sample["archive_sha256"],
                            sample["revision"], sample["host_uid"], sample["execution_binding_sha256"], sample["memory_bytes"]) ==
                           (expected_program_sha256, expected_input_sha256, expected_archive_sha256,
                            expected_revision, expected_host_uid, expected_execution_binding_sha256, expected_memory_bytes) and
                           type(sample["stage_reused"]) is bool, "CHU timing sample differs from this plan")
            identity = sample["run_id"]
            if identity in identities:
                held.append({"sample_index": index, "record_path": path, "reason": "DUPLICATE_CHU_SAMPLE"})
                continue
            identities.add(identity)
            eligible.append(sample)
        except (OSError, TypeError, ValueError, KeyError) as error:
            held.append({"sample_index": index, "record_path": path, "reason": str(error)[:200]})
    result = {
        "schema": NEXT_SCHEMA,
        "read_only": True,
        "automatic_route_selection": "NOT_PERFORMED",
        "program_sha256": expected_program_sha256,
        "input_sha256": expected_input_sha256,
        "archive_sha256": expected_archive_sha256,
        "revision": expected_revision,
        "host_uid": expected_host_uid,
        "execution_binding_sha256": expected_execution_binding_sha256,
        "memory_bytes": expected_memory_bytes,
        "minimum_samples": 2,
        "eligible_samples": eligible,
        "held_samples": held,
    }
    if len(eligible) < 2:
        return {**result, "status": "INSUFFICIENT_SAMPLES",
                "next_action": "COLLECT_ANOTHER_SETTLED_CHU_OWNER_RECEIPT"}
    return {**result, "status": "READY_FOR_LATER_TIMING_PREDICTION",
            **_summary(eligible),
            "stage_reused_values": sorted({sample["stage_reused"] for sample in eligible}),
            "stage_reuse_scope": "OBSERVED_STAGE_RECEIPT_VALUES_ONLY",
            "next_action": "PASS_THIS_FIXED_SCOPE_TO_A_SEPARATE_PLANNER_CONSUMER"}
