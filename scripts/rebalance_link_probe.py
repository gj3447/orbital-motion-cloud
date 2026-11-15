#!/usr/bin/env python3
"""Bounded endpoint-controlled TCP evidence for an OMC directed link.

This does not discover addresses, install a listener, or create a contention
model from an SSH route.  A caller must provide an owner-registered exact LAN
bind/peer pair.  The resulting stream rate is a current effective application
path observation, never a nominal NIC/physical-link capacity or RTT.
"""
from __future__ import annotations

import argparse
import contextlib
from concurrent.futures import ThreadPoolExecutor
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import socket
import struct
import subprocess
import sys
import time
import re
import shlex
import select
import secrets
from datetime import datetime, timezone
import math
import sqlite3
import stat

try:
    from .placement import Refused, atomic, digest, load, require
    from . import metahumo_native
except ImportError:
    from placement import Refused, atomic, digest, load, require
    import metahumo_native

SCHEMA = "omc-link-probe-registration/1"
OBSERVATION_SCHEMA = "omc-controlled-link-observation/1"
MAX_PAYLOAD = 8 * 1024 * 1024
MAX_WALL_SECONDS = 10
KNOWN_JOB_STATES = {"QUEUED", "START_INTENT", "CANCEL_REQUESTED", "SUCCEEDED", "FAILED", "CANCELLED", "REJECTED"}
TCP_INFO_SCOPE = "LINUX_TCP_INFO_SMOOTHED_RTT_NOT_SERVICE_LATENCY"
UNKNOWN = "UNKNOWN"

# The exact same bounded worker is started at either registered endpoint.  It
# receives no shell text or filename and accepts one peer only.
WORKER = r'''import hashlib,json,socket,sys,time,math
bind,peer,limit,token=json.loads(sys.argv[1])
family=socket.AF_INET6 if ':' in bind else socket.AF_INET
s=socket.socket(family,socket.SOCK_STREAM); s.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1)
s.bind((bind,0)); s.listen(1); deadline=time.monotonic()+10; s.settimeout(max(.001,deadline-time.monotonic()))
print(json.dumps({'port':s.getsockname()[1],'worker_sha256':token}),flush=True)
c,address=s.accept(); c.settimeout(10)
if time.monotonic()>=deadline: raise TimeoutError('receiver deadline exceeded')
actual=address[0].split('%',1)[0]
if actual != peer: raise RuntimeError('unexpected peer')
remaining=limit; h=hashlib.sha256(); started=time.monotonic()
while remaining:
 if time.monotonic()>=deadline: raise TimeoutError('receiver deadline exceeded')
 c.settimeout(max(.001,deadline-time.monotonic()))
 data=c.recv(min(65536,remaining))
 if not data: raise RuntimeError('short payload')
 h.update(data); remaining-=len(data)
if time.monotonic()>=deadline: raise TimeoutError('receiver deadline exceeded')
c.settimeout(max(.001,deadline-time.monotonic()))
extra=c.recv(1)
if extra: raise RuntimeError('payload exceeds bound')
elapsed=(time.monotonic()-started)*1000
if not math.isfinite(elapsed) or elapsed<=0 or elapsed>10000: raise RuntimeError('receiver deadline exceeded')
ack=json.dumps({'bytes':limit,'sha256':h.hexdigest()},separators=(',',':')).encode()+b'\n'
if time.monotonic()>=deadline: raise TimeoutError('receiver deadline exceeded')
c.settimeout(max(.001,deadline-time.monotonic())); c.sendall(ack); c.shutdown(socket.SHUT_WR); c.close(); s.close()
print(json.dumps({'bytes':limit,'sha256':h.hexdigest(),'receiver_stream_elapsed_ms':elapsed}),flush=True)
'''


def worker_sha256():
    # DW implementation-bundle identity; actual remote ELF is independently
    # pinned by signed transport and retained in each remote receipt.
    native = Path(__file__).resolve().parents[1] / 'native/p2p-transfer/src/resource/diagnostic.rs'
    return hashlib.sha256(WORKER.encode() + b'\0' + native.read_bytes()).hexdigest()


def _address(value, name):
    require(isinstance(value, str) and value, name + " required")
    try:
        parsed = ipaddress.ip_address(value)
    except ValueError as error:
        raise Refused(name + " must be an IP address") from error
    require(not parsed.is_unspecified and not parsed.is_multicast, name + " must be exact unicast address")
    return str(parsed)


def validate_registration(value):
    """Return a normalized immutable registration; reject wildcard discovery."""
    require(isinstance(value, dict) and set(value) == {"schema", "link_uid", "source_host_uid", "target_host_uid",
            "listener", "route_identity", "payload_bytes", "ttl_seconds"} and value.get("schema") == SCHEMA, "Link probe registration schema")
    require(all(isinstance(value.get(key), str) and value[key] for key in ("link_uid", "source_host_uid", "target_host_uid")),
            "Link probe identities required")
    require(value["source_host_uid"] != value["target_host_uid"], "Link probe endpoints must differ")
    require(type(value["payload_bytes"]) is int and 1 <= value["payload_bytes"] <= MAX_PAYLOAD, "Link probe payload bound")
    require(type(value["ttl_seconds"]) is int and 1 <= value["ttl_seconds"] <= 300, "Link probe TTL bound")
    listener = value["listener"]
    require(isinstance(listener, dict) and set(listener) == {"host_uid", "bind_address", "expected_peer_address"},
            "Link probe listener fields")
    require(listener["host_uid"] in (value["source_host_uid"], value["target_host_uid"]), "Listener must be an endpoint")
    route = value["route_identity"]
    require(isinstance(route, dict) and set(route) == {"scope", "source_interface", "target_interface"} and
            route.get("scope") in {"REGISTERED_LAN_PATH", "REGISTERED_OVERLAY_PATH"} and
            all(isinstance(route.get(key), str) and route[key] for key in ("source_interface", "target_interface")),
            "Link probe route identity")
    return {"schema": SCHEMA, "link_uid": value["link_uid"], "source_host_uid": value["source_host_uid"],
            "target_host_uid": value["target_host_uid"], "listener": {"host_uid": listener["host_uid"],
            "bind_address": _address(listener["bind_address"], "listener bind address"),
            "expected_peer_address": _address(listener["expected_peer_address"], "listener peer address")},
            "route_identity": dict(route),
            "payload_bytes": value["payload_bytes"], "ttl_seconds": value["ttl_seconds"]}


