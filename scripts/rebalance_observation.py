#!/usr/bin/env python3
"""Read-only, scope-labelled inputs for the OMC rebalancer.

This module deliberately reports the namespace visible to the collector.  It
does not discover hosts, benchmark links, reserve resources, or infer that a
driver-reported free GPU allocation is safe to place work on.
"""
import argparse
import csv
import io
import json
import math
import os
from pathlib import Path
import subprocess
import time

UNKNOWN = "UNKNOWN"
MIB = 1024 * 1024


def _integer(value):
    return value if type(value) is int and value >= 0 else None


def _read_int(path):
    try:
        return int(Path(path).read_text().strip())
    except (OSError, ValueError):
        return None


def _meminfo(path="/proc/meminfo"):
    values = {}
    try:
        for line in Path(path).read_text().splitlines():
            key, value = line.split(":", 1)
            if key in {"MemTotal", "MemAvailable"}:
                values[key] = int(value.split()[0]) * 1024
    except (OSError, ValueError, IndexError):
        pass
    return values


def _own_cgroup(cgroup_file="/proc/self/cgroup"):
    try:
        for line in Path(cgroup_file).read_text().splitlines():
            if line.startswith("0::"):
                return line[3:].strip()
    except OSError:
        pass
    return None


def _ancestors(root, relative):
    if relative is None:
        return []
    root = Path(root).resolve()
    leaf = (root / relative.lstrip("/")).resolve()
    try:
        if not leaf.is_relative_to(root):
            return []
    except AttributeError:
        if root not in leaf.parents and leaf != root:
            return []
    result = []
    for item in (leaf, *leaf.parents):
        if item != root and root not in item.parents:
            break
        result.append(item)
        if item == root:
            break
    return result


def _cgroup_limits(root="/sys/fs/cgroup", cgroup_file="/proc/self/cgroup"):
    rows = []
    for directory in _ancestors(root, _own_cgroup(cgroup_file)):
        memory_max = None
        memory_current = None
        try:
            text = (directory / "memory.max").read_text().strip()
            memory_max = None if text == "max" else int(text)
            memory_current = int((directory / "memory.current").read_text().strip())
        except (OSError, ValueError):
            pass
        quota = period = None
        try:
            cpu_max = (directory / "cpu.max").read_text().split()
            if len(cpu_max) == 2 and cpu_max[0] != "max":
                quota, period = int(cpu_max[0]), int(cpu_max[1])
        except (OSError, ValueError):
            pass
        rows.append({"path": str(directory), "memory_max": memory_max,
                     "memory_current": memory_current, "cpu_quota_us": quota,
                     "cpu_period_us": period})
    return rows


def _pressure(resource, root="/proc/pressure"):
    try:
        return (Path(root) / resource).read_text().strip()
    except OSError:
        return UNKNOWN


def _cpuset_count(text):
    """Count Linux cpuset syntax, rejecting malformed rather than guessing."""
    try:
        total = 0
        for item in text.strip().split(","):
            if not item:
                raise ValueError
            ends = item.split("-", 1)
            start = int(ends[0]); end = int(ends[-1])
            if start < 0 or end < start:
                raise ValueError
            total += end - start + 1
        return total if total else None
    except ValueError:
        return None


def _visible_cpu_count(cgroups, logical):
    counts = [logical] if isinstance(logical, int) and logical > 0 else []
    try:
        affinity = len(os.sched_getaffinity(0))
        if affinity:
            counts.append(affinity)
    except (AttributeError, OSError):
        pass
    for row in cgroups:
        directory = Path(row["path"])
        for filename in ("cpuset.cpus.effective", "cpuset.cpus"):
            try:
                count = _cpuset_count((directory / filename).read_text())
                if count:
                    counts.append(count)
                    break
            except OSError:
                continue
    return min(counts) if counts else None


def _cpu_idle_fraction(stat_path="/proc/stat", pause_seconds=0.1, sleeper=time.sleep):
    """One bounded OS-visible sample, not a scheduler reservation signal."""
    def read():
        # guest/guest_nice are already counted in user/nice by Linux.
        fields = Path(stat_path).read_text().splitlines()[0].split()[1:9]
        values = [int(value) for value in fields]
        if len(values) < 5:
            raise ValueError
        return sum(values), values[3] + values[4]
    try:
        before_total, before_idle = read()
        sleeper(pause_seconds)
        after_total, after_idle = read()
        total = after_total - before_total
        idle = after_idle - before_idle
        return idle / total if total > 0 and 0 <= idle <= total else None
    except (OSError, ValueError, IndexError):
        return None


