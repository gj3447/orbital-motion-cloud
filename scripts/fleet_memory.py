#!/usr/bin/env python3
"""Read-only disk, RAM and thin-pool observation across registered OMC hosts. Python stdlib only."""
import argparse
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import time

GIB = 1024 ** 3
MIN_FS_BYTES = GIB
WARN_PCT = 85.0
CRIT_PCT = 95.0
MEM_WARN_PCT = 10.0

try:
    from . import metahumo_native
except ImportError:
    import metahumo_native

# POSIX sh probe sent over stdin; prints one tagged record per line and changes nothing.
PROBE = r"""
df -P -B1 -l -x tmpfs -x devtmpfs -x squashfs -x overlay -x efivarfs 2>/dev/null | awk 'NR > 1 { print "fs", $6, $2, $3, $4 }'
free -b 2>/dev/null | awk '/^Mem:/ { print "mem", $2, $7 } /^Swap:/ { print "swap", $2, $3 }'
if command -v lvs >/dev/null 2>&1; then
  lvs --noheadings --separator ' ' -o vg_name,lv_name,data_percent,metadata_percent -S 'lv_attr=~^t' 2>/dev/null | awk '{ print "thin", $1 "/" $2, $3, $4 }'
fi
printf 'guard %s\n' "$(systemctl --user is-active omc-scratch-guard.timer 2>/dev/null || true)"
"""


def parse(text):
    out = {"filesystems": [], "memory": None, "swap": None, "thin_pools": [], "scratch_guard": None}
    for line in text.splitlines():
        parts = line.split()
        if not parts:
            continue
        tag, rest = parts[0], parts[1:]
        try:
            if tag == "fs" and len(rest) == 4:
                size, used, avail = (int(x) for x in rest[1:])
                if size >= MIN_FS_BYTES:
                    pct = 100.0 * used / (used + avail) if used + avail else 0.0
                    out["filesystems"].append({"mount": rest[0], "size": size, "avail": avail, "used_pct": round(pct, 1)})
            elif tag == "mem" and len(rest) == 2:
                total, avail = int(rest[0]), int(rest[1])
                out["memory"] = {"total": total, "avail": avail, "avail_pct": round(100.0 * avail / total, 1) if total else 0.0}
            elif tag == "swap" and len(rest) == 2:
                out["swap"] = {"total": int(rest[0]), "used": int(rest[1])}
            elif tag == "thin" and len(rest) == 3:
                out["thin_pools"].append({"pool": rest[0], "data_pct": float(rest[1]), "meta_pct": float(rest[2])})
            elif tag == "guard":
                out["scratch_guard"] = rest[0] if rest else "inactive"
        except ValueError:
            continue
    return out


def assess(obs):
    alerts = []

    def level(pct):
        return "critical" if pct >= CRIT_PCT else "warning" if pct >= WARN_PCT else None

    for fs in obs["filesystems"]:
        if lv := level(fs["used_pct"]):
            alerts.append({"level": lv, "kind": "filesystem", "target": fs["mount"], "used_pct": fs["used_pct"], "avail_gib": round(fs["avail"] / GIB, 1)})
    for pool in obs["thin_pools"]:
        pct = max(pool["data_pct"], pool["meta_pct"])
        if lv := level(pct):
            alerts.append({"level": lv, "kind": "thin_pool", "target": pool["pool"], "used_pct": pct})
    mem = obs["memory"]
    if mem and mem["avail_pct"] < MEM_WARN_PCT:
        alerts.append({"level": "warning", "kind": "memory", "target": "ram", "avail_pct": mem["avail_pct"]})
    return alerts


