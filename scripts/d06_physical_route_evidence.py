#!/usr/bin/python3 -B
"""Read D06 run routes through the owner Python catalog semantics.

The helper is intentionally read-only. It accepts bounded declarations from the
JS materializer, re-reads the run bytes and immutable catalog snapshot, and
reports whether each logical execution route has a current-enough physical
parent binding for the recorded execution.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from scripts import program_launch
from scripts.resource_judgment import verdict
from scripts.comparison_routes import physical_host_uid


SCHEMA = "omc-d06-physical-route-helper-request/1"
RESULT_SCHEMA = "omc-d06-physical-route-helper-result/1"
MAX_REQUEST_BYTES = 128 * 1024
MAX_RUN_BYTES = 1024 * 1024
HOST_UID = re.compile(r"host:[a-z][a-z0-9-]{0,63}\Z")
SHA256 = re.compile(r"[a-f0-9]{64}\Z")
PLACEMENT = {"baseline", "rebalanced"}


def require(value, message):
    if not value:
        raise ValueError(message)


def bounded_stdin():
    raw = sys.stdin.buffer.read(MAX_REQUEST_BYTES + 1)
    require(0 < len(raw) <= MAX_REQUEST_BYTES, "Physical route request exceeds the bound")
    value = json.loads(raw)
    require(isinstance(value, dict) and set(value) == {"schema", "trials"} and
            value["schema"] == SCHEMA and isinstance(value["trials"], list) and len(value["trials"]) <= 32,
            "Physical route request schema")
    return value


def direct_directory(path, label):
    value = Path(path).absolute()
    require(value.is_dir() and not value.is_symlink() and value.resolve() == value, "Invalid " + label + " root")
    return value


def read_run(runs_root, run_id, expected_sha):
    directory = program_launch.run_directory(runs_root, run_id, create=False)
    path = directory / "run.json"
    require(path.is_file() and not path.is_symlink() and path.stat().st_size <= MAX_RUN_BYTES,
            "Run record unavailable")
    with path.open("rb") as stream:
        raw = stream.read(MAX_RUN_BYTES + 1)
    require(len(raw) <= MAX_RUN_BYTES and hashlib.sha256(raw).hexdigest() == expected_sha,
            "Run record bytes changed")
    return json.loads(raw)


def route(trial, runs_root, catalog_state):
    fields = {"runId", "runRecordSha256", "executionHostUid", "executionBindingSha256", "programId", "inputSha256",
              "placementMode", "trialStatus"}
    require(isinstance(trial, dict) and set(trial) == fields and program_launch.NAME.fullmatch(trial["runId"]) and
            all(isinstance(trial[name], str) and SHA256.fullmatch(trial[name]) for name in
                ("runRecordSha256", "executionBindingSha256", "inputSha256")) and
            HOST_UID.fullmatch(trial["executionHostUid"]) and program_launch.NAME.fullmatch(trial["programId"]) and
            trial["placementMode"] in PLACEMENT and trial["trialStatus"] in {"SUCCEEDED", "FAILED", "UNKNOWN"},
            "Invalid physical route trial")
    row = {"runId": trial["runId"], "placementMode": trial["placementMode"],
           "executionHostUid": trial["executionHostUid"], "catalogSha256": None, "physicalHostUid": None,
           "registeredPhysicalHostUid": None, "observedAtEpoch": None, "ttlSeconds": None, "status": "UNKNOWN", "reason": None}
    try:
        record = read_run(runs_root, trial["runId"], trial["runRecordSha256"])
    except (OSError, ValueError, TypeError, json.JSONDecodeError) as error:
        row.update(status="RUN_RECORD_UNAVAILABLE", reason=str(error)[:160])
        return row
    request = record.get("request")
    if not isinstance(request, dict) or not isinstance(request.get("catalog_sha256"), str) or not SHA256.fullmatch(request["catalog_sha256"]):
        row.update(status="RUN_CATALOG_DIGEST_UNAVAILABLE")
        return row
    row["catalogSha256"] = request["catalog_sha256"]
    try:
        catalog, _ = program_launch.load_catalog_snapshot(catalog_state, request["catalog_sha256"])
    except (OSError, ValueError, TypeError, json.JSONDecodeError) as error:
        row.update(status="CATALOG_SNAPSHOT_UNAVAILABLE", reason=str(error)[:160])
        return row
    node_name = record.get("node")
    program = catalog["programs"].get(request.get("program"))
    node = catalog["nodes"].get(node_name) if isinstance(node_name, str) else None
    plan = record.get("plan")
    if (record.get("schema") != "omc-program-run/1" or request.get("binding_schema") != "omc-launch-intent/2" or
            request.get("on") not in (None, node_name) or not isinstance(plan, dict) or
            plan.get("status") != "READY" or plan.get("selected") != node_name or
            plan.get("program") != trial["programId"]):
        row.update(status="SELECTED_ROUTE_MISMATCH")
        return row
    if (request.get("program") != trial["programId"] or request.get("input_sha256") != trial["inputSha256"] or
            not isinstance(program, dict) or not isinstance(node, dict) or node_name not in program.get("profiles", {})):
        row.update(status="PROGRAM_OR_PROFILE_UNAVAILABLE")
        return row
    if request.get("program_sha256") != program_launch.digest(program):
        row.update(status="PROGRAM_DIGEST_MISMATCH")
        return row
    try:
        binding = program_launch.execution_binding(catalog, request["program"], request.get("on"))
    except (KeyError, ValueError, TypeError) as error:
        row.update(status="CATALOG_BINDING_UNAVAILABLE", reason=str(error)[:160])
        return row
    if request.get("execution_binding_sha256") != trial["executionBindingSha256"] or binding != trial["executionBindingSha256"]:
        row.update(status="CATALOG_BINDING_MISMATCH")
        return row
    receipt = record.get("owner_receipt")
    native_code = receipt.get("returncode", receipt.get("exit_code")) if isinstance(receipt, dict) else None
    if (record.get("run_id") != trial["runId"] or record.get("status") != trial["trialStatus"] or
            record.get("status") not in {"SUCCEEDED", "FAILED", "CANCELLED"} or
            record.get("execution_host_uid") != trial["executionHostUid"] or not isinstance(receipt, dict) or
            type(native_code) is not int or type(record.get("returncode")) is not int or
            native_code != record["returncode"] or (native_code == 0) != (record["status"] == "SUCCEEDED") or
            receipt.get("status") != record["status"] or
            receipt.get("host_uid") != trial["executionHostUid"] or receipt.get("key") != trial["runId"] or
            node.get("uid") != trial["executionHostUid"]):
        row.update(status="TERMINAL_RECEIPT_OR_HOST_MISMATCH")
        return row
    physical = physical_host_uid(node)
    if physical is None:
        row.update(status="PHYSICAL_PARENT_UNKNOWN")
        return row
    row["registeredPhysicalHostUid"] = physical
    candidates = [item for item in (plan.get("candidates") or [])
                  if isinstance(item, dict) and item.get("node") == node_name]
    if (len(candidates) != 1 or candidates[0].get("eligible") is not True or
            candidates[0].get("host_uid") != node["uid"]):
        row.update(status="SELECTED_ROUTE_MISMATCH")
        return row
    observation = candidates[0].get("observation")
    started = receipt.get("started_at_epoch")
    if (not isinstance(observation, dict) or type(observation.get("at")) not in (int, float) or
            not math.isfinite(observation["at"]) or type(observation.get("ttl")) is not int or
            not 1 <= observation["ttl"] <= 30 or type(started) not in (int, float) or not math.isfinite(started)):
        row.update(status="PHYSICAL_OBSERVATION_UNAVAILABLE")
        return row
    row.update(observedAtEpoch=observation["at"], ttlSeconds=observation["ttl"])
    if verdict('tools', {'after_observation': started >= observation['at'],
                         'within_ttl': started <= observation['at'] + observation['ttl']}) != 'VERIFIED':
        row.update(status="PHYSICAL_OBSERVATION_STALE")
        return row
    row.update(status="VERIFIED", physicalHostUid=physical)
    return row


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs-root", required=True)
    parser.add_argument("--catalog-root", required=True)
    args = parser.parse_args(argv)
    runs_root = direct_directory(args.runs_root, "run")
    catalog_root = direct_directory(args.catalog_root, "catalog snapshot")
    require(catalog_root.name == "catalogs" and catalog_root.parent.is_dir() and
            catalog_root.parent.resolve() == catalog_root.parent, "Catalog snapshot root is not owner-local")
    request = bounded_stdin()
    routes = [route(trial, runs_root, catalog_root.parent) for trial in request["trials"]]
    print(json.dumps({"schema": RESULT_SCHEMA, "routes": routes}, ensure_ascii=False, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, ValueError, TypeError, KeyError, json.JSONDecodeError) as error:
        print(json.dumps({"schema": RESULT_SCHEMA, "status": "REJECTED", "reason": str(error)[:240]}, ensure_ascii=False), file=sys.stderr)
        raise SystemExit(2)