def local_capacity(cgroup_root="/sys/fs/cgroup", cgroup_file="/proc/self/cgroup"):
    """Return only capacity constrained by this process's visible cgroup tree."""
    logical = os.cpu_count()
    cgroups = _cgroup_limits(cgroup_root, cgroup_file)
    cpu_limits = [row["cpu_quota_us"] * 1000 // row["cpu_period_us"] for row in cgroups
                  if row["cpu_quota_us"] is not None and row["cpu_period_us"]]
    visible_cpus = _visible_cpu_count(cgroups, logical)
    if visible_cpus is None:
        capacity = UNKNOWN
    else:
        capacity = min([visible_cpus * 1000, *cpu_limits]) if cpu_limits else visible_cpus * 1000
    memory = _meminfo()
    headrooms = [memory["MemAvailable"]] if "MemAvailable" in memory else []
    headrooms += [max(0, row["memory_max"] - row["memory_current"])
                  for row in cgroups if row["memory_max"] is not None and row["memory_current"] is not None]
    return {"cpu": {"capacity_millicores": capacity, "available_millicores": UNKNOWN,
                     "pressure": _pressure("cpu"),
                     "basis": "OS_VISIBLE_AND_VISIBLE_CGROUP_LIMITS_ONLY"},
            "memory": {"available_bytes": min(headrooms) if headrooms else UNKNOWN,
                       "pressure": _pressure("memory"),
                       "basis": "OS_VISIBLE_AND_VISIBLE_CGROUP_LIMITS_ONLY"},
            "cgroup_limits": cgroups,
            "visibility": "CONTAINER_OR_HOST_NAMESPACE_UNVERIFIED"}


def _unknown_visible():
    """Never use gateway cgroups to fill a remote host's missing fields."""
    return {"cpu": {"capacity_millicores": UNKNOWN, "available_millicores": UNKNOWN,
                     "pressure": UNKNOWN, "basis": "REMOTE_RUNTIME_DID_NOT_REPORT_CAPACITY"},
            "memory": {"available_bytes": UNKNOWN, "pressure": UNKNOWN,
                       "basis": "REMOTE_RUNTIME_DID_NOT_REPORT_CAPACITY"},
            "visibility": "REMOTE_NAMESPACE_NOT_LOCAL_GATEWAY"}


def _number(value):
    try:
        number = float(value)
        return number if number >= 0 and number != float("inf") else None
    except (TypeError, ValueError):
        return None


def local_gpus(run=subprocess.run):
    """Driver telemetry.  Allocation availability remains UNKNOWN by design."""
    fields = "uuid,name,memory.total,memory.used,utilization.gpu"
    try:
        done = run(["nvidia-smi", "--query-gpu=" + fields,
                    "--format=csv,noheader,nounits"], capture_output=True, text=True, timeout=5)
        if done.returncode:
            raise RuntimeError("nvidia-smi failed")
        rows = csv.reader(io.StringIO(done.stdout))
        result = []
        for row in rows:
            if len(row) != 5:
                continue
            uid, name, total, used, utilization = [item.strip() for item in row]
            total_mib, used_mib = _number(total), _number(used)
            dedicated = total_mib is not None and used_mib is not None
            result.append({"uuid": uid or UNKNOWN, "name": name or UNKNOWN,
                           "capacity_bytes": int(total_mib * MIB) if dedicated else UNKNOWN,
                           "used_bytes": int(used_mib * MIB) if dedicated else UNKNOWN,
                           "available_bytes": UNKNOWN,
                           "utilization_percent": _number(utilization) if dedicated else UNKNOWN,
                           "shared_memory": not dedicated,
                           "allocation_state": "DRIVER_REPORTED_NOT_RESERVED" if dedicated else "UMA_OR_DRIVER_UNKNOWN",
                           "status": "OBSERVED" if uid else "UNKNOWN_UUID"})
        return result
    except (OSError, subprocess.SubprocessError, RuntimeError):
        return [{"uuid": UNKNOWN, "capacity_bytes": UNKNOWN, "used_bytes": UNKNOWN,
                 "available_bytes": UNKNOWN, "utilization_percent": UNKNOWN,
                 "shared_memory": UNKNOWN, "allocation_state": "UNKNOWN",
                 "status": "UNAVAILABLE_DRIVER"}]


