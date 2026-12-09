"""Coordinator observations for staged batch inputs and the next placement decision."""
import json
import math
import subprocess
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

from . import cluster_owner, program_launch as launch


def clock_start():
    return time.time(), time.perf_counter()


def clock_end(start):
    return {"started_at_epoch": start[0], "finished_at_epoch": time.time(),
            "elapsed_seconds": round(time.perf_counter() - start[1], 6)}


def stage_for_run(catalog, name, host, key, body, emit, directory, *, external_artifacts=False):
    """Use the registered archive owner and bind this observation to the intended launch."""
    node = catalog["nodes"][host]
    expected = json.loads(body)["archive_sha256"]
    launch.require(node["adapter"] == "cluster-job" and host in catalog["programs"][name]["profiles"]
                   and isinstance(expected, str) and launch.SHA.fullmatch(expected), "Invalid staged batch binding")
    context = {"run_id": launch.token(key), "attempt": uuid.uuid4().hex,
               "program_sha256": launch.digest(catalog["programs"][name]), "input_sha256": launch.sha(body),
               "route_binding_sha256": launch.execution_binding(catalog, name, host),
               "host_uid": node["uid"], "archive_sha256": expected, "external_artifacts": external_artifacts}
    start = clock_start()
    path = Path(directory) / (key + ".archive-stage-" + context["attempt"] + ".json")
    launch.atomic(path, {**context, "status": "IN_PROGRESS", "started_at_epoch": start[0]})
    try:
        receipt = cluster_owner.stage(node, emit, expected_sha256=expected)
        launch.require(receipt.get("status") == "READY" and receipt.get("sha256") == expected
                       and type(receipt.get("bytes")) is int and receipt["bytes"] > 0
                       and type(receipt.get("reused")) is bool, "Staged archive differs")
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError, KeyboardInterrupt) as error:
        # A lost response cannot establish whether the owner stored the archive.
        row = {**context, **clock_end(start), "status": "UNCONFIRMED", "reason": str(error)[:160]}
        launch.atomic(path, row)
        raise
    row = {**context, **clock_end(start), "status": "STAGED", "bytes": receipt["bytes"], "reused": receipt["reused"]}
    launch.atomic(path, row)
    return receipt, row


def bound_stage(stage, key, input_sha, program_sha, route_sha, host_uid):
    return (isinstance(stage, dict) and stage.get("status") == "STAGED" and
            all(stage.get(k) == v for k, v in (("run_id", key), ("input_sha256", input_sha),
                ("program_sha256", program_sha), ("route_binding_sha256", route_sha), ("host_uid", host_uid))) and
            isinstance(stage.get("archive_sha256"), str) and launch.SHA.fullmatch(stage["archive_sha256"]) and
            isinstance(stage.get("attempt"), str) and len(stage["attempt"]) == 32 and
            type(stage.get("bytes")) is int and stage["bytes"] > 0 and type(stage.get("reused")) is bool)


def measured_window(row):
    if not isinstance(row, dict):
        return False
    start, end, seconds = (row.get(k) for k in ("started_at_epoch", "finished_at_epoch", "elapsed_seconds"))
    return (all(type(v) in (int, float) and math.isfinite(v) for v in (start, end, seconds))
            and 0 < start <= end and 0 <= seconds <= 7 * 86400 and abs(end - start - seconds) <= 0.1)


def collection_binding(record):
    return launch.digest({"run_id": record["run_id"], "request": record["request"],
                          "owner_receipt": record["owner_receipt"],
                          "stage": record["lifecycle"]["phases"]["archive_stage"]})


