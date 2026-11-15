#!/usr/bin/env python3
"""Provision a dedicated MH account with a signed ELF and fixed SSH command.

All Python, signing keys and build context stay on DW. Remote administration
uses native utilities with exact argument lists; only public keys, signed ELF
release files and declarative configuration cross the boundary.
"""
import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from deploy import install_snapshot_binary as transport
from scripts import p2p_release as release

ROOT = Path(__file__).resolve().parents[1]
OWNER = ROOT.parent / 'METAHUMOTONIC_DASHBOARD'
IMAGE = 'sha256:8feb4d8ca5354def3d8fce243717141ce31e2c428701f6682bd2fafe15388214'
HOSTS = {'delltower': ('host:delltower-precision-7960', 'x86_64', ['dell-gpu-buffer-audit/v1'],
                     'GPU-e54c7484-3b1a-371e-e788-58d818401825'),
         'dgx': ('host:dgx', 'aarch64', ['gpu-buffer-audit/v1', 'dgx-research-corpus-audit/v1', 'omc-placement-proposal/v1'],
                 'GPU-ffed5bca-3452-8e9e-03fb-b2a4d8f40bc5')}


class Admin:
    def __init__(self, alias):
        self.alias = alias
        self.ssh = transport.route(OWNER, alias, HOSTS[alias][0])
        if alias == 'delltower':
            release.require(self.remote('docker', 'image', 'inspect', '--format', '{{.Id}}', IMAGE).strip().decode() == IMAGE,
                            'Pinned admin utility image unavailable')

    def remote(self, *args, data=None, allowed=(0,), root=False):
        args = list(map(str, args))
        if root and self.alias == 'delltower':
            # Host PID identity is required for the host systemd/D-Bus peer
            # credential checks. No SYS_ADMIN capability or network is granted.
            args = ['docker', 'run', '--rm', '-i', '--pull=never', '--network=none', '--pid=host', '--read-only', '--cap-drop=ALL',
                    '--cap-add=SYS_CHROOT', '--cap-add=CHOWN', '--cap-add=DAC_OVERRIDE', '--cap-add=FOWNER',
                    '--security-opt=no-new-privileges', '--user=0:0', '--memory=64m', '--memory-swap=64m',
                    '--cpus=0.25', '--pids-limit=32', '--no-healthcheck', '--mount', 'type=bind,src=/,dst=/host',
                    '--entrypoint', '/usr/sbin/chroot', IMAGE, '/host', '/usr/bin/timeout', '--kill-after=1', '15', *args]
        elif root:
            args = ['/usr/bin/sudo', '-n', '/usr/bin/timeout', '--kill-after=1', '15', *args]
        result = subprocess.run([*self.ssh, shlex.join(args)], input=data, capture_output=True, timeout=25)
        release.require(result.returncode in allowed and len(result.stdout) <= 65536,
                        'Native administration failed: ' + result.stderr.decode(errors='replace')[-1000:])
        return result.stdout

    def root(self, *args, **kwargs):
        return self.remote(*args, root=True, **kwargs)

    def file(self, path, data, mode='644', *, expected=None):
        # A unique staging filename plus root-only directory prevents partial
        # configuration and never overwrites a trust key on a resumed install.
        new_hash = hashlib.sha256(data).hexdigest()
        existing = self.root('/usr/bin/sha256sum', '--', path, allowed=(0, 1))
        if existing:
            actual = existing.decode().split()[0]
            if actual == new_hash: return
            release.require(expected is not None and hashlib.sha256(expected).hexdigest() == actual,
                            'Existing owner file differs: ' + path)
        stage = path + '.omc-stage-' + os.urandom(8).hex()
        self.root('/usr/bin/dd', 'of=' + stage, 'conv=excl', 'status=none', data=data)
        self.root('/usr/bin/chmod', mode, stage)
        observed = self.root('/usr/bin/sha256sum', '--', stage).decode().split()[0]
        release.require(observed == new_hash, 'Staged owner bytes differ')
        self.root('/usr/bin/mv', '-T', '--', stage, path)