def prepare(registration, boots, *, owner_pins):
    """Bind declared endpoints to fresh owner observations without probing."""
    item = validate_registration(registration)
    require(isinstance(boots, dict), "Endpoint boot observations required")
    for uid in (item["source_host_uid"], item["target_host_uid"]):
        require(isinstance(boots.get(uid), str) and boots[uid], "Endpoint boot identity unavailable")
    require(isinstance(owner_pins, dict) and set(owner_pins) == {"fleet_sha256", "hosts_sha256", "route_uid", "route_digest", "route"},
            "Owner route pins required")
    require(all(isinstance(owner_pins[key], str) and owner_pins[key] for key in
                ("fleet_sha256", "hosts_sha256", "route_uid", "route_digest")) and
            isinstance(owner_pins["route"], dict) and owner_pins["route"], "Invalid owner route pin")
    return {"schema": "omc-link-probe-prepared/1", "registration": item, "boots": {uid: boots[uid] for uid in
            (item["source_host_uid"], item["target_host_uid"])}, "owner_pins": dict(owner_pins),
            "worker_sha256": worker_sha256(), "execution_authority": False}


def _readline(stream, state, *, deadline, limit=4096):
    """Incremental binary line reader; partial output cannot extend deadline."""
    buffer = state.setdefault("buffer", bytearray())
    while b"\n" not in buffer:
        remaining = deadline - time.monotonic()
        require(remaining > 0, "Bounded worker handshake timed out")
        ready, _, _ = select.select([stream], [], [], remaining)
        require(ready, "Bounded worker handshake timed out")
        part = os.read(stream.fileno(), min(4096, limit + 1 - len(buffer)))
        require(part, "Bounded worker handshake missing")
        buffer.extend(part)
        require(len(buffer) <= limit + 1, "Bounded worker output exceeded")
    row, _, tail = bytes(buffer).partition(b"\n")
    state["buffer"] = bytearray(tail)
    require(len(row) <= limit, "Bounded worker output exceeded")
    try:
        return json.loads(row)
    except json.JSONDecodeError as error:
        raise Refused("Invalid worker JSON") from error


def _finish(process, *, deadline):
    remaining = deadline - time.monotonic()
    require(remaining > 0, "Controlled stream deadline expired")
    try:
        out, err = process.communicate(timeout=remaining)
    except subprocess.TimeoutExpired as error:
        process.kill(); process.communicate()
        raise Refused("Controlled stream deadline expired") from error
    require(process.returncode == 0, "Endpoint worker failed: " + err.decode(errors="replace")[-300:])
    require(len(out) <= 4096 and len(err) <= 4096, "Endpoint worker output exceeded")