@contextmanager
def external_collection(root, record):
    """Time the native collector that validates downloaded bytes against its artifact manifest."""
    stage = record.get("lifecycle", {}).get("phases", {}).get("archive_stage", {})
    if record.get("replayed") or stage.get("status") != "STAGED" or not record.get("owner_receipt"):
        yield
        return
    directory = launch.run_directory(root, record["run_id"], create=False)
    path = directory / "external-collection.json"
    with launch.run_lock(directory / ".external-collection.lock"):
        binding = collection_binding(record)
        start = clock_start()
        observation = {"schema": "omc-external-collection/1", "binding": binding, "started_at_epoch": start[0]}
        launch.atomic(path, {**observation, "status": "IN_PROGRESS"})
        try:
            yield
        except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError, KeyboardInterrupt) as error:
            launch.atomic(path, {**observation, **clock_end(start), "status": "UNCONFIRMED", "reason": str(error)[:160]})
            raise
        launch.atomic(path, {**observation, **clock_end(start), "status": "COLLECTED"})


def needs_external_collection(record):
    stage = (record.get("lifecycle") or {}).get("phases", {}).get("archive_stage")
    receipt = record.get("owner_receipt") or {}
    task = receipt.get("task_result") if isinstance(receipt, dict) else None
    return (isinstance(stage, dict) and stage.get("status") == "STAGED" and
            (stage.get("external_artifacts") is True or isinstance(task, dict) and bool(task.get("artifacts"))))


def collected(record, latest=None):
    row = record.get("external_collection")
    phases = record["lifecycle"]["phases"]
    dispatch = phases.get("owner_dispatch")
    receipt = record.get("owner_receipt")
    task = receipt.get("task_result") if isinstance(receipt, dict) else None
    local_end = [p["finished_at_epoch"] for p in (dispatch, phases.get("result_collection"), phases.get("verification"))
                 if measured_window(p)]
    return (measured_window(row) and measured_window(dispatch) and row.get("schema") == "omc-external-collection/1"
            and isinstance(task, dict) and isinstance(task.get("artifacts"), list) and bool(task["artifacts"])
            and isinstance(record.get("request"), dict) and row.get("status") == "COLLECTED"
            and row.get("binding") == collection_binding(record)
            and row["started_at_epoch"] >= max(local_end) and (latest is None or row["finished_at_epoch"] <= latest))


def phase_seconds(record, route_sha, earliest):
    """Read only observed intervals from an otherwise eligible, fresh run."""
    phases = (record.get("lifecycle") or {}).get("phases", {})
    dispatch = phases.get("owner_dispatch", {})
    if not measured_window(dispatch) or dispatch.get("status") != "SUCCEEDED":
        return {}
    result = {"owner_dispatch": dispatch["elapsed_seconds"]}
    collection = phases.get("result_collection", {})
    if (measured_window(collection) and collection.get("status") == "COLLECTED"
            and dispatch["finished_at_epoch"] <= collection["started_at_epoch"]):
        result["result_collection"] = collection["elapsed_seconds"]
        verify = phases.get("verification", {})
        if (measured_window(verify) and verify.get("status") == "VERIFIED"
                and collection["finished_at_epoch"] <= verify["started_at_epoch"]
                and verify.get("expected_stdout_sha256") == verify.get("actual_stdout_sha256")
                == record["request"].get("expected_stdout_sha256") == record.get("stdout_sha256")
                and isinstance(record.get("stdout_sha256"), str)):
            result["verification"] = verify["elapsed_seconds"]
    stage = phases.get("archive_stage")
    request = record["request"]
    receipt = record.get("owner_receipt") or {}
    if (bound_stage(stage, record["run_id"], request["input_sha256"], request["program_sha256"],
                    route_sha, record["execution_host_uid"]) and measured_window(stage)
            and earliest <= stage["started_at_epoch"] <= stage["finished_at_epoch"] <= dispatch["started_at_epoch"]
            and record["execution_owner"] == "cluster-job" and isinstance(receipt, dict) and receipt.get("key") == record["run_id"]
            and receipt.get("status") == "SUCCEEDED" and receipt.get("host_uid") == stage["host_uid"]
            and receipt.get("input_sha256") == stage["input_sha256"]
            and receipt.get("archive_sha256") == stage["archive_sha256"]):
        result["archive_stage"] = stage["elapsed_seconds"]
    if needs_external_collection(record) and collected(record):
        result["external_collection"] = record["external_collection"]["elapsed_seconds"]
    return result
