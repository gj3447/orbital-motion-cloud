"""Read the exact managed cgroup memory evidence for one feedback scratch run."""
from __future__ import annotations

import json
import math
import os
from pathlib import Path
import platform
import re
import time


SCHEMA = "omc-feedback-memory-snapshot/1"
DELTA_SCHEMA = "omc-feedback-memory-delta/1"
RUN_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}\Z")
RESERVATION_ID = re.compile(r"[a-f0-9]{32}\Z")
COUNTERS = ("high", "max", "oom", "oom_kill")
PSI_KINDS = ("some", "full")


def _unknown(run_id: str, reason: str, captured_at: float) -> dict:
    return {"schema": SCHEMA, "status": "UNKNOWN", "run_id": run_id,
            "captured_at_epoch": captured_at, "reason": reason[:200]}


def _regular_json(path: Path, label: str) -> dict:
    info = path.lstat()
    if not path.is_file() or path.is_symlink() or info.st_size > 256 * 1024:
        raise ValueError(label + " is not a bounded direct JSON file")
    value = json.loads(path.read_bytes())
    if not isinstance(value, dict):
        raise ValueError(label + " is not a JSON object")
    return value


def _relative_cgroup(cgroup_file: Path) -> str:
    for line in cgroup_file.read_text().splitlines():
        if line.startswith("0::"):
            relative = line[3:].strip()
            if relative.startswith("/"):
                return relative
    raise ValueError("cgroup v2 path is unavailable")


def _number(path: Path, label: str, *, allow_max: bool = False) -> int | None:
    value = path.read_text().strip()
    if allow_max and value == "max":
        return None
    if not value.isdigit():
        raise ValueError(label + " is invalid")
    return int(value)


def _events(path: Path) -> dict:
    rows = {}
    for line in path.read_text().splitlines():
        key, separator, value = line.partition(" ")
        if not separator or not value.isdigit() or key in rows:
            raise ValueError("memory.events.local is invalid")
        rows[key] = int(value)
    if not all(name in rows for name in COUNTERS):
        raise ValueError("memory.events.local lacks required counters")
    return {name: rows[name] for name in COUNTERS}


def _psi(path: Path) -> dict:
    rows = {}
    for line in path.read_text().splitlines():
        fields = dict(part.partition("=")[::2] for part in line.split()[1:])
        kind = line.partition(" ")[0]
        if kind not in PSI_KINDS or set(fields) != {"avg10", "avg60", "avg300", "total"}:
            raise ValueError("memory.pressure is invalid")
        if not fields["total"].isdigit():
            raise ValueError("memory.pressure total is invalid")
        rows[kind] = int(fields["total"])
    if set(rows) != set(PSI_KINDS):
        raise ValueError("memory.pressure lacks some/full")
    return rows


def capture(run_id: str, *, artifact_dir: Path | None = None, lease_root: Path | None = None,
            cgroup_root: Path = Path("/sys/fs/cgroup"), cgroup_file: Path = Path("/proc/self/cgroup"),
            platform_name: str | None = None, captured_at: float | None = None) -> dict:
    """Return OBSERVED only when current process and lease bind the same cgroup."""
    captured_at = time.time() if captured_at is None else captured_at
    if not RUN_ID.fullmatch(run_id):
        return _unknown(run_id, "INVALID_RUN_ID", captured_at)
    if platform_name is None:
        platform_name = platform.system()
    if platform_name != "Linux":
        return _unknown(run_id, "CGROUP_V2_LINUX_REQUIRED", captured_at)
    try:
        configured_artifact = os.environ.get("STORAGE_ARTIFACT_DIR") if artifact_dir is None else artifact_dir
        if configured_artifact is None:
            raise ValueError("managed artifact directory is unavailable")
        artifact = Path(configured_artifact).absolute()
        if not artifact.is_dir() or artifact.is_symlink() or artifact.name != "artifacts" or artifact.resolve() != artifact:
            raise ValueError("managed artifact directory is unavailable")
        work = artifact.parent
        match = re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}-([a-f0-9]{32})", work.name)
        if match is None or work.parent.name != "runs":
            raise ValueError("managed reservation identity is unavailable")
        reservation_id = match.group(1)
        root = Path(cgroup_root).resolve()
        relative = _relative_cgroup(Path(cgroup_file))
        scope = "omc-managed-" + reservation_id + ".scope"
        if scope not in Path(relative).parts:
            raise ValueError("process is outside the managed reservation cgroup")
        cgroup = (root / relative.lstrip("/")).resolve()
        if not cgroup.is_dir() or not cgroup.is_relative_to(root):
            raise ValueError("managed cgroup is unavailable")
        leases = Path.home() / ".local/state/storage-guard/leases" if lease_root is None else Path(lease_root)
        lease = _regular_json(leases / (reservation_id + ".json"), "managed lease")
        if lease.get("id") != reservation_id or lease.get("child_pid") != os.getpid() or \
                lease.get("scope_unit") != scope or lease.get("ram_limit_bytes") != 3 * 1024**3 or \
                lease.get("swap_limit_bytes") != 0:
            raise ValueError("managed lease does not bind this process")
        maximum = _number(cgroup / "memory.max", "memory.max", allow_max=True)
        peak = _number(cgroup / "memory.peak", "memory.peak")
        events = _events(cgroup / "memory.events.local")
        pressure = _psi(cgroup / "memory.pressure")
        info = cgroup.stat()
        return {"schema": SCHEMA, "status": "OBSERVED", "run_id": run_id,
                "captured_at_epoch": captured_at, "reservation_id": reservation_id,
                "scope_unit": scope, "cgroup": {"relative_path": relative, "device": info.st_dev, "inode": info.st_ino},
                "memory_max_bytes": maximum, "memory_peak_bytes": peak,
                "events_local": events, "pressure_total_usec": pressure}
    except (KeyError, OSError, ValueError, json.JSONDecodeError) as error:
        return _unknown(run_id, str(error), captured_at)


