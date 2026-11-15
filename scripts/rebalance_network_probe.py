#!/usr/bin/env python3
"""Bounded NIC-counter evidence for explicitly registered OMC endpoint domains.

This collector records interface-total byte counters.  It does not discover a
switch/fabric, infer full duplex, or turn a single controlled stream into a
shared bottleneck capacity.  Conversion into a planner contention model stays
an explicit owner-reviewed step.
"""
from __future__ import annotations

import argparse
import json
import math
import os
from pathlib import Path
import re
import shlex
import subprocess
import time

try:
    from .placement import Refused, atomic, load, require
except ImportError:
    from placement import Refused, atomic, load, require

REGISTRATION_SCHEMA = "omc-network-counter-domain-registration/1"
SNAPSHOT_SCHEMA = "omc-network-interface-counter-snapshot/1"
OBSERVATION_SCHEMA = "omc-network-counter-domain-observation/1"
MAX_INTERVAL_SECONDS = 10
MAX_TTL_SECONDS = 300
UNKNOWN = "UNKNOWN"
_INTERFACE = re.compile(r"^[A-Za-z0-9_.:-]{1,32}$")


def _number(value, label, minimum=0, maximum=2**63 - 1):
    require(type(value) in (int, float) and not isinstance(value, bool) and math.isfinite(value) and minimum <= value <= maximum,
            "Invalid " + label)
    return value


def _pins(value):
    require(isinstance(value, dict) and value and len(value) <= 16 and
            all(isinstance(key, str) and key and (isinstance(item, str) and item or isinstance(item, dict) and item) for key, item in value.items()),
            "Owner source pins required")
    return dict(value)


def _interface(value):
    require(isinstance(value, str) and _INTERFACE.fullmatch(value) and value not in {".", ".."}, "Invalid interface name")
    return value


def validate_registration(value):
    required = {"schema", "domain_uid", "scope", "topology_authority", "member_links"}
    optional = {"direct_tcp_bindings"}
    require(isinstance(value, dict) and required <= set(value) and set(value) - required <= optional and value.get("schema") == REGISTRATION_SCHEMA,
            "Counter domain registration schema")
    require(isinstance(value.get("domain_uid"), str) and value["domain_uid"], "Counter domain UID required")
    require(value.get("scope") == "IDENTIFIED_ENDPOINT_DOMAIN_NOT_FABRIC", "Counter domain scope")
    require(value.get("topology_authority") == "OWNER_REGISTERED", "Counter domain authority")
    rows = value.get("member_links")
    require(isinstance(rows, list) and 1 <= len(rows) <= 16, "Counter domain link bound")
    seen = set(); normalized = []
    for row in rows:
        require(isinstance(row, dict) and set(row) == {"link_uid", "from_host_uid", "to_host_uid", "from_interface", "to_interface"},
                "Counter domain link fields")
        require(all(isinstance(row.get(key), str) and row[key] for key in ("link_uid", "from_host_uid", "to_host_uid")) and
                row["from_host_uid"] != row["to_host_uid"], "Counter domain endpoints")
        require(row["link_uid"] not in seen, "Duplicate counter domain link")
        seen.add(row["link_uid"])
        normalized.append({"link_uid": row["link_uid"], "from_host_uid": row["from_host_uid"], "to_host_uid": row["to_host_uid"],
                           "from_interface": _interface(row["from_interface"]), "to_interface": _interface(row["to_interface"])})
    result = {"schema": REGISTRATION_SCHEMA, "domain_uid": value["domain_uid"], "scope": value["scope"],
            "topology_authority": value["topology_authority"], "member_links": normalized}
    if "direct_tcp_bindings" in value:
        try:
            from . import rebalance_link_probe as link_probe
        except ImportError:
            import rebalance_link_probe as link_probe
        bindings = value["direct_tcp_bindings"]
        require(isinstance(bindings, list) and len(bindings) == 2, "Direct TCP bindings required")
        checked = [link_probe.validate_registration(item) for item in bindings]
        pairs = {(item["source_host_uid"], item["target_host_uid"]) for item in checked}
        require(pairs == {("host:dev-01", "host:dgx"), ("host:dgx", "host:dev-01")}, "Direct TCP binding directions")
        members = {item["link_uid"]: item for item in normalized}
        require({item["link_uid"] for item in checked} == set(members), "Direct TCP binding link identities")
        for item in checked:
            member = members[item["link_uid"]]
            require((item["source_host_uid"], item["target_host_uid"], item["route_identity"]["source_interface"], item["route_identity"]["target_interface"]) ==
                    (member["from_host_uid"], member["to_host_uid"], member["from_interface"], member["to_interface"]),
                    "Direct TCP binding endpoint/interface mismatch")
        direct_forward = next(item for item in checked if item["source_host_uid"] == "host:dev-01")
        direct_reverse = next(item for item in checked if item["source_host_uid"] == "host:dgx")
        require(direct_forward["listener"]["bind_address"] == direct_reverse["listener"]["expected_peer_address"] and
                direct_forward["listener"]["expected_peer_address"] == direct_reverse["listener"]["bind_address"],
                "Direct TCP binding addresses do not invert")
        require(sum(item["payload_bytes"] for item in checked) <= 8 * 1024 * 1024, "Direct TCP aggregate payload bound")
        result["direct_tcp_bindings"] = checked
    return result