def observe(host, timeout):
    if host.get('platform') == 'windows':
        started = time.monotonic()
        try:
            from scripts import program_launch, windows_owner
            catalog = program_launch.validate(program_launch.load(program_launch.DEFAULT))
            value = windows_owner.query(catalog['nodes'][host['name']])
            memory = value['resources']; total = memory['total_bytes']; avail = memory['available_bytes']
            return {'host': host['name'], 'reachable': True, 'transport': 'PERSONAL_WINDOWS_OWNER',
                    'observed_at_epoch': value['observed_at_epoch'], 'elapsed_s': round(time.monotonic()-started, 2),
                    'memory': {'total': total, 'avail': avail, 'avail_pct': round(100*avail/total, 1)},
                    'cpu': {'utilization_percent': memory['cpu_percent'], 'logical_count': memory['cpu_count']},
                    'gpu': value['gpu'], 'filesystems': [], 'swap': None, 'thin_pools': [],
                    'scratch_guard': 'WINDOWS_JOB_OBJECT', 'alerts': []}
        except (OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
            return {'host': host['name'], 'reachable': False, 'error': str(error)[:200], 'alerts': []}
    if host.get('ssh') in metahumo_native.HOSTS:
        started = time.monotonic()
        try:
            value = metahumo_native.call(host['ssh'], 'observe', {}, timeout=timeout)
            if value.get('schema') != 'fleet-probe-unix/2':
                raise ValueError('Native observation schema')
            machine = value['machine']; memory = machine['memory']; swap = machine['swap']
            total, avail = memory['total_bytes'], memory['available_bytes']
            obs = {'filesystems': [], 'memory': None, 'swap': None, 'thin_pools': [],
                   'thin_pools_status': 'UNOBSERVED', 'scratch_guard': 'UNOBSERVED',
                   'memory_scope': machine['scope'], 'transport': 'SIGNED_NATIVE_RPC',
                   'boot_id': value['boot_id']}
            if type(total) is int and total > 0 and type(avail) is int and 0 <= avail <= total:
                obs['memory'] = {'total': total, 'avail': avail, 'avail_pct': round(100.0 * avail / total, 1)}
            if type(swap['total_bytes']) is int and type(swap['available_bytes']) is int:
                obs['swap'] = {'total': swap['total_bytes'], 'used': swap['total_bytes'] - swap['available_bytes']}
            for fs in value['filesystems']:
                size, used, free = fs['total_bytes'], fs['used_bytes'], fs['available_bytes']
                if size >= MIN_FS_BYTES:
                    obs['filesystems'].append({'mount': fs['mount_path'], 'size': size, 'avail': free,
                                              'used_pct': round(100.0 * used / (used + free), 1) if used + free else 0.0})
            obs.update(host=host['name'], reachable=True, elapsed_s=round(time.monotonic() - started, 2))
            obs['alerts'] = assess(obs)
            if obs['memory'] is None:
                obs['alerts'].append({'level': 'warning', 'kind': 'unobserved', 'target': 'ram'})
            return obs
        except (ValueError, KeyError, TypeError, OSError, subprocess.SubprocessError) as error:
            return {'host': host['name'], 'reachable': False, 'error': str(error)[-200:], 'alerts': []}
    if host.get('ssh') is not None:
        return observe_utilities(host, timeout)
    command = ["sh", "-s"]
    started = time.monotonic()
    try:
        result = subprocess.run(command, input=PROBE, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return {"host": host["name"], "reachable": False, "error": "timeout", "alerts": []}
    if result.returncode != 0 and not result.stdout:
        return {"host": host["name"], "reachable": False, "error": result.stderr.strip()[-200:], "alerts": []}
    obs = parse(result.stdout)
    obs.update(host=host["name"], reachable=True, elapsed_s=round(time.monotonic() - started, 2))
    obs["alerts"] = assess(obs)
    return obs


def observe_utilities(host, timeout):
    """Other registered hosts use installed utilities; parsing stays on DW."""
    started = time.monotonic(); lines = []; reachable = False; errors = []
    commands = [
        ('fs', ['df', '-P', '-B1', '-l', '-x', 'tmpfs', '-x', 'devtmpfs', '-x', 'squashfs', '-x', 'overlay', '-x', 'efivarfs']),
        ('mem', ['free', '-b']),
        ('thin', ['lvs', '--noheadings', '--separator', ' ', '-o', 'vg_name,lv_name,data_percent,metadata_percent', '-S', 'lv_attr=~^t']),
        ('guard', ['systemctl', '--user', 'is-active', 'omc-scratch-guard.timer'])]
    for kind, argv in commands:
        remaining = timeout - (time.monotonic() - started)
        if remaining <= 0: errors.append('observation deadline'); break
        try:
            ssh = ['ssh', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=8', '-o', 'StrictHostKeyChecking=yes']
            command = [*ssh, host['ssh'], shlex.join(argv)]
            if host.get('ssh_via'):
                # Resolve the target alias on its registered gateway, including
                # any further hops configured there. No program is sent on stdin.
                command = [*ssh, host['ssh_via'], shlex.join(command)]
            result = subprocess.run(command,
                                    input='', capture_output=True, text=True, timeout=remaining)
        except (OSError, subprocess.SubprocessError) as error:
            errors.append(str(error)[-100:]); continue
        if len(result.stdout.encode()) > 65536: errors.append(kind + ' output exceeds bound'); continue
        if result.returncode == 255: errors.append('SSH unavailable'); break
        reachable = True
        for row in result.stdout.splitlines():
            fields = row.split()
            if kind == 'fs' and len(fields) == 6 and fields[1].isdigit(): lines.append('fs ' + ' '.join([fields[5], *fields[1:4]]))
            if kind == 'mem' and len(fields) == 7 and fields[0] == 'Mem:': lines.append('mem ' + fields[1] + ' ' + fields[6])
            if kind == 'mem' and len(fields) == 4 and fields[0] == 'Swap:': lines.append('swap ' + fields[1] + ' ' + fields[2])
            if kind == 'thin' and len(fields) == 4: lines.append('thin ' + fields[0] + '/' + ' '.join(fields[1:]))
            if kind == 'guard' and row in {'active', 'inactive', 'failed', 'unknown'}: lines.append('guard ' + row)
    if not reachable:
        return {'host': host['name'], 'reachable': False, 'error': '; '.join(errors)[-200:] or 'unavailable', 'alerts': []}
    obs = parse('\n'.join(lines)); obs['scratch_guard'] = obs['scratch_guard'] or 'UNOBSERVED'
    obs.update(host=host['name'], reachable=True, elapsed_s=round(time.monotonic() - started, 2), transport='INSTALLED_NATIVE_UTILITIES')
    obs['alerts'] = assess(obs)
    if obs['memory'] is None: obs['alerts'].append({'level': 'warning', 'kind': 'unobserved', 'target': 'ram'})
    return obs


def collect(args):
    hosts = json.loads(Path(args.hosts).read_text())["hosts"]
    report = {"schema": "omc-fleet-memory/1", "observed_at_epoch": int(time.time()),
              "hosts": [observe(h, args.timeout) for h in hosts]}
    for h in report["hosts"]:
        if not h["reachable"]:
            print(json.dumps({"level": "warning", "kind": "unreachable", "host": h["host"], "error": h["error"]}))
        for alert in h["alerts"]:
            print(json.dumps({"host": h["host"], **alert}))
    if args.state:
        state = Path(args.state)
        state.parent.mkdir(parents=True, exist_ok=True)
        tmp = state.with_suffix(".tmp")
        tmp.write_text(json.dumps(report, indent=1) + "\n")
        os.replace(tmp, state)
    critical = any(a["level"] == "critical" for h in report["hosts"] for a in h["alerts"])
    print(json.dumps({"summary": {h["host"]: len(h["alerts"]) if h["reachable"] else "unreachable" for h in report["hosts"]},
                      "critical": critical}))
    return 3 if critical else 0


def show(args):
    report = json.loads(Path(args.state).read_text())
    age = int(time.time()) - report["observed_at_epoch"]
    print(f"observed {age}s ago")
    for h in report["hosts"]:
        if not h["reachable"]:
            print(f"{h['host']:<14} UNREACHABLE {' '.join(h['error'].split())[:70]}")
            continue
        fs = ", ".join(f"{f['mount']} {f['used_pct']:.0f}%" for f in h["filesystems"])
        thin = ", ".join(f"{p['pool']} {p['data_pct']:.0f}%" for p in h["thin_pools"])
        mem = h["memory"]
        ram = f"RAM {mem['avail'] / GIB:.0f}/{mem['total'] / GIB:.0f}G free" if mem else "RAM ?"
        print(f"{h['host']:<14} {ram}; {fs}" + (f"; thin {thin}" if thin else "") + f"; guard {h['scratch_guard']}")
        for a in h["alerts"]:
            print(f"{'':<14} ! {a['level']} {a['kind']} {a['target']}")
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    c = sub.add_parser("collect", help="observe every registered host once")
    c.add_argument("--hosts", required=True, help="private omc-fleet-hosts/1 JSON: hosts with name, ssh and optional ssh_via gateway; ssh null = local")
    c.add_argument("--state", help="write the latest report atomically to this file")
    c.add_argument("--timeout", type=int, default=30)
    s = sub.add_parser("show", help="print the latest stored report")
    s.add_argument("--state", required=True)
    args = parser.parse_args(argv)
    return collect(args) if args.command == "collect" else show(args)


if __name__ == "__main__":
    sys.exit(main())