def _runtime_cpu(hardware, visible):
    capacity = hardware.get("cpu_capacity_millicores", visible["cpu"]["capacity_millicores"])
    capacity = capacity if _integer(capacity) is not None else UNKNOWN
    percent = _number(hardware.get("cpu_percent"))
    available = UNKNOWN
    if capacity != UNKNOWN and percent is not None and percent <= 100:
        # Instantaneous load is an observation only; no scheduler reservation is implied.
        available = max(0, int(capacity * (100 - percent) / 100))
    topology = hardware.get("cpu_topology")
    if not isinstance(topology, dict):
        topology = {"scope": UNKNOWN}
    return {"capacity_millicores": capacity, "available_millicores": available,
            "pressure": visible["cpu"]["pressure"],
            "basis": "VISIBLE_CAPACITY_PLUS_INSTANTANEOUS_HOST_LOAD" if available != UNKNOWN else visible["cpu"]["basis"],
            "status": "OBSERVED" if capacity != UNKNOWN else "UNKNOWN_CAPACITY",
            "topology": topology}


def _runtime_memory(hardware, visible):
    available = hardware.get("memory_available_bytes", visible["memory"]["available_bytes"])
    available = available if _integer(available) is not None else UNKNOWN
    accounting = hardware.get("memory_accounting")
    return {"available_bytes": available, "pressure": visible["memory"]["pressure"],
            "basis": visible["memory"]["basis"],
            "status": "OBSERVED" if available != UNKNOWN else "UNKNOWN_AVAILABLE",
            "accounting": accounting if isinstance(accounting, str) and accounting else UNKNOWN}


def _normalize_gpus(rows):
    normalized = []
    for item in rows if isinstance(rows, list) else []:
        total = _number(item.get("memory_total_mib"))
        used = _number(item.get("memory_used_mib"))
        uid = item.get("uuid")
        dedicated = total is not None and used is not None and item.get("memory_note") != "UNAVAILABLE_AS_DEDICATED_VRAM"
        normalized.append({"uuid": uid if isinstance(uid, str) and uid else UNKNOWN,
                           "name": item.get("name", UNKNOWN),
                           "capacity_bytes": int(total * MIB) if dedicated else UNKNOWN,
                           "used_bytes": int(used * MIB) if dedicated else UNKNOWN,
                           "available_bytes": UNKNOWN,
                           "utilization_percent": _number(item.get("utilization_percent")) if dedicated else UNKNOWN,
                           "shared_memory": not dedicated,
                           "allocation_state": "DRIVER_REPORTED_NOT_RESERVED" if dedicated else "UMA_OR_DRIVER_UNKNOWN",
                           "status": "OBSERVED" if uid else "UNKNOWN_UUID"})
    return normalized


def normalize_topology(topology):
    if topology is None:
        return {"coverage": "UNKNOWN_UNREGISTERED", "links": []}
    if topology.get("schema") != "omc-rebalance-topology/1" or not isinstance(topology.get("links"), list):
        raise ValueError("unknown topology registration")
    links = []
    for row in topology["links"]:
        required = ("from_host_uid", "to_host_uid", "source_boot_id", "target_boot_id",
                    "bandwidth_bytes_per_second", "latency_us", "observed_at_epoch", "ttl_seconds")
        optional = {"from_device_uuid", "to_device_uuid", "source"}
        if set(row) - set(required) - optional or any(not isinstance(row.get(key), str) or not row[key] for key in required[:4]):
            raise ValueError("invalid topology link identity")
        if any(type(row.get(key)) not in (int, float) or not math.isfinite(row[key]) or
               row[key] < (0 if key in ('latency_us', 'observed_at_epoch') else 1) for key in required[4:]) or row['ttl_seconds'] > 300:
            raise ValueError("unmeasured topology link")
        if row.get("source") != "REGISTERED_MEASUREMENT":
            raise ValueError("topology source must be registered measurement")
        links.append({key: row[key] for key in (*required, "source") if key in row})
        for key in ("from_device_uuid", "to_device_uuid"):
            if key in row:
                if not isinstance(row[key], str) or not row[key]:
                    raise ValueError("invalid topology device identity")
                links[-1][key] = row[key]
    return {"coverage": "REGISTERED_DIRECTED_LINKS_ONLY", "links": links}