def _read_counter(interface, direction, root=Path("/sys/class/net")):
    interface = _interface(interface)
    require(direction in {"rx_bytes", "tx_bytes"}, "Counter direction")
    path = Path(root) / interface / "statistics" / direction
    try:
        # Opening the known sysfs counter directly avoids a shell and bounds
        # the read; interface names were constrained above.
        with path.open("rb") as handle:
            raw = handle.read(64)
    except OSError as error:
        raise Refused("Interface counter unavailable") from error
    require(len(raw) < 64 and raw.endswith(b"\n") and raw[:-1].isdigit(), "Interface counter invalid")
    return int(raw)


def local_snapshot(host_uid, interface, owner_pins, *, now=None, boot_path=Path("/proc/sys/kernel/random/boot_id"), sys_root=Path("/sys/class/net")):
    """Read two exact local counters; remote collection remains owner-routed."""
    require(isinstance(host_uid, str) and host_uid, "Host UID required")
    now = time.time() if now is None else _number(now, "snapshot timestamp", 1)
    try:
        boot = Path(boot_path).read_text(encoding="ascii").strip()
    except OSError as error:
        raise Refused("Boot identity unavailable") from error
    require(boot and len(boot) <= 128, "Boot identity unavailable")
    return {"schema": SNAPSHOT_SCHEMA, "host_uid": host_uid, "interface": _interface(interface), "boot_id": boot,
            "observed_at_epoch": now, "ttl_seconds": MAX_TTL_SECONDS,
            "rx_bytes": _read_counter(interface, "rx_bytes", sys_root), "tx_bytes": _read_counter(interface, "tx_bytes", sys_root),
            "owner_pins": _pins(owner_pins)}


def validate_snapshot(value):
    required = {"schema", "host_uid", "interface", "boot_id", "observed_at_epoch", "ttl_seconds", "rx_bytes", "tx_bytes", "owner_pins"}
    require(isinstance(value, dict) and set(value) == required and value.get("schema") == SNAPSHOT_SCHEMA, "Counter snapshot schema")
    require(isinstance(value.get("host_uid"), str) and value["host_uid"] and isinstance(value.get("boot_id"), str) and value["boot_id"],
            "Counter snapshot identity")
    require(type(value["ttl_seconds"]) is int and 1 <= value["ttl_seconds"] <= MAX_TTL_SECONDS, "Invalid snapshot TTL")
    require(type(value["rx_bytes"]) is int and value["rx_bytes"] >= 0 and type(value["tx_bytes"]) is int and value["tx_bytes"] >= 0,
            "Invalid interface byte counter")
    return {"schema": SNAPSHOT_SCHEMA, "host_uid": value["host_uid"], "interface": _interface(value["interface"]), "boot_id": value["boot_id"],
            "observed_at_epoch": _number(value["observed_at_epoch"], "snapshot timestamp", 1),
            "ttl_seconds": value["ttl_seconds"], "rx_bytes": value["rx_bytes"], "tx_bytes": value["tx_bytes"],
            "owner_pins": _pins(value["owner_pins"])}