def _local_listener(bind, peer, payload, timeout=MAX_WALL_SECONDS):
    token = worker_sha256()
    args = json.dumps([bind, peer, payload, token], separators=(",", ":"))
    process = subprocess.Popen([sys.executable, "-c", WORKER, args], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        state = {}; hello = _readline(process.stdout, state, deadline=time.monotonic() + timeout)
        require(hello.get("worker_sha256") == token and type(hello.get("port")) is int, "Worker source pin mismatch")
        return process, hello["port"], state
    except BaseException:
        if process.poll() is None:
            process.kill(); process.wait()
        for stream in (process.stdout, process.stderr):
            try: stream.close()
            except OSError: pass
        raise


def local_controlled_stream(bind_address, expected_peer_address, payload_bytes, *, connect_address=None, timeout=2):
    """Test-only/local primitive: one finite stream and cryptographic receipt.

    The public CLI deliberately does not call this without ``--execute`` and a
    registered owner route.  Tests use loopback only.
    """
    bind, peer = _address(bind_address, "listener bind address"), _address(expected_peer_address, "listener peer address")
    require(type(payload_bytes) is int and 1 <= payload_bytes <= MAX_PAYLOAD, "Link probe payload bound")
    deadline = time.monotonic() + timeout
    process, port, state = _local_listener(bind, peer, payload_bytes, timeout)
    try:
        destination = connect_address or bind
        body, confirmed_elapsed, ack, tcp_info = _send_once(destination, port, peer, payload_bytes, deadline)
        receipt = _readline(process.stdout, state, deadline=deadline)
        _finish(process, deadline=deadline)
        require(receipt.get("bytes") == payload_bytes and receipt.get("sha256") == hashlib.sha256(body).hexdigest() and
                ack == {"bytes": receipt["bytes"], "sha256": receipt["sha256"]},
                "Endpoint byte/hash verification failed")
        receiver_elapsed = receipt.get("receiver_stream_elapsed_ms")
        require(type(receiver_elapsed) in (int, float) and 0 < receiver_elapsed <= MAX_WALL_SECONDS * 1000, "Invalid receiver stream elapsed time")
        return {"bytes": payload_bytes, "sha256": receipt["sha256"], "receiver_stream_elapsed_ms": receiver_elapsed,
                "confirmed_completion_elapsed_ms": confirmed_elapsed,
                "effective_path_throughput_bytes_per_second": payload_bytes / (confirmed_elapsed / 1000),
                "tcp_info": tcp_info,
                "worker_sha256": worker_sha256()}
    finally:
        if process.poll() is None:
            process.kill(); process.wait()
        for stream in (process.stdout, process.stderr):
            try:
                stream.close()
            except OSError:
                pass


def _send_once(destination, port, source, payload, deadline, *, payload_seed=b"omc-controlled-link"):
    require(isinstance(payload_seed, bytes) and payload_seed, "Controlled payload seed")
    body = hashlib.shake_256(payload_seed).digest(payload)
    started = time.monotonic()
    family = socket.AF_INET6 if ":" in destination else socket.AF_INET
    with socket.socket(family, socket.SOCK_STREAM) as client:
        remaining = deadline - time.monotonic(); require(remaining > 0, "Controlled stream deadline expired")
        client.settimeout(remaining)
        client.bind((source, 0))
        client.connect((destination, port))
        remaining = deadline - time.monotonic(); require(remaining > 0, "Controlled stream deadline expired")
        client.settimeout(remaining)
        client.sendall(body); client.shutdown(socket.SHUT_WR)
        reply = bytearray()
        while True:
            remaining = deadline - time.monotonic(); require(remaining > 0, "Controlled stream deadline expired")
            client.settimeout(remaining)
            chunk = client.recv(4096 - len(reply) + 1)
            if not chunk:
                break
            reply.extend(chunk)
            require(len(reply) <= 4096, "Endpoint acknowledgement exceeds bound")
        elapsed = (time.monotonic() - started) * 1000
        require(0 < elapsed <= MAX_WALL_SECONDS * 1000, "Invalid endpoint completion elapsed time")
        try:
            ack = json.loads(bytes(reply))
        except json.JSONDecodeError as error:
            raise Refused("Endpoint acknowledgement invalid") from error
        require(ack == {"bytes": payload, "sha256": hashlib.sha256(body).hexdigest()}, "Endpoint acknowledgement mismatch")
        tcp_info = tcp_info_rtt(client)
    return body, elapsed, ack, tcp_info


def tcp_info_rtt(sock):
    """Read Linux TCP_INFO after endpoint ACK; unsupported remains explicit unknown."""
    if not sys.platform.startswith("linux"):
        return {"status": "UNKNOWN", "reason": "TCP_INFO_UNAVAILABLE", "scope": TCP_INFO_SCOPE}
    try:
        option = socket.TCP_INFO
        raw = sock.getsockopt(socket.IPPROTO_TCP, option, 104)
    except (AttributeError, OSError):
        return {"status": "UNKNOWN", "reason": "TCP_INFO_UNAVAILABLE", "scope": TCP_INFO_SCOPE}
    try:
        require(isinstance(raw, (bytes, bytearray)) and len(raw) >= 76, "TCP_INFO truncated")
        rtt, rttvar = struct.unpack_from("=II", raw, 68)
        require(0 < rtt <= 2**32 - 1 and 0 <= rttvar <= 2**32 - 1, "TCP_INFO RTT invalid")
        retrans = struct.unpack_from("=I", raw, 100)[0] if len(raw) >= 104 else UNKNOWN
        return {"status": "VERIFIED", "scope": TCP_INFO_SCOPE, "smoothed_rtt_us": rtt,
                "rttvar_us": rttvar, "total_retrans": retrans}
    except (Refused, ValueError, TypeError, struct.error):
        return {"status": "UNKNOWN", "reason": "TCP_INFO_INVALID", "scope": TCP_INFO_SCOPE}


def _route_readback(destination, *, runner=subprocess.run):
    result = runner(["ip", "-j", "route", "get", destination], capture_output=True, text=True, timeout=2)
    require(result.returncode == 0 and len(result.stdout) <= 8192 and len(result.stderr) <= 8192, "Route readback failed")
    rows = json.loads(result.stdout)
    require(isinstance(rows, list) and len(rows) == 1 and isinstance(rows[0], dict), "Route readback ambiguous")
    row = rows[0]
    require(isinstance(row.get("dev"), str) and isinstance(row.get("prefsrc"), str), "Route readback incomplete")
    return {"interface": row["dev"], "source_address": _address(row["prefsrc"], "route source address")}


def _require_route(readback, expected_interface, expected_source):
    require(readback["interface"] == expected_interface and readback["source_address"] == expected_source,
            "Registered route/interface changed")


def bounded_live_boots(owner, *, now=None):
    """Read only bounded owner observations; never deserialize job payloads."""
    try:
        from .network_chu_collect import bounded_owner_status
    except ImportError:
        from network_chu_collect import bounded_owner_status
    view = bounded_owner_status(owner)
    ttl = view["policy"].get("observation_ttl_seconds")
    require(type(ttl) is int and 1 <= ttl <= 300, "Owner observation TTL unavailable")
    now = time.time() if now is None else now
    rows = {row.get("host_uid"): row for row in view["resources"] if isinstance(row, dict)}
    result = {}
    for uid in ("host:dev-01", "host:dgx"):
        row, observed = rows.get(uid), rows.get(uid, {}).get("observation", {})
        stamp, boot = observed.get("observed_at"), observed.get("boot_id")
        try:
            epoch = datetime.fromisoformat(stamp).timestamp()
        except (TypeError, ValueError):
            epoch = None
        require(row is not None and row.get("status") == "OK" and isinstance(boot, str) and boot and
                isinstance(epoch, float) and 0 <= now - epoch <= ttl, "Fresh bounded owner boot observation unavailable: " + uid)
        result[uid] = boot
    return result


def _regular_owned(owner, relative):
    path = Path(owner) / relative
    require(not relative.is_absolute() and ".." not in relative.parts, "Unsafe owner relative path")
    current = Path(owner)
    for part in relative.parts:
        current = current / part
        require(not current.is_symlink(), "Owner source contains symlink")
    require(path.is_file() and stat.S_ISREG(path.stat().st_mode), "Owner source is not a regular file")
    return path


def no_active_bounded(owner):
    """Fail-closed reservation projection without loading broker job payloads.

    The caller already owns the shared execution lock.  SQLite is opened in
    read-only/query-only mode and projects only stable job ID/state plus the
    JSON type/value of reservation_active; terminal payload blobs stay in DB.
    """
    owner = Path(owner).resolve()
    broker = _regular_owned(owner, Path("scripts/resource_broker.py"))
    db = _regular_owned(owner, Path(".cache/resource-broker/ledger.sqlite3"))
    broker_before = hashlib.sha256(broker.read_bytes()).hexdigest()
    con = sqlite3.connect(db.absolute().as_uri() + "?mode=ro", uri=True, timeout=1)
    try:
        con.execute("PRAGMA query_only=ON")
        schema = con.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='jobs'").fetchone()
        require(schema is not None and isinstance(schema[0], str) and schema[0], "Broker jobs schema unavailable")
        schema_before = hashlib.sha256(schema[0].encode()).hexdigest()
        rows = list(con.execute("SELECT job_id, json_extract(payload,'$.job_id'), json_extract(payload,'$.state'), "
                                "json_type(payload,'$.reservation_active'), json_extract(payload,'$.reservation_active') "
                                "FROM jobs ORDER BY rowid DESC LIMIT 101"))
        require(len(rows) <= 100, "Broker job projection exceeds registered bound")
        seen = set()
        for job_id, payload_job_id, state, flag_type, active in rows:
            require(isinstance(job_id, str) and job_id and job_id == payload_job_id and job_id not in seen and state in KNOWN_JOB_STATES,
                    "Broker job identity/state unavailable")
            seen.add(job_id)
            require(flag_type in ("true", "false") and type(active) is int and active in (0, 1),
                    "Broker reservation flag unavailable")
            require(not bool(active), "Shared execution has active reservation")
        schema_after = con.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='jobs'").fetchone()
        require(schema_after == schema and hashlib.sha256(broker.read_bytes()).hexdigest() == broker_before,
                "Broker source/schema changed during reservation projection")
    except (sqlite3.Error, OSError, TypeError, ValueError) as error:
        raise Refused("Bounded broker reservation projection failed: " + str(error)) from error
    finally:
        con.close()
    return {"schema": "omc-bounded-broker-reservation-view/1", "status": "NO_ACTIVE_RESERVATION",
            "jobs_checked": len(rows), "broker_sha256": broker_before, "jobs_schema_sha256": schema_before,
            "execution_authority": False}


def active_dev_to_dgx(owner, prepared, *, clock=time.time, already_admitted=False, challenge=None):
    """Execute the one registered dev-01→DGX stream after owner admission.

    This is intentionally narrow: the shared owner's existing fixed DGX route,
    lock and boot checks are reused.  It neither discovers another endpoint nor
    starts a daemon.  The CLI is never invoked by collection/planning code.
    """
    try:
        from . import network_transfer_probe as ssh_probe
    except ImportError:
        import network_transfer_probe as ssh_probe
    registration = prepared["registration"]
    require((registration["source_host_uid"], registration["target_host_uid"], registration["listener"]["host_uid"]) ==
            ("host:dev-01", "host:dgx", "host:dgx"), "Only registered dev-01 to DGX listener route is implemented")
    owner = ssh_probe.verify_shared_owner(owner)
    lock = owner / ".cache/resource-broker/execution.lock"
    require(lock.is_file() and not lock.is_symlink(), "Existing shared execution lock required")
    import fcntl
    with (contextlib.nullcontext() if already_admitted else lock.open("a")) as handle:
        if not already_admitted:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as error:
                raise Refused("Shared execution lock is busy") from error
            no_active_bounded(owner)
        before = bounded_live_boots(owner)
        require(before == prepared["boots"], "Endpoint boot changed since preparation")
        require(Path("/proc/sys/kernel/random/boot_id").read_text().strip() == before["host:dev-01"],
                "Local boot does not match bounded owner observation")
        pins, base = ssh_probe.route(owner)
        require(pins == prepared["owner_pins"], "Owner route source changed since preparation")
        listener = registration["listener"]
        route = registration["route_identity"]
        _require_route(_route_readback(listener["bind_address"]), route["source_interface"], listener["expected_peer_address"])
        remote_route = metahumo_native.call('dgx', 'diagnostic', {'kind': 'route', 'peer_address': listener['expected_peer_address']}, timeout=8)
        _require_route(remote_route, route['target_interface'], listener['bind_address'])
        deadline = time.monotonic() + MAX_WALL_SECONDS
        def send(port):
            return _send_once(listener['bind_address'], port, listener['expected_peer_address'],
                              registration['payload_bytes'], deadline,
                              payload_seed=(challenge.encode() if challenge else b'omc-controlled-link'))
        sent, receipt = metahumo_native.tcp_receive({'kind': 'tcp_receive', 'bind_address': listener['bind_address'],
            'peer_address': listener['expected_peer_address'], 'bytes': registration['payload_bytes'],
            'challenge': challenge or 'omc-controlled-link'}, send)
        body, confirmed_elapsed, ack, tcp_info = sent
        require(receipt.get('bytes') == registration['payload_bytes'] and receipt.get('sha256') == hashlib.sha256(body).hexdigest()
                and ack == {'bytes': receipt['bytes'], 'sha256': receipt['sha256']}
                and receipt.get('boot_id') == before['host:dgx'] and receipt.get('boot_id_after') == before['host:dgx'],
                'Remote endpoint byte/hash/boot verification failed')
        receiver_elapsed = receipt.get('receiver_stream_elapsed_ms')
        require(type(receiver_elapsed) in (int, float) and 0 < receiver_elapsed <= MAX_WALL_SECONDS * 1000,
                'Invalid receiver stream elapsed time')
        after = bounded_live_boots(owner)
        require(after == before and Path('/proc/sys/kernel/random/boot_id').read_text().strip() == before['host:dev-01'],
                'Endpoint boot changed during controlled stream')
        pins_after, _ = ssh_probe.route(owner)
        require(pins_after == prepared['owner_pins'], 'Owner route source changed during controlled stream')
        return {'bytes': registration['payload_bytes'], 'sha256': receipt['sha256'], 'receiver_stream_elapsed_ms': receiver_elapsed,
                'confirmed_completion_elapsed_ms': confirmed_elapsed,
                'effective_path_throughput_bytes_per_second': registration['payload_bytes'] / (confirmed_elapsed / 1000),
                'tcp_info': tcp_info, 'challenge': challenge, 'worker_sha256': worker_sha256(),
                'remote_artifact_sha256': receipt['artifact_sha256']}


# DW-only reference sender for local differential tests. Never sent to MH.
REMOTE_SENDER = r'''import hashlib,json,socket,sys,time
target,source,port,count,challenge=json.loads(sys.argv[1]); deadline=time.monotonic()+10; started=time.monotonic()
s=socket.socket(socket.AF_INET6 if ':' in target else socket.AF_INET,socket.SOCK_STREAM)
s.settimeout(max(.001,deadline-time.monotonic())); s.bind((source,0)); s.connect((target,port))
b=hashlib.shake_256(challenge.encode()).digest(count); s.sendall(b); s.shutdown(socket.SHUT_WR); reply=bytearray()
while True:
 if time.monotonic()>=deadline: raise TimeoutError('sender deadline exceeded')
 s.settimeout(max(.001,deadline-time.monotonic())); x=s.recv(4097-len(reply))
 if not x: break
 reply.extend(x)
 if len(reply)>4096: raise RuntimeError('ack too large')
a=json.loads(bytes(reply)); assert a=={'bytes':count,'sha256':hashlib.sha256(b).hexdigest()}; elapsed=(time.monotonic()-started)*1000; assert 0<elapsed<=10000; a['confirmed_completion_elapsed_ms']=elapsed; a['challenge']=challenge; print(json.dumps(a,separators=(',',':')))
'''


def active_dgx_to_dev(owner, prepared, *, already_admitted=False, challenge=None):
    """Run one registered DGX→dev-01 direct TCP receipt under owner admission."""
    try:
        from . import network_transfer_probe as ssh_probe
    except ImportError:
        import network_transfer_probe as ssh_probe
    registration = prepared["registration"]
    require((registration["source_host_uid"], registration["target_host_uid"], registration["listener"]["host_uid"]) ==
            ("host:dgx", "host:dev-01", "host:dev-01"), "Only registered DGX to dev-01 listener route is implemented")
    owner = ssh_probe.verify_shared_owner(owner)
    lock = owner / ".cache/resource-broker/execution.lock"
    require(lock.is_file() and not lock.is_symlink(), "Existing shared execution lock required")
    import fcntl
    with (contextlib.nullcontext() if already_admitted else lock.open("a")) as handle:
        if not already_admitted:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as error:
                raise Refused("Shared execution lock is busy") from error
            no_active_bounded(owner)
        before = bounded_live_boots(owner)
        require(before == prepared["boots"] and Path("/proc/sys/kernel/random/boot_id").read_text().strip() == before["host:dev-01"],
                "Endpoint boot changed since preparation")
        pins, base = ssh_probe.route(owner)
        require(pins == prepared["owner_pins"], "Owner route source changed since preparation")
        listener, route = registration["listener"], registration["route_identity"]
        _require_route(_route_readback(listener["expected_peer_address"]), route["target_interface"], listener["bind_address"])
        remote_route = metahumo_native.call('dgx', 'diagnostic', {'kind': 'route', 'peer_address': listener['bind_address']}, timeout=8)
        _require_route(remote_route, route['source_interface'], listener['expected_peer_address'])
        deadline = time.monotonic() + MAX_WALL_SECONDS
        process, port, state = _local_listener(listener["bind_address"], listener["expected_peer_address"], registration["payload_bytes"], MAX_WALL_SECONDS)
        try:
            challenge = challenge or "legacy-controlled-link"
            ack = metahumo_native.call('dgx', 'diagnostic', {'kind': 'tcp_send', 'bind_address': listener['expected_peer_address'],
                'peer_address': listener['bind_address'], 'port': port, 'bytes': registration['payload_bytes'],
                'challenge': challenge}, timeout=MAX_WALL_SECONDS)
            require(ack.get('boot_id') == before['host:dgx'] and ack.get('boot_id_after') == before['host:dgx'], 'Remote sender boot changed')
            receipt = _readline(process.stdout, state, deadline=deadline)
            _finish(process, deadline=deadline)
            expected_hash = hashlib.sha256(hashlib.shake_256(challenge.encode()).digest(registration["payload_bytes"])).hexdigest()
            require(ack.get("bytes") == registration["payload_bytes"] and ack.get("sha256") == expected_hash and ack.get("challenge") == challenge and
                    type(ack.get("confirmed_completion_elapsed_ms")) in (int, float) and 0 < ack["confirmed_completion_elapsed_ms"] <= MAX_WALL_SECONDS * 1000 and
                    receipt.get("bytes") == registration["payload_bytes"] and receipt.get("sha256") == expected_hash,
                    "Remote endpoint byte/hash verification failed")
            elapsed = receipt.get("receiver_stream_elapsed_ms")
            require(type(elapsed) in (int, float) and 0 < elapsed <= MAX_WALL_SECONDS * 1000, "Invalid receiver stream elapsed time")
            require(bounded_live_boots(owner) == before and ssh_probe.route(owner)[0] == pins, "Owner boot/route changed during controlled stream")
            return {"bytes": registration["payload_bytes"], "sha256": expected_hash, "receiver_stream_elapsed_ms": elapsed,
                    "confirmed_completion_elapsed_ms": ack["confirmed_completion_elapsed_ms"], "effective_path_throughput_bytes_per_second": registration["payload_bytes"] / (ack["confirmed_completion_elapsed_ms"] / 1000),
                    "tcp_info": {"status": "UNKNOWN", "reason": "TCP_INFO_UNAVAILABLE", "scope": TCP_INFO_SCOPE}, "challenge": challenge, "worker_sha256": worker_sha256(), "remote_artifact_sha256": ack["artifact_sha256"]}
        finally:
            if process.poll() is None:
                process.kill(); process.wait()
            for stream in (process.stdout, process.stderr):
                try: stream.close()
                except OSError: pass

def active_direct_pair(owner, forward_prepared, reverse_prepared):
    """Run the two registered direct TCP directions under one admission lock."""
    try:
        from . import network_transfer_probe as ssh_probe
    except ImportError:
        import network_transfer_probe as ssh_probe
    require(forward_prepared.get("registration", {}).get("source_host_uid") == "host:dev-01" and
            reverse_prepared.get("registration", {}).get("source_host_uid") == "host:dgx", "Direct pair direction")
    total = forward_prepared["registration"]["payload_bytes"] + reverse_prepared["registration"]["payload_bytes"]
    require(total <= MAX_PAYLOAD, "Paired direct payload exceeds aggregate bound")
    owner = ssh_probe.verify_shared_owner(owner)
    lock = owner / ".cache/resource-broker/execution.lock"
    require(lock.is_file() and not lock.is_symlink(), "Existing shared execution lock required")
    import fcntl
    with lock.open("a") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise Refused("Shared execution lock is busy") from error
        no_active_bounded(owner)
        with ThreadPoolExecutor(max_workers=2) as pool:
            challenge = secrets.token_hex(16)
            pending_forward = pool.submit(active_dev_to_dgx, owner, forward_prepared, already_admitted=True, challenge=challenge)
            pending_reverse = pool.submit(active_dgx_to_dev, owner, reverse_prepared, already_admitted=True, challenge=challenge)
            try:
                forward = pending_forward.result(timeout=MAX_WALL_SECONDS)
                reverse = pending_reverse.result(timeout=MAX_WALL_SECONDS)
            except BaseException:
                pending_forward.cancel(); pending_reverse.cancel()
                raise
    require(forward.get("challenge") == challenge and reverse.get("challenge") == challenge, "Direct pair challenge mismatch")
    return {"schema": "omc-direct-tcp-pair-receipt/1", "aggregate_payload_bytes": total,
            "challenge": challenge, "receipts": [forward, reverse], "execution_authority": False}

def icmp_echo_rtt(target_address, *, count=3, timeout_seconds=1, runner=subprocess.run):
    """Finite local ICMP diagnostic, separate from TCP stream/placement latency."""
    target = _address(target_address, "ICMP target address")
    require(type(count) is int and 1 <= count <= 3 and type(timeout_seconds) is int and 1 <= timeout_seconds <= 2,
            "ICMP probe bound")
    result = runner(["ping", "-n", "-c", str(count), "-W", str(timeout_seconds), target], capture_output=True,
                    text=True, timeout=count * timeout_seconds + 2)
    require(result.returncode == 0 and len(result.stdout) <= 8192 and len(result.stderr) <= 8192, "ICMP echo failed")
    values = [float(item) for item in re.findall(r"time=([0-9.]+)\s*ms", result.stdout)]
    require(len(values) == count and all(value >= 0 for value in values), "ICMP echo receipt invalid")
    return {"schema": "omc-icmp-echo-diagnostic/1", "target_address": target, "samples": count,
            "median_rtt_us": sorted(values)[len(values)//2] * 1000, "scope": "ICMP_ECHO_DIAGNOSTIC_NOT_TCP_LATENCY"}


def observation(prepared, stream, *, observed_at_epoch, icmp=None, tcp_info=None):
    """Construct evidence only; it never claims physical capacity or topology."""
    require(prepared.get("schema") == "omc-link-probe-prepared/1" and prepared.get("worker_sha256") == worker_sha256(),
            "Prepared probe changed")
    require(type(observed_at_epoch) in (int, float) and observed_at_epoch > 0, "Observation timestamp")
    rate = stream.get("effective_path_throughput_bytes_per_second")
    receiver_elapsed, confirmed_elapsed = stream.get("receiver_stream_elapsed_ms"), stream.get("confirmed_completion_elapsed_ms")
    require(type(rate) in (int, float) and math.isfinite(rate) and rate > 0 and type(receiver_elapsed) in (int, float) and
            math.isfinite(receiver_elapsed) and 0 < receiver_elapsed <= MAX_WALL_SECONDS * 1000 and type(confirmed_elapsed) in (int, float) and
            math.isfinite(confirmed_elapsed) and 0 < confirmed_elapsed <= MAX_WALL_SECONDS * 1000 and
            stream.get("bytes") == prepared["registration"]["payload_bytes"] and
            math.isclose(rate, stream["bytes"] / (confirmed_elapsed / 1000), rel_tol=1e-12),
            "Invalid controlled stream receipt")
    r = prepared["registration"]
    result = {"schema": OBSERVATION_SCHEMA, "status": "VERIFIED", "link_uid": r["link_uid"],
            "from_host_uid": r["source_host_uid"], "to_host_uid": r["target_host_uid"], "listener_host_uid": r["listener"]["host_uid"],
            "listener": dict(r["listener"]), "route_identity": dict(r["route_identity"]),
            "source_boot_id": prepared["boots"][r["source_host_uid"]], "target_boot_id": prepared["boots"][r["target_host_uid"]],
            "observed_at_epoch": observed_at_epoch, "ttl_seconds": r["ttl_seconds"], "method": "CONTROLLED_TCP_STREAM/1",
            "payload_bytes": stream["bytes"], "payload_sha256": stream["sha256"], "worker_sha256": worker_sha256(),
            "receiver_stream_elapsed_ms": receiver_elapsed,
            "confirmed_completion_elapsed_ms": confirmed_elapsed,
            "effective_path_throughput_bytes_per_second": rate, "throughput_scope": "ENDPOINT_CONFIRMED_TCP_COMPLETION",
            "capacity_semantics": "AVAILABLE_AFTER_BACKGROUND",
            "background_bytes_per_second": "UNKNOWN", "background_counter_deltas": "DIAGNOSTIC_ONLY_UNKNOWN",
            "shared_topology": "UNKNOWN", "physical_link_capacity_bytes_per_second": "UNKNOWN", "latency_us": "UNKNOWN",
            "owner_pins": prepared["owner_pins"], "execution_authority": False}
    if icmp is not None:
        require(isinstance(icmp, dict) and icmp.get("schema") == "omc-icmp-echo-diagnostic/1" and
                icmp.get("scope") == "ICMP_ECHO_DIAGNOSTIC_NOT_TCP_LATENCY" and
                type(icmp.get("median_rtt_us")) in (int, float) and math.isfinite(icmp["median_rtt_us"]) and icmp["median_rtt_us"] >= 0 and
                isinstance(icmp.get("target_address"), str) and _address(icmp["target_address"], "ICMP target address") == icmp["target_address"] and
                type(icmp.get("samples")) is int and 1 <= icmp["samples"] <= 3,
                "Invalid ICMP diagnostic")
        result["icmp_echo"] = dict(icmp)
    tcp_info = stream.get("tcp_info") if tcp_info is None else tcp_info
    if tcp_info is not None:
        require(isinstance(tcp_info, dict) and tcp_info.get("scope") == TCP_INFO_SCOPE and tcp_info.get("status") in {"VERIFIED", "UNKNOWN"},
                "Invalid TCP_INFO diagnostic")
        if tcp_info["status"] == "VERIFIED":
            require(set(tcp_info) == {"status", "scope", "smoothed_rtt_us", "rttvar_us", "total_retrans"} and
                    type(tcp_info["smoothed_rtt_us"]) is int and tcp_info["smoothed_rtt_us"] > 0 and
                    type(tcp_info["rttvar_us"]) is int and tcp_info["rttvar_us"] >= 0 and
                    (type(tcp_info["total_retrans"]) is int or tcp_info["total_retrans"] == UNKNOWN), "Invalid TCP_INFO values")
        else:
            require(set(tcp_info) == {"status", "reason", "scope"} and tcp_info["reason"] in {"TCP_INFO_UNAVAILABLE", "TCP_INFO_INVALID"},
                    "Invalid TCP_INFO unknown")
        result["tcp_info"] = dict(tcp_info)
    return result


def validate_observation(value, *, host_uid=None, now=None):
    """Validate diagnostic evidence without promoting it to topology capacity."""
    required = {"schema", "status", "link_uid", "from_host_uid", "to_host_uid", "listener_host_uid", "listener", "route_identity", "source_boot_id",
                "target_boot_id", "observed_at_epoch", "ttl_seconds", "method", "payload_bytes", "payload_sha256",
                "worker_sha256", "receiver_stream_elapsed_ms", "confirmed_completion_elapsed_ms", "effective_path_throughput_bytes_per_second", "throughput_scope", "capacity_semantics", "background_bytes_per_second",
                "background_counter_deltas", "shared_topology", "physical_link_capacity_bytes_per_second", "latency_us", "owner_pins",
                "execution_authority"}
    optional = {"icmp_echo", "tcp_info"}
    require(isinstance(value, dict) and set(value) - required <= optional and required <= set(value), "Controlled link observation fields")
    require(value.get("schema") == OBSERVATION_SCHEMA and value.get("status") == "VERIFIED" and
            value.get("method") == "CONTROLLED_TCP_STREAM/1", "Controlled link observation schema")
    require(all(isinstance(value.get(key), str) and value[key] for key in ("link_uid", "from_host_uid", "to_host_uid", "source_boot_id", "target_boot_id")),
            "Controlled link observation identities")
    require(value["from_host_uid"] != value["to_host_uid"] and value["listener_host_uid"] in
            (value["from_host_uid"], value["to_host_uid"]), "Controlled link observation endpoints")
    require(isinstance(value["listener"], dict) and isinstance(value["route_identity"], dict), "Controlled link route evidence")
    require(value["listener"] == {"host_uid": value["listener_host_uid"], "bind_address": _address(value["listener"].get("bind_address"), "listener bind address"),
            "expected_peer_address": _address(value["listener"].get("expected_peer_address"), "listener peer address")} and
            validate_registration({"schema": SCHEMA, "link_uid": value["link_uid"], "source_host_uid": value["from_host_uid"],
            "target_host_uid": value["to_host_uid"], "listener": value["listener"], "route_identity": value["route_identity"],
            "payload_bytes": value["payload_bytes"], "ttl_seconds": value["ttl_seconds"]}), "Controlled link route evidence")
    require(host_uid is None or host_uid in (value["from_host_uid"], value["to_host_uid"]), "Controlled link unrelated to host")
    require(type(value["payload_bytes"]) is int and 1 <= value["payload_bytes"] <= MAX_PAYLOAD and
            isinstance(value["payload_sha256"], str) and len(value["payload_sha256"]) == 64 and
            value["worker_sha256"] == worker_sha256(), "Controlled link stream proof")
    require(type(value["effective_path_throughput_bytes_per_second"]) in (int, float) and
            math.isfinite(value["effective_path_throughput_bytes_per_second"]) and value["effective_path_throughput_bytes_per_second"] > 0 and
            type(value["receiver_stream_elapsed_ms"]) in (int, float) and math.isfinite(value["receiver_stream_elapsed_ms"]) and
            0 < value["receiver_stream_elapsed_ms"] <= MAX_WALL_SECONDS * 1000 and
            type(value["confirmed_completion_elapsed_ms"]) in (int, float) and math.isfinite(value["confirmed_completion_elapsed_ms"]) and
            0 < value["confirmed_completion_elapsed_ms"] <= MAX_WALL_SECONDS * 1000 and math.isclose(
            value["effective_path_throughput_bytes_per_second"], value["payload_bytes"] / (value["confirmed_completion_elapsed_ms"] / 1000), rel_tol=1e-12),
            "Controlled link effective path rate")
    require(value["throughput_scope"] == "ENDPOINT_CONFIRMED_TCP_COMPLETION", "Controlled link throughput scope")
    require(value["capacity_semantics"] == "AVAILABLE_AFTER_BACKGROUND" and value["background_bytes_per_second"] == "UNKNOWN" and
            value["background_counter_deltas"] == "DIAGNOSTIC_ONLY_UNKNOWN" and value["shared_topology"] == "UNKNOWN" and
            value["physical_link_capacity_bytes_per_second"] == "UNKNOWN" and value["latency_us"] == "UNKNOWN" and
            value["execution_authority"] is False, "Controlled link scope promotion")
    require(type(value["observed_at_epoch"]) in (int, float) and type(value["ttl_seconds"]) is int and
            1 <= value["ttl_seconds"] <= 300, "Controlled link timing")
    if now is not None:
        require(0 <= now - value["observed_at_epoch"] <= value["ttl_seconds"], "Controlled link observation stale/future")
    require(isinstance(value["owner_pins"], dict) and set(value["owner_pins"]) ==
            {"fleet_sha256", "hosts_sha256", "route_uid", "route_digest", "route"}, "Controlled link owner pins")
    if "tcp_info" in value:
        # Reuse the constructor's strict diagnostic-only checks without
        # changing any throughput/topology field.
        observation({"schema": "omc-link-probe-prepared/1", "worker_sha256": worker_sha256(),
                     "registration": validate_registration({"schema": SCHEMA, "link_uid": value["link_uid"],
                     "source_host_uid": value["from_host_uid"], "target_host_uid": value["to_host_uid"], "listener": value["listener"],
                     "route_identity": value["route_identity"], "payload_bytes": value["payload_bytes"], "ttl_seconds": value["ttl_seconds"]}),
                     "boots": {value["from_host_uid"]: value["source_boot_id"], value["to_host_uid"]: value["target_boot_id"]},
                     "owner_pins": value["owner_pins"]},
                    {"bytes": value["payload_bytes"], "sha256": value["payload_sha256"], "receiver_stream_elapsed_ms": value["receiver_stream_elapsed_ms"],
                     "confirmed_completion_elapsed_ms": value["confirmed_completion_elapsed_ms"], "effective_path_throughput_bytes_per_second": value["effective_path_throughput_bytes_per_second"]},
                    observed_at_epoch=value["observed_at_epoch"], tcp_info=value["tcp_info"])
    return dict(value)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--registration", required=True)
    parser.add_argument("--boots", required=True)
    parser.add_argument("--owner-pins", required=True)
    parser.add_argument("--owner", type=Path)
    parser.add_argument("--out")
    parser.add_argument("--execute", action="store_true", help="reserved for an owner-routed CPU-canary-approved run")
    args = parser.parse_args(argv)
    try:
        prepared = prepare(load(args.registration), load(args.boots), owner_pins=load(args.owner_pins))
        if not args.execute:
            print(json.dumps({"status": "PREPARED", "prepared": prepared}, sort_keys=True)); return 0
        require(args.owner is not None and args.out is not None, "Active run requires owner and output")
        stream = active_dev_to_dgx(args.owner, prepared)
        value = observation(prepared, stream, observed_at_epoch=time.time())
        atomic(Path(args.out), value)
        print(json.dumps({"status": "VERIFIED", "link_uid": value["link_uid"]}, sort_keys=True))
        return 0
    except (Refused, RuntimeError, OSError, ValueError, TypeError, subprocess.TimeoutExpired) as error:
        print(json.dumps({"status": "BLOCKED", "reason": str(error)}, sort_keys=True)); return 2


if __name__ == "__main__":
    raise SystemExit(main())