def network_chu_topology(path, host_uid, now=None):
    """Read a validated CHU snapshot; it grants neither leases nor HSWM access."""
    try:
        from .network_chu import rebalance_topology
        from .placement import load
    except ImportError:
        from network_chu import rebalance_topology
        from placement import load
    return rebalance_topology(load(path), now=now, host_uid=host_uid)


def controlled_link_profiles(rows, host_uid, now=None):
    """Keep verified stream evidence as diagnostics, never topology capacity."""
    if rows is None:
        return []
    if not isinstance(rows, list) or len(rows) > 16:
        raise ValueError("invalid controlled link profile collection")
    try:
        from .rebalance_link_probe import validate_observation
    except ImportError:
        from rebalance_link_probe import validate_observation
    now = time.time() if now is None else now
    try:
        result = [validate_observation(row, host_uid=host_uid, now=now) for row in rows]
    except Exception as error:
        raise ValueError(str(error)) from error
    keys = [(row["link_uid"], row["source_boot_id"], row["target_boot_id"], row["observed_at_epoch"])
            for row in result]
    if len(keys) != len(set(keys)):
        raise ValueError("duplicate controlled link profile")
    return result


def _attach_controlled_profiles(result, rows, now):
    profiles = controlled_link_profiles(rows, result["host_uid"], now)
    for profile in profiles:
        side = "source" if profile["from_host_uid"] == result["host_uid"] else "target"
        if profile[side + "_boot_id"] != result["boot_id"]:
            raise ValueError("Controlled link host boot changed")
    if profiles:
        result["controlled_link_profiles"] = profiles
        result["unknowns"].append("Controlled link stream profiles are diagnostic, not topology capacity, RTT, or contention admission")
    return result


def _attach_network_counter_domains(result, rows, now):
    if rows is None:
        return result
    if not isinstance(rows, list) or len(rows) > 16:
        raise ValueError("invalid network counter domain collection")
    try:
        from .rebalance_network_probe import validate_observation
    except ImportError:
        from rebalance_network_probe import validate_observation
    profiles, seen = [], set()
    for row in rows:
        try:
            profile = validate_observation(row, now=now)
        except Exception as error:
            raise ValueError(str(error)) from error
        local = [endpoint for endpoint in profile["endpoints"] if endpoint["host_uid"] == result["host_uid"]]
        if not local or any(endpoint["boot_id"] != result["boot_id"] for endpoint in local):
            raise ValueError("Network counter domain host/boot changed")
        key = (profile["domain_uid"], profile["observed_at_epoch"])
        if key in seen:
            raise ValueError("duplicate network counter domain observation")
        seen.add(key)
        profiles.append(profile)
    if profiles:
        result["network_counter_domains"] = profiles
        result["unknowns"].append("NIC counters include other traffic; shared fabric capacity and exact background remain unknown")
    return result


def normalize_runtime(runtime, topology=None, now=None, local=None, controlled_profiles=None, network_counter_domains=None):
    """Normalize monitor.py's observation without turning unavailable into zero."""
    if not isinstance(runtime, dict) or runtime.get("schema") != "omc-runtime-observation/1":
        raise ValueError("expected omc-runtime-observation/1")
    host_uid, boot_id = runtime.get("host_uid"), runtime.get("boot_id")
    if not isinstance(host_uid, str) or not host_uid or not isinstance(boot_id, str) or not boot_id:
        raise ValueError("missing host identity")
    observed = runtime.get("observed_at_epoch")
    ttl = runtime.get("ttl_seconds")
    if not isinstance(observed, (int, float)) or not isinstance(ttl, int) or ttl < 1:
        raise ValueError("invalid observation timing")
    now = time.time() if now is None else now
    # `runtime` may arrive through omc-dgx.  Its missing fields must remain
    # missing: the gateway's cgroup resources are unrelated to remote DGX.
    visible = local if local is not None else _unknown_visible()
    hardware = runtime.get("hardware") if isinstance(runtime.get("hardware"), dict) else {}
    status = "STALE_OR_FUTURE" if observed > now or now - observed > ttl else runtime.get("status", "OBSERVED")
    result = {"schema": "omc-rebalance-observation/1", "authority": "OBSERVED",
            "host_uid": host_uid, "boot_id": boot_id, "observed_at_epoch": observed,
            "ttl_seconds": ttl, "status": status,
            "cpu": _runtime_cpu(hardware, visible), "memory": _runtime_memory(hardware, visible),
            "gpus": _normalize_gpus(runtime.get("gpus")), "topology": normalize_topology(topology),
            "admission": {"cpu": "UNKNOWN", "memory": "UNKNOWN", "gpu": "UNKNOWN",
                          "basis": "OBSERVATION_ONLY_OWNER_LEASE_REQUIRED"},
            "visibility": visible["visibility"],
            "unknowns": ["GPU driver usage is not a reservation or allocatable-free guarantee",
                         "Absent topology links are unknown; this collector never speed-tests them"],
            "source": {"runtime_registration_sha256": runtime.get("registration_sha256", UNKNOWN)}}
    return _attach_network_counter_domains(_attach_controlled_profiles(result, controlled_profiles, now), network_counter_domains, now)