def _interval(before, during, after, *, host_uid, interface):
    rows = [validate_snapshot(item) for item in (before, during, after)]
    require(all(row["host_uid"] == host_uid and row["interface"] == interface for row in rows), "Counter endpoint changed")
    require(len({row["boot_id"] for row in rows}) == 1 and len({json.dumps(row["owner_pins"], sort_keys=True) for row in rows}) == 1,
            "Counter boot or owner pins changed")
    times = [row["observed_at_epoch"] for row in rows]
    require(times[0] <= times[1] <= times[2] and 0 < times[2] - times[0] <= MAX_INTERVAL_SECONDS,
            "Counter interval stale/invalid")
    for field in ("rx_bytes", "tx_bytes"):
        require(rows[0][field] <= rows[1][field] <= rows[2][field], "Counter reset/wrap detected")
    return {"host_uid": host_uid, "interface": interface, "boot_id": rows[0]["boot_id"], "owner_pins": rows[0]["owner_pins"],
            "interval_started_at_epoch": times[0], "interval_ended_at_epoch": times[2], "interval_seconds": times[2] - times[0],
            "before_to_during": {field: rows[1][field] - rows[0][field] for field in ("rx_bytes", "tx_bytes")},
            "during_to_after": {field: rows[2][field] - rows[1][field] for field in ("rx_bytes", "tx_bytes")},
            "total": {field: rows[2][field] - rows[0][field] for field in ("rx_bytes", "tx_bytes")}}


def observe(registration, before, during, after, *, observed_at_epoch=None):
    """Correlate registered endpoint interface counters, without capacity claims.

    Inputs are maps keyed by ``host_uid`` holding before/during/after snapshots.
    Every registered endpoint must be present; unrelated snapshots are rejected.
    """
    reg = validate_registration(registration)
    endpoints = {}
    for link in reg["member_links"]:
        require(link["from_host_uid"] not in endpoints or endpoints[link["from_host_uid"]] == link["from_interface"],
                "Counter endpoint host/interface ambiguous")
        require(link["to_host_uid"] not in endpoints or endpoints[link["to_host_uid"]] == link["to_interface"],
                "Counter endpoint host/interface ambiguous")
        endpoints[link["from_host_uid"]] = link["from_interface"]
        endpoints[link["to_host_uid"]] = link["to_interface"]
    require(all(isinstance(items, dict) and set(items) == set(endpoints) for items in (before, during, after)),
            "Counter snapshot endpoint set")
    endpoint_rows = [_interval(before[uid], during[uid], after[uid], host_uid=uid, interface=interface)
                     for uid, interface in sorted(endpoints.items())]
    pins = {json.dumps(item["owner_pins"], sort_keys=True) for item in endpoint_rows}
    require(len(pins) == 1, "Counter owner pins differ")
    now = time.time() if observed_at_epoch is None else _number(observed_at_epoch, "observation timestamp", 1)
    for phase in (before, during, after):
        for item in phase.values():
            checked = validate_snapshot(item)
            require(0 <= now - checked["observed_at_epoch"] <= checked["ttl_seconds"], "Counter snapshot stale/future")
    return {"schema": OBSERVATION_SCHEMA, "status": "VERIFIED", "domain_uid": reg["domain_uid"], "scope": reg["scope"],
            "topology_authority": reg["topology_authority"], "member_links": reg["member_links"], "observed_at_epoch": now,
            "ttl_seconds": MAX_TTL_SECONDS, "endpoints": endpoint_rows,
            "counter_scope": "INTERFACE_TOTAL_INCLUDES_OTHER_STACK_TRAFFIC", "background_bytes_per_second": UNKNOWN,
            "counter_capture_uncertainty": "CROSS_HOST_SYSFS_SNAPSHOTS_NOT_ATOMIC", "capacity_semantics": UNKNOWN,
            "shared_bottleneck_inference": "NOT_ESTABLISHED", "execution_authority": False}


