#!/usr/bin/env python3
"""Deploy an already signed native query gate; source/key/build trees never transfer.

The METAHUMO owner must provision the DW public key separately. Installation
creates one isolated version directory; it grants no query or machine authority.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts import p2p_release as release


def remote_path(value):
    release.require(isinstance(value, str) and value.startswith('/') and str(Path(value)) == value
                    and '..' not in Path(value).parts and not any(ord(c) < 32 for c in value), 'Direct remote path required')
    return value


def route(owner, alias, host_uid):
    release.require(re.fullmatch('[A-Za-z0-9][A-Za-z0-9._-]{0,127}', alias), 'Explicit fleet alias required')
    result = subprocess.run([sys.executable, str(Path(owner) / 'scripts/fleet.py'), 'command', alias, '--', 'uname', '-m'],
                            check=True, capture_output=True, timeout=10)
    value = json.loads(result.stdout)
    expected = ['ssh', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=6', '-o', 'ConnectionAttempts=1',
                '-o', 'StrictHostKeyChecking=yes', alias, 'uname -m']
    release.require(value['host_uid'] == host_uid and value['argv'] == expected, 'Registered fleet route changed')
    return expected[:-1]


def remote(ssh, *args, data=None):
    result = subprocess.run([*ssh, shlex.join(map(str, args))], input=data, capture_output=True, timeout=20)
    reason = result.stderr[-500:].decode(errors='replace')
    if result.returncode and not reason and len(result.stdout) <= 16384:
        try:
            value = json.loads(result.stdout)
            reason = str(value.get('reason', 'remote refusal'))[:500]
        except (ValueError, AttributeError):
            reason = 'remote refusal'
    release.require(result.returncode == 0 and len(result.stdout) <= 16384, 'Native deployment remote operation failed: ' + reason)
    return result.stdout


def remove(ssh, directory, artifact='omc-snapshot-owner'):
    remote_path(directory)
    release.require(Path(directory).name.startswith('omc-native-'), 'Only own staging directory may be removed')
    for name in sorted(release.artifact_files(artifact)):
        remote(ssh, 'rm', '-f', '--', directory + '/' + name)
    remote(ssh, 'rmdir', '--', directory)


def install(owner, alias, host_uid, bundle, public_key, remote_key, remote_parent):
    value, files = release.verified_release(bundle, public_key)
    artifact = value['artifact']
    ssh = route(owner, alias, host_uid)
    remote_path(remote_key); remote_path(remote_parent)
    expected_key = hashlib.sha256(release.read(public_key, 44)).hexdigest()
    actual_key = remote(ssh, 'sha256sum', '--', remote_key).decode().split()[0]
    release.require(actual_key == expected_key, 'Owner-selected remote DW public key mismatch')
    release.require(remote(ssh, 'uname', '-m').decode().strip() == value['platform'], 'Native target architecture mismatch')
    directory = remote(ssh, 'mktemp', '-d', remote_parent.rstrip('/') + '/omc-native-XXXXXXXXXX').decode().strip()
    remote_path(directory)
    release.require(str(Path(directory).parent) == remote_parent.rstrip('/') and Path(directory).name.startswith('omc-native-'), 'Unexpected staging directory')
    try:
        for name, data in files.items():
            remote(ssh, 'dd', 'of=' + directory + '/' + name, 'conv=excl', 'status=none', data=data)
            remote(ssh, 'chmod', '644', directory + '/' + name)
        remote(ssh, 'openssl', 'pkeyutl', '-verify', '-rawin', '-pubin', '-keyform', 'DER', '-inkey', remote_key,
               '-in', directory + '/release.json', '-sigfile', directory + '/release.sig')
        # Verify every transferred byte, including the manifest already verified locally.
        checks = ''.join(hashlib.sha256(data).hexdigest() + '  ' + directory + '/' + name + '\n' for name, data in files.items())
        remote(ssh, 'sha256sum', '--check', '--status', data=checks.encode())
        remote(ssh, 'chmod', '755', directory + '/' + artifact)
        version = remote(ssh, directory + '/' + artifact, '--version').decode().strip()
        release.require(version.startswith(artifact + ' '), 'Wrong native endpoint')
    except Exception:
        remove(ssh, directory, artifact)
        raise
    return {'schema': 'omc-native-install/1', 'status': 'INSTALLED_QUERY_GATE_ONLY' if artifact == 'omc-snapshot-owner' else 'INSTALLED_RESOURCE_ENDPOINT', 'host_uid': host_uid,
            'artifact': artifact, 'scope': value['scope'],
            'directory': directory, 'binary_sha256': value['sha256'], 'source_transferred': False,
            'execution_authority': 'NOT_GRANTED', 'public_key_sha256': expected_key}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='command', required=True)
    p = sub.add_parser('keygen'); p.add_argument('--directory', required=True)
    p = sub.add_parser('release')
    for name in ('binary', 'key', 'output'): p.add_argument('--' + name, required=True)
    p.add_argument('--artifact', choices=sorted(release.ARTIFACT_SCOPES), default='omc-snapshot-owner')
    p = sub.add_parser('install')
    for name in ('owner', 'alias', 'host-uid', 'bundle', 'public-key', 'remote-key', 'remote-parent'):
        p.add_argument('--' + name, required=True)
    a = vars(parser.parse_args()); command = a.pop('command')
    try:
        value = release.keygen(**a) if command == 'keygen' else release.release(**a) if command == 'release' else install(**a)
        print(json.dumps(value))
    except (ValueError, OSError, subprocess.SubprocessError) as error:
        parser.exit(2, str(error) + '\n')


if __name__ == '__main__':
    main()