def install(alias, *, upgrade=False, service_refresh=False, kv_registry=False):
    host, arch, templates, gpu = HOSTS[alias]
    binary = ROOT / '.local/bin' / ('aarch64/omc-resource-endpoint' if arch == 'aarch64' else 'omc-resource-endpoint')
    code = release.read(binary, release.MAX_BINARY)
    release.require(release.platform(code) == arch, 'Target binary architecture')
    sha = hashlib.sha256(code).hexdigest()
    local = ROOT / '.cache/native-resource' / alias
    local.mkdir(parents=True, mode=0o700, exist_ok=True); local.chmod(0o700)
    keys = local / 'keys'
    if not keys.exists(): release.keygen(keys)
    private, public = keys / 'signing.pem', keys / 'signing.pub.der'
    identity = keys / 'ssh.key'
    if not identity.exists():
        subprocess.run(['ssh-keygen', '-q', '-t', 'ed25519', '-N', '', '-C', 'omc-dw-' + alias, '-f', str(identity)], check=True, timeout=10)
    release.read(identity, 16384, private=True)
    artifact = local / sha
    if not artifact.exists(): release.release(binary, private, artifact, artifact='omc-resource-endpoint')
    manifest, files = release.verified_release(artifact, public)
    stable = artifact / 'omc-resource-endpoint'
    admin = Admin(alias)
    release.require(admin.remote('/usr/bin/uname', '-m').strip().decode() == arch, 'Host architecture changed')
    account = admin.remote('/usr/bin/getent', 'passwd', 'omc-worker', allowed=(0, 2)).decode().strip()
    if not account:
        admin.root('/usr/sbin/useradd', '--system', '--user-group', '--no-create-home', '--home-dir', '/var/lib/omc-worker',
                   '--shell', '/bin/sh', '--comment', 'OMC native resource runtime', 'omc-worker')
        account = admin.remote('/usr/bin/getent', 'passwd', 'omc-worker').decode().strip()
    fields = account.split(':'); uid = int(fields[2]); gid = int(fields[3])
    release.require(len(fields) == 7 and uid > 0 and fields[5:] == ['/var/lib/omc-worker', '/bin/sh'], 'Dedicated runtime account changed')
    release.require(admin.remote('/usr/bin/id', '-G', 'omc-worker').decode().split() == [str(gid)], 'Runtime account must have no privileged supplementary groups')
    target = '/usr/local/lib/omc/resource/' + sha
    config = '/etc/omc/resource'
    for directory in (target, config, '/var/lib/omc-worker', '/var/lib/omc-worker/.ssh'):
        admin.root('/usr/bin/install', '-d', '-o', 'root', '-g', 'root', '-m', '755', directory)
    admin.root('/usr/bin/install', '-d', '-o', str(uid), '-g', str(gid), '-m', '700', '/var/lib/omc-worker/state')
    prior_raw = admin.root('/usr/bin/cat', config + '/policy.json', allowed=(0, 1))
    prior = json.loads(prior_raw) if prior_raw else None
    kv_registry = kv_registry or bool(prior and prior.get('schema')=='omc-resource-owner-policy/3')
    release.require(not kv_registry or alias=='dgx' and upgrade,'KV registry requires an explicit DGX upgrade')
    release.require(not service_refresh or alias == 'dgx' and upgrade, 'Service refresh is an explicit DGX upgrade')
    if prior and (prior['artifact_sha256'] != sha or service_refresh or kv_registry):
        release.require(upgrade, 'Explicit native upgrade required')
        paths = admin.root('/usr/bin/find', '/var/lib/omc-worker/state', '-maxdepth', '1', '-type', 'f', '-name', '*.json').decode().splitlines()
        for path in paths:
            release.require(str(Path(path).parent) == '/var/lib/omc-worker/state', 'Unexpected state path')
            row = json.loads(admin.root('/usr/bin/jq', '-c', '[.schema,.status,.termination_confirmed]', path))
            release.require(row[0] != 'metahumotonic-resource-run/2' or row[1] in {'SUCCEEDED', 'FAILED', 'CANCELLED'} and row[2] is True,
                            'Unreconciled native run blocks artifact upgrade')
            release.require(row[0] != 'omc-kv-lease/1' or row[1] in {'SUCCEEDED', 'FAILED', 'CANCELLED'} and row[2] is True,
                            'Unreconciled model service blocks artifact upgrade')
    admin.file(config + '/dw.pub.der', release.read(public, 44))
    for name, raw in files.items(): admin.file(target + '/' + name, raw, '755' if name == 'omc-resource-endpoint' else '644')
    admin.root('/usr/bin/openssl', 'pkeyutl', '-verify', '-rawin', '-pubin', '-keyform', 'DER', '-inkey', config + '/dw.pub.der',
               '-in', target + '/release.json', '-sigfile', target + '/release.sig')
    service = None
    if alias == 'dgx':
        policy = json.loads((OWNER / 'graph/resource-policy.json').read_text())
        service = policy['remote_omc_proposal']['service']
    policy = dict(schema='omc-resource-owner-policy/1', revision=1, enabled=True, host_uid=host, runtime_uid=uid,
                  state_directory='/var/lib/omc-worker/state', artifact_sha256=sha, templates=templates, gpu_uuid=gpu, service=service)
    if kv_registry:
        admin.root('/usr/bin/install','-d','-o','root','-g','root','-m','755',config+'/kv-services')
        policy.update(schema='omc-resource-owner-policy/3',kv_registry='kv-services',
                      templates=list(templates)+['omc-kv-cache-audit/v1','omc-kv-document-review/v1'])
    if prior:
        mutable = {'revision', 'enabled', 'artifact_sha256'} | ({'service'} if service_refresh else set())
        if kv_registry:mutable |= {'schema','templates','kv_services','kv_registry'}
        release.require({k:v for k,v in prior.items() if k not in mutable} == {k:v for k,v in policy.items() if k not in mutable}, 'Owner policy changed outside artifact upgrade')
        policy['revision'] = prior['revision'] + ({k:v for k,v in prior.items() if k not in {'revision','enabled'}} !=
                                                {k:v for k,v in policy.items() if k not in {'revision','enabled'}})
        policy['enabled'] = prior['enabled']
    admin.file(config + '/policy.json', json.dumps(policy, sort_keys=True, separators=(',', ':')).encode(), expected=prior_raw if upgrade else None)
    forced = target + '/omc-resource-endpoint rpc --directory ' + config
    key = identity.with_suffix('.key.pub').read_text().strip()
    previous_key = None
    if upgrade and prior:
        previous_forced = '/usr/local/lib/omc/resource/' + prior['artifact_sha256'] + '/omc-resource-endpoint rpc --directory ' + config
        previous_key = ('restrict,command="' + previous_forced + '" ' + key + '\n').encode()
    admin.file('/var/lib/omc-worker/.ssh/authorized_keys', ('restrict,command="' + forced + '" ' + key + '\n').encode(), expected=previous_key)
    sudoers = 'omc-worker ALL=(root) NOPASSWD: /usr/bin/readlink /proc/1/ns/cgroup\n'
    if service:
        release.require(len(service['container_id']) == 64 and all(c in '0123456789abcdef' for c in service['container_id']), 'Fixed service identity required')
        sudoers += 'omc-worker ALL=(root) NOPASSWD: /usr/bin/docker inspect ' + service['container_id'] + '\n'
    admin.root('/usr/sbin/visudo', '-c', '-f', '-', data=sudoers.encode())
    old_sudoers = None
    if service_refresh and prior:
        old_sudoers = ('omc-worker ALL=(root) NOPASSWD: /usr/bin/readlink /proc/1/ns/cgroup\n'
            + 'omc-worker ALL=(root) NOPASSWD: /usr/bin/docker inspect ' + prior['service']['container_id'] + '\n').encode()
    admin.file('/etc/sudoers.d/omc-worker-resource', sudoers.encode(), '440', expected=old_sudoers)
    actions = [('/usr/bin/loginctl', 'enable-linger', 'omc-worker'),
               ('/usr/bin/systemctl', 'start', f'user@{uid}.service'),
               ('/usr/bin/systemctl', 'set-property', f'user-{uid}.slice', 'MemoryMax=1610612736',
                'MemoryHigh=1342177280', 'MemorySwapMax=0', 'CPUQuota=100%', 'TasksMax=64')]
    if alias == 'delltower':
        # The confined admin container cannot authenticate to the host bus.
        # Admit only these exact bootstrap commands in the host login context;
        # remove the temporary rule even if one command fails.
        release.require(admin.remote('/usr/bin/id', '-un').strip() == b'kjra', 'Owner administration identity changed')
        bootstrap = '/etc/sudoers.d/omc-native-bootstrap'
        rules = ''.join('kjra ALL=(root) NOPASSWD: ' + ' '.join(action) + '\n' for action in actions).encode()
        admin.root('/usr/sbin/visudo', '-c', '-f', '-', data=rules)
        admin.file(bootstrap, rules, '440')
        try:
            for action in actions: admin.remote('/usr/bin/sudo', '-n', *action)
        finally:
            admin.root('/usr/bin/rm', '-f', '--', bootstrap)
    else:
        for action in actions: admin.root(*action)
    entry = dict(ssh_alias=alias, ssh_user='omc-worker', ssh_identity=str(identity), signing_key=str(private),
                 binary_path=str(stable), binary_sha256=sha)
    # Stage registration for verification. The live broker registration is a
    # separate cutover step after native capability/observation and job tests.
    candidate = local / 'candidate.json'
    fd = os.open(candidate, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, 'w') as stream: json.dump({'schema': 'omc-native-endpoints/1', 'endpoints': {host: entry}}, stream)
    return {'schema': 'omc-native-resource-install/1', 'host_uid': host, 'runtime_uid': uid, 'artifact_sha256': sha,
            'directory': target, 'candidate_registration': str(candidate), 'status': 'INSTALLED_AWAITING_CUTOVER', 'source_transferred': False}