def validate_observation(value, *, now=None):
    required = {"schema", "status", "domain_uid", "scope", "topology_authority", "member_links", "observed_at_epoch", "ttl_seconds",
                "endpoints", "counter_scope", "background_bytes_per_second", "counter_capture_uncertainty", "capacity_semantics", "shared_bottleneck_inference", "execution_authority"}
    optional = {"stream_schedule", "stream_receipts", "stream_elapsed_interpretation"}
    require(isinstance(value, dict) and required <= set(value) and set(value) - required <= optional and value.get("schema") == OBSERVATION_SCHEMA and value.get("status") == "VERIFIED",
            "Counter observation schema")
    reg = validate_registration({key: value[key] for key in ("schema", "domain_uid", "scope", "topology_authority", "member_links")}
                                | {"schema": REGISTRATION_SCHEMA})
    # The reconstruction above deliberately reuses the exact registration validator.
    require(value["counter_scope"] == "INTERFACE_TOTAL_INCLUDES_OTHER_STACK_TRAFFIC" and
            value["background_bytes_per_second"] == UNKNOWN and value["counter_capture_uncertainty"] == "CROSS_HOST_SYSFS_SNAPSHOTS_NOT_ATOMIC" and value["capacity_semantics"] == UNKNOWN and
            value["shared_bottleneck_inference"] == "NOT_ESTABLISHED" and value["execution_authority"] is False,
            "Counter observation must remain diagnostic")
    timestamp = _number(value["observed_at_epoch"], "observation timestamp", 1)
    require(int(_number(value["ttl_seconds"], "observation TTL", 1, MAX_TTL_SECONDS)) == MAX_TTL_SECONDS, "Counter observation TTL")
    if now is not None:
        require(0 <= _number(now, "current timestamp", 1) - timestamp <= value["ttl_seconds"], "Counter observation stale/future")
    endpoints = value["endpoints"]
    expected = {(link["from_host_uid"], link["from_interface"]) for link in reg["member_links"]} | {(link["to_host_uid"], link["to_interface"]) for link in reg["member_links"]}
    require(isinstance(endpoints, list) and len(endpoints) == len(expected), "Counter observation endpoint count")
    actual = {(row.get("host_uid"), row.get("interface")) for row in endpoints if isinstance(row, dict)}
    require(actual == expected, "Counter observation endpoint identity")
    for row in endpoints:
        require(isinstance(row.get("boot_id"), str) and row["boot_id"] and isinstance(row.get("owner_pins"), dict), "Counter endpoint proof")
        started = _number(row.get("interval_started_at_epoch"), "counter interval start", 1)
        ended = _number(row.get("interval_ended_at_epoch"), "counter interval end", 1)
        require(0 < ended - started <= MAX_INTERVAL_SECONDS and row.get("interval_seconds") == ended - started,
                "Counter interval")
        for phase in ("before_to_during", "during_to_after", "total"):
            require(isinstance(row.get(phase), dict) and set(row[phase]) == {"rx_bytes", "tx_bytes"}, "Counter phase")
            _number(row[phase]["rx_bytes"], "RX delta"); _number(row[phase]["tx_bytes"], "TX delta")
        for field in ("rx_bytes", "tx_bytes"):
            require(row["total"][field] == row["before_to_during"][field] + row["during_to_after"][field],
                    "Counter delta sum")
    require(len({json.dumps(row["owner_pins"], sort_keys=True) for row in endpoints}) == 1, "Counter endpoint pins differ")
    present = optional & set(value)
    require(not present or present == optional, "Counter stream evidence incomplete")
    if present:
        try:
            from . import rebalance_link_probe as link_probe
        except ImportError:
            import rebalance_link_probe as link_probe
        schedule, receipts = value["stream_schedule"], value["stream_receipts"]
        require(isinstance(schedule, dict) and schedule.get("kind") in {"SERIAL_REGISTERED_DIRECT_TCP_DIRECTIONS", "PAIRED_CONCURRENT_REGISTERED_DIRECT_TCP"} and
                type(schedule.get("aggregate_payload_bytes")) is int and 1 <= schedule["aggregate_payload_bytes"] <= 8 * 1024 * 1024 and
                schedule.get("on_wire_overlap") == UNKNOWN and schedule.get("sample_phase") ==
                ({"SERIAL_REGISTERED_DIRECT_TCP_DIRECTIONS": "BETWEEN_SERIAL_FLOWS", "PAIRED_CONCURRENT_REGISTERED_DIRECT_TCP": "POST_PAIRED_FLOWS"}[schedule["kind"]]) and
                isinstance(receipts, list) and len(receipts) == 2 and
                value["stream_elapsed_interpretation"] == "BYTE_RECEIPT_ONLY_NOT_LINK_BANDWIDTH", "Counter stream evidence")
        require(sum(row.get("bytes", -1) for row in receipts if isinstance(row, dict)) == schedule["aggregate_payload_bytes"], "Counter stream payload evidence")
        links = {(row["link_uid"], row["from_host_uid"], row["to_host_uid"]): row for row in value["member_links"]}
        endpoint_boots = {row["host_uid"]: row["boot_id"] for row in value["endpoints"]}
        require(len(links) == 2, "Counter receipt registered links")
        for receipt in receipts:
            require(isinstance(receipt, dict) and (receipt.get("link_uid"), receipt.get("from_host_uid"), receipt.get("to_host_uid")) in links and
                    receipt.get("owner_pins") == value["endpoints"][0]["owner_pins"] and
                    receipt.get("source_boot_id") == endpoint_boots.get(receipt.get("from_host_uid")) and
                    receipt.get("target_boot_id") == endpoint_boots.get(receipt.get("to_host_uid")) and
                    receipt.get("worker_sha256") == link_probe.worker_sha256() and
                    type(receipt.get("bytes")) is int and receipt["bytes"] > 0, "Counter receipt identity/pin")
    return dict(value)