def delta(start: dict, finish: dict) -> dict:
    """Compare two bound snapshots without treating cgroup high-water values as additive."""
    if not isinstance(start, dict) or not isinstance(finish, dict):
        return {"schema": DELTA_SCHEMA, "status": "UNKNOWN", "reason": "INVALID_SNAPSHOT"}
    if start.get("status") != "OBSERVED" or finish.get("status") != "OBSERVED":
        return {"schema": DELTA_SCHEMA, "status": "UNKNOWN", "run_id": finish.get("run_id", start.get("run_id")),
                "reason": "START_OR_FINISH_CGROUP_OBSERVATION_UNKNOWN"}
    identity = ("run_id", "reservation_id", "scope_unit", "cgroup", "memory_max_bytes")
    if any(start.get(key) != finish.get(key) for key in identity):
        return {"schema": DELTA_SCHEMA, "status": "UNKNOWN", "run_id": finish.get("run_id"),
                "reason": "CGROUP_OR_LEASE_BINDING_CHANGED"}
    if not all(isinstance(row.get("captured_at_epoch"), (int, float)) and math.isfinite(row["captured_at_epoch"])
               for row in (start, finish)) or finish["captured_at_epoch"] < start["captured_at_epoch"]:
        return {"schema": DELTA_SCHEMA, "status": "UNKNOWN", "run_id": finish.get("run_id"),
                "reason": "CAPTURE_CLOCK_REVERSED"}
    deltas = {}
    for group, names in (("events_local", COUNTERS), ("pressure_total_usec", PSI_KINDS)):
        value = {}
        for name in names:
            before, after = start[group].get(name), finish[group].get(name)
            if not isinstance(before, int) or not isinstance(after, int) or before < 0 or after < before:
                return {"schema": DELTA_SCHEMA, "status": "UNKNOWN", "run_id": finish.get("run_id"),
                        "reason": "COUNTER_ROLLBACK:" + group + ":" + name}
            value[name] = after - before
        deltas[group] = value
    before_peak, after_peak = start["memory_peak_bytes"], finish["memory_peak_bytes"]
    if not isinstance(before_peak, int) or not isinstance(after_peak, int) or after_peak < before_peak:
        return {"schema": DELTA_SCHEMA, "status": "UNKNOWN", "run_id": finish.get("run_id"),
                "reason": "COUNTER_ROLLBACK:memory_peak"}
    return {"schema": DELTA_SCHEMA, "status": "OBSERVED", "run_id": finish["run_id"],
            "reservation_id": finish["reservation_id"], "scope_unit": finish["scope_unit"],
            "cgroup": finish["cgroup"], "memory_max_bytes": finish["memory_max_bytes"],
            "memory_peak_start_bytes": before_peak, "memory_peak_finish_bytes": after_peak,
            "memory_peak_growth_bytes": after_peak - before_peak,
            "events_local_delta": deltas["events_local"], "pressure_total_usec_delta": deltas["pressure_total_usec"],
            "started_at_epoch": start["captured_at_epoch"], "finished_at_epoch": finish["captured_at_epoch"]}