def diagnostics(alias, registration):
    from scripts.rebalance_link_probe import validate_registration
    row = validate_registration(json.loads(release.read(registration, 16384)))
    release.require(alias == 'dgx' and row['source_host_uid'] == 'host:dev-01' and row['target_host_uid'] == 'host:dgx'
                    and row['listener']['host_uid'] == 'host:dgx', 'Existing DW to DGX diagnostic registration required')
    listener = row['listener']; admin = Admin(alias)
    actual = json.loads(admin.remote('/usr/sbin/ip', '-j', 'route', 'get', listener['expected_peer_address']))
    release.require(len(actual) == 1 and actual[0].get('dev') == row['route_identity']['target_interface']
                    and actual[0].get('prefsrc') == listener['bind_address'], 'Registered diagnostic route drift')
    value = dict(schema='omc-native-diagnostics-grant/1', enabled=True, host_uid='host:dgx',
                 interface=row['route_identity']['target_interface'], local_address=listener['bind_address'],
                 peer_address=listener['expected_peer_address'])
    path = '/etc/omc/resource/diagnostics.json'; prior = admin.root('/usr/bin/cat', path, allowed=(0, 1))
    if prior:
        old = json.loads(prior); value['enabled'] = old.get('enabled')
        release.require(value == old and type(value['enabled']) is bool, 'Owner diagnostic grant changed')
    admin.file(path, json.dumps(value, sort_keys=True, separators=(',', ':')).encode())
    return value


def main():
    parser = argparse.ArgumentParser(description=__doc__); parser.add_argument('alias', choices=sorted(HOSTS))
    parser.add_argument('--upgrade', action='store_true')
    parser.add_argument('--service-refresh', action='store_true')
    parser.add_argument('--diagnostics-registration', type=Path, help='Existing exact DW/DGX LAN probe registration; installs separate native grant')
    args = parser.parse_args()
    with (OWNER / '.cache/resource-broker/execution.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        status = subprocess.run([sys.executable, str(OWNER / 'scripts/resource_broker.py'), 'status'], check=True, capture_output=True, timeout=15)
        release.require(not any(j.get('reservation_active') for j in json.loads(status.stdout).get('jobs', [])), 'Active broker reservation; defer account provisioning')
        result = install(args.alias, upgrade=args.upgrade, service_refresh=args.service_refresh)
        if args.diagnostics_registration: result['diagnostics'] = diagnostics(args.alias, args.diagnostics_registration)
        print(json.dumps(result), flush=True)


if __name__ == '__main__': main()