def observe_local(host_uid, topology=None, now=None, controlled_profiles=None, network_counter_domains=None):
    if not isinstance(host_uid, str) or not host_uid:
        raise ValueError("host_uid required")
    now = time.time() if now is None else now
    visible = local_capacity()
    boot_id = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    idle = _cpu_idle_fraction()
    cpu = dict(visible["cpu"])
    if cpu["capacity_millicores"] != UNKNOWN and idle is not None:
        cpu["available_millicores"] = max(0, int(cpu["capacity_millicores"] * idle))
        cpu["basis"] = "OS_VISIBLE_CGROUP_CAPACITY_PLUS_100MS_PROC_STAT_IDLE_ESTIMATE"
        cpu["status"] = "OBSERVED_INSTANTANEOUS_NOT_RESERVED"
    else:
        cpu["status"] = "UNKNOWN_AVAILABILITY"
    result = {"schema": "omc-rebalance-observation/1", "authority": "OBSERVED",
            "host_uid": host_uid, "boot_id": boot_id, "observed_at_epoch": now,
            "ttl_seconds": 90, "status": "OBSERVED", "cpu": cpu,
            "memory": visible["memory"], "gpus": local_gpus(), "topology": normalize_topology(topology),
            "admission": {"cpu": "UNKNOWN", "memory": "UNKNOWN", "gpu": "UNKNOWN",
                          "basis": "OBSERVATION_ONLY_OWNER_LEASE_REQUIRED"},
            "visibility": visible["visibility"],
            "unknowns": ["GPU driver usage is not a reservation or allocatable-free guarantee",
                         "Absent topology links are unknown; this collector never speed-tests them"],
            "source": {"runtime_registration_sha256": UNKNOWN}}
    return _attach_network_counter_domains(_attach_controlled_profiles(result, controlled_profiles, now), network_counter_domains, now)


def main():
    parser = argparse.ArgumentParser(description="read-only OMC rebalancer observation normalizer")
    sub = parser.add_subparsers(dest="command", required=True)
    observe = sub.add_parser("observe"); observe.add_argument("--host-uid", required=True)
    runtime = sub.add_parser("normalize-runtime"); runtime.add_argument("--runtime", required=True)
    for command in (observe, runtime):
        source = command.add_mutually_exclusive_group()
        source.add_argument("--topology")
        source.add_argument("--network-chu", help="OMC network CHU; only fresh measured directed links are consumed")
        command.add_argument("--controlled-link-profiles", help="bounded verified link diagnostic list; never topology capacity")
        command.add_argument("--network-counter-domains", help="bounded NIC counter domain observation list")
    args = parser.parse_args()
    data = json.loads(Path(args.runtime).read_text()) if args.command == "normalize-runtime" else None
    topology = json.loads(Path(args.topology).read_text()) if args.topology else None
    if args.network_chu:
        topology = network_chu_topology(args.network_chu, args.host_uid if data is None else data['host_uid'])
    profiles = None
    extra = {}
    if args.controlled_link_profiles or args.network_counter_domains:
        try:
            from .placement import load
        except ImportError:
            from placement import load
        if args.controlled_link_profiles:
            profiles = load(args.controlled_link_profiles)
        if args.network_counter_domains:
            extra["network_counter_domains"] = load(args.network_counter_domains)
    result = (observe_local(args.host_uid, topology, controlled_profiles=profiles, **extra) if args.command == "observe" else
              normalize_runtime(data, topology, controlled_profiles=profiles, **extra))
    if args.network_chu:
        result['source']['network_chu'] = topology['network_chu']
        if 'transfer_profiles' in topology:
            result['transfer_profiles'] = topology['transfer_profiles']
    print(json.dumps(result, sort_keys=True, separators=(",", ":")))


if __name__ == "__main__":
    main()