def _remote_snapshot(base, host_uid, interface, owner_pins):
    """Read one owner-granted NIC using signed native RPC, never source."""
    try:
        from . import metahumo_native
    except ImportError:
        import metahumo_native
    require(host_uid == 'host:dgx', 'Registered DGX counter route required')
    try:
        row = metahumo_native.call('dgx', 'diagnostic', {'kind': 'counter', 'interface': _interface(interface)}, timeout=8)
    except (ValueError, OSError, subprocess.SubprocessError) as error:
        raise Refused('Remote native interface counter unavailable') from error
    return validate_snapshot({'schema': SNAPSHOT_SCHEMA, 'host_uid': host_uid, 'interface': interface,
                              'boot_id': row.get('boot_id'), 'observed_at_epoch': time.time(), 'ttl_seconds': MAX_TTL_SECONDS,
                              'rx_bytes': row.get('rx_bytes'), 'tx_bytes': row.get('tx_bytes'), 'owner_pins': owner_pins})


def active_registered_collection(owner, registration, *, paired=False):
    """Run bounded, known dev-01/DGX byte streams while sampling NIC counters.

    This is deliberately restricted to the owner-pinned registered pair.  The
    Direct-TCP stream receipts prove payload bytes only; their elapsed time is never
    promoted to link capacity.  Paired runs retain only host-side scheduling
    overlap; they never establish an on-wire bottleneck by themselves.
    """
    require(type(paired) is bool, "Paired direct collection flag")
    reg = validate_registration(registration)
    require(len(reg["member_links"]) == 2, "Both registered directions required")
    forward = next((row for row in reg["member_links"] if row["from_host_uid"] == "host:dev-01" and row["to_host_uid"] == "host:dgx"), None)
    reverse = next((row for row in reg["member_links"] if row["from_host_uid"] == "host:dgx" and row["to_host_uid"] == "host:dev-01"), None)
    require(forward is not None and reverse is not None and forward["from_interface"] == reverse["to_interface"] and
            forward["to_interface"] == reverse["from_interface"], "Known registered endpoint directions required")
    try:
        from . import network_transfer_probe as ssh_probe
        from . import rebalance_link_probe as link_probe
    except ImportError:
        import network_transfer_probe as ssh_probe
        import rebalance_link_probe as link_probe
    owner = ssh_probe.verify_shared_owner(owner)
    bindings = reg.get("direct_tcp_bindings")
    require(bindings is not None, "Direct TCP bindings are required for LAN counter collection")
    boots, pins = link_probe.bounded_live_boots(owner), ssh_probe.route(owner)[0]
    prepared = [link_probe.prepare(item, boots, owner_pins=pins) for item in bindings]
    direct_forward = next(item for item in prepared if item["registration"]["source_host_uid"] == "host:dev-01")
    direct_reverse = next(item for item in prepared if item["registration"]["source_host_uid"] == "host:dgx")
    _, base = ssh_probe.route(owner)
    local_before = local_snapshot("host:dev-01", forward["from_interface"], pins)
    remote_before = _remote_snapshot(base, "host:dgx", forward["to_interface"], pins)
    # Both helpers take the shared lock/no-active gate and revalidate route and
    # boot pins.  SSH carries only the bounded remote launcher/control channel;
    # each measured payload is direct TCP over its registered LAN binding.
    if paired:
        pair = link_probe.active_direct_pair(owner, direct_forward, direct_reverse)
        first, second = pair["receipts"]
        local_between = local_snapshot("host:dev-01", forward["from_interface"], pins)
        remote_between = _remote_snapshot(base, "host:dgx", forward["to_interface"], pins)
        schedule = {"kind": "PAIRED_CONCURRENT_REGISTERED_DIRECT_TCP", "aggregate_payload_bytes": pair["aggregate_payload_bytes"],
                    "on_wire_overlap": UNKNOWN, "sample_phase": "POST_PAIRED_FLOWS"}
    else:
        first = link_probe.active_dev_to_dgx(owner, direct_forward)
        local_between = local_snapshot("host:dev-01", forward["from_interface"], pins)
        remote_between = _remote_snapshot(base, "host:dgx", forward["to_interface"], pins)
        second = link_probe.active_dgx_to_dev(owner, direct_reverse)
        schedule = {"kind": "SERIAL_REGISTERED_DIRECT_TCP_DIRECTIONS", "aggregate_payload_bytes": first["bytes"] + second["bytes"],
                    "on_wire_overlap": UNKNOWN, "sample_phase": "BETWEEN_SERIAL_FLOWS"}
    local_after = local_snapshot("host:dev-01", forward["from_interface"], pins)
    remote_after = _remote_snapshot(base, "host:dgx", forward["to_interface"], pins)
    require(link_probe.bounded_live_boots(owner) == boots and ssh_probe.route(owner)[0] == pins,
            "Owner boot/route changed during counter collection")
    before = {"host:dev-01": local_before, "host:dgx": remote_before}
    during = {"host:dev-01": local_between, "host:dgx": remote_between}
    after = {"host:dev-01": local_after, "host:dgx": remote_after}
    value = observe(reg, before, during, after)
    receipts = []
    for receipt, link in ((first, forward), (second, reverse)):
        receipts.append({**receipt, "link_uid": link["link_uid"], "from_host_uid": link["from_host_uid"], "to_host_uid": link["to_host_uid"],
                         "source_boot_id": boots[link["from_host_uid"]], "target_boot_id": boots[link["to_host_uid"]], "owner_pins": pins})
    value.update({"stream_schedule": schedule, "stream_receipts": receipts,
                  "stream_elapsed_interpretation": "BYTE_RECEIPT_ONLY_NOT_LINK_BANDWIDTH"})
    return value


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    snap = sub.add_parser("snapshot", help="capture local NIC counters only")
    snap.add_argument("--host-uid", required=True); snap.add_argument("--interface", required=True)
    snap.add_argument("--owner-pins", required=True); snap.add_argument("--out", required=True)
    analyze = sub.add_parser("analyze", help="correlate three caller-supplied snapshot maps")
    analyze.add_argument("--registration", required=True); analyze.add_argument("--before", required=True)
    analyze.add_argument("--during", required=True); analyze.add_argument("--after", required=True); analyze.add_argument("--out", required=True)
    collect = sub.add_parser("collect", help="run the reviewed serial registered byte receipts with NIC counters")
    collect.add_argument("--owner", required=True, type=Path); collect.add_argument("--registration", required=True)
    collect.add_argument("--out", required=True); collect.add_argument("--execute", action="store_true"); collect.add_argument("--paired", action="store_true")
    args = parser.parse_args(argv)
    try:
        if args.command == "snapshot":
            result = local_snapshot(args.host_uid, args.interface, load(args.owner_pins))
        elif args.command == "analyze":
            result = observe(load(args.registration), load(args.before), load(args.during), load(args.after))
            validate_observation(result)
        else:
            require(args.execute, "Counter collection requires explicit --execute")
            result = active_registered_collection(args.owner, load(args.registration), paired=args.paired)
        atomic(Path(args.out), result)
        return 0
    except (Refused, OSError, ValueError, json.JSONDecodeError, RuntimeError, TimeoutError, subprocess.SubprocessError) as error:
        print("REFUSED: " + str(error), file=os.sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
