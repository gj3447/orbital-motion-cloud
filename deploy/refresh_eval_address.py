"""Check or repair dev-01's SSH locator for the enrolled Proxmox evaluation VM."""
import argparse
import ipaddress
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from deploy import guest_backup
from scripts import cluster_owner, program_launch as launch
from scripts.memory_tier import atomic, read_regular

ALIAS = 'inspect-eval-01'
CONFIG = Path.home() / '.ssh/config'
LIMIT = 1024 * 1024


def guest_address(config, interfaces):
    name = re.findall(r'^name: (.+)$', config, re.M)
    mac = re.findall(r'^net0: (?:virtio|e1000)=((?:[\da-fA-F]{2}:){5}[\da-fA-F]{2})(?:,|$)', config, re.M)
    launch.require(name == [ALIAS] and len(mac) == 1, 'VM309 identity or primary NIC changed')
    launch.require(isinstance(interfaces, list) and all(isinstance(n, dict) for n in interfaces),
                   'Guest agent interface response is incomplete')
    nics = [n for n in interfaces if str(n.get('hardware-address', '')).lower() == mac[0].lower()]
    launch.require(len(nics) == 1, 'Guest agent did not identify one primary NIC')
    addresses = [ipaddress.IPv4Address(entry['ip-address']) for entry in nics[0].get('ip-addresses', [])
                 if entry['ip-address-type'] == 'ipv4']
    launch.require(len(addresses) == 1, 'Primary NIC needs one IPv4 address')
    address = addresses[0]
    launch.require(address.is_private and not (address.is_loopback or address.is_link_local
                   or address.is_unspecified or address.is_reserved), 'Unexpected evaluation VM address')
    return str(address)


def configured_address():
    effective = subprocess.check_output(['ssh', '-G', ALIAS], stderr=subprocess.DEVNULL, text=True, timeout=5)
    addresses = re.findall(r'^hostname (\S+)$', effective, re.M)
    launch.require(len(addresses) == 1, 'SSH evaluation alias has no unique destination')
    return str(ipaddress.IPv4Address(addresses[0]))


def replace_address(raw, current, candidate):
    # Only edit the literal HostName directly beneath this standalone host declaration.
    header = rb'^[ \t]*Host[ \t]+inspect-eval-01[ \t]*(?:#[^\r\n]*)?\r?\n'
    launch.require(len(re.findall(header, raw, re.I | re.M)) == 1, 'Expected one dedicated SSH host block')
    pattern = rb'(' + header + rb'[ \t]+HostName[ \t]+)' + re.escape(current.encode()) + rb'(?=[ \t]*(?:#[^\r\n]*)?\r?$)'
    updated, count = re.subn(pattern, lambda m: m[1] + candidate.encode(), raw, flags=re.I | re.M)
    launch.require(count == 1, 'Effective address differs from the dedicated HostName')
    return updated


def verify_endpoint(node, address=None):
    options = ['-o', 'StrictHostKeyChecking=yes', '-o', 'UpdateHostKeys=no',
               '-o', 'ControlMaster=no', '-o', 'ControlPath=none']
    if address:
        options += ['-o', 'HostName=' + address]
    check = shlex.join(['/usr/bin/sha256sum', '--', node['python'], node['runner']])
    sums = subprocess.check_output([*launch.SSH, *options, ALIAS, check], text=True, timeout=15,
                                   stderr=subprocess.PIPE, env={**os.environ, 'LC_ALL': 'C'})
    expected = [node[k + '_sha256'] + '  ' + node[k] for k in ('python', 'runner')]
    launch.require(sums.splitlines() == expected, 'Evaluation interpreter or runner differs from enrollment')
    native = cluster_owner.command(node, 'status')
    launch.require(native[:len(launch.SSH)+1] == [*launch.SSH, ALIAS], 'Unexpected owner transport')
    raw = subprocess.check_output([*launch.SSH, *options, *native[len(launch.SSH):]], timeout=25)
    status = json.loads(raw)
    launch.require(status.get('schema') == 'omc-cluster-status/1', 'Evaluation owner returned no status')
    cluster_owner.verify(node, status)
    cluster_owner.require_fresh_observation(status)
    return status


def refresh(apply):
    node = launch.validate(launch.load(launch.DEFAULT))['nodes'][ALIAS]
    launch.require(node['uid'] == 'host:' + ALIAS and node['physical_host_uid'] == 'host:proxmox'
                   and node['ssh'] == [ALIAS] and node['adapter'] == 'cluster-job' and node.get('sudo') is True,
                   'Expected the enrolled VM309 evaluation owner')
    cluster_owner.require_eval_owner(node)
    pve = [*guest_backup.SSH, 'proxmox']
    config = subprocess.check_output([*pve, 'qm config 309 --current 1'], text=True, timeout=15)
    interfaces = subprocess.check_output([*pve, 'qm guest cmd 309 network-get-interfaces'], timeout=20)
    address = guest_address(config, json.loads(interfaces))
    current = configured_address()
    try:
        status = verify_endpoint(node)
    except subprocess.CalledProcessError as error:
        # A working NAT address can legitimately differ from the guest NIC. Only
        # a TCP connection failure to this literal address permits a replacement.
        failures = {f'ssh: connect to host {current} port 22: {reason}' for reason in
                    ('Connection timed out', 'No route to host', 'Network is unreachable', 'Connection refused')}
        if address == current or error.returncode != 255 or (error.stderr or '').strip() not in failures:
            raise
    else:
        return {'node': ALIAS, 'configured': current, 'observed': address,
                'ownerObservedAt': status['observed_at_epoch'], 'status': 'CURRENT'}
    status = verify_endpoint(node, address)
    report = {'node': ALIAS, 'configured': current, 'observed': address,
              'ownerObservedAt': status['observed_at_epoch']}
    launch.require(CONFIG.resolve() == CONFIG and CONFIG.stat().st_uid == os.getuid()
                   and not CONFIG.stat().st_mode & 0o077, 'Expected private owner SSH config')
    before = read_regular(CONFIG, LIMIT)
    after = replace_address(before, current, address)
    if not apply:
        return {**report, 'status': 'VERIFIED_ADDRESS_CHANGE'}
    with launch.run_lock(CONFIG.with_name('.omc-eval-address.lock')):
        launch.require(read_regular(CONFIG, LIMIT) == before and configured_address() == current
                       and launch.validate(launch.load(launch.DEFAULT))['nodes'][ALIAS] == node,
                       'Configuration changed before publication')
        backup = CONFIG.with_name('config.before-omc-eval-route-' + launch.sha(before)[:12])
        launch.preserve_snapshot_bytes(backup, before, 'SSH config backup')
        atomic(CONFIG, after)
        try:
            launch.require(configured_address() == address, 'SSH alias did not select the verified address')
            status = verify_endpoint(node)
            launch.require(configured_address() == address and
                           launch.validate(launch.load(launch.DEFAULT))['nodes'][ALIAS] == node,
                           'Evaluation registration changed during readback')
        except (OSError, ValueError, KeyError, subprocess.SubprocessError):
            if read_regular(CONFIG, LIMIT) == after:
                atomic(CONFIG, before)
            raise
    return {**report, 'status': 'RESTORED', 'ownerObservedAt': status['observed_at_epoch']}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--apply', action='store_true', help='Update only the verified evaluation host address')
    try:
        print(json.dumps(refresh(parser.parse_args().apply)))
    except (OSError, KeyError, ValueError, subprocess.SubprocessError) as error:
        sys.exit(str(error))
