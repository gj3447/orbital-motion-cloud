"""Opt-in pre-cutover GPU compatibility test, under the common broker lock.

Only a signed ELF, public key and exact policy/job data cross SSH. This test does
not switch the live broker or claim dedicated-account isolation is deployed.
"""
import fcntl
import hashlib
import json
import os
from pathlib import Path
import secrets
import shlex
import subprocess
import sys
import tempfile
import time
import unittest

from deploy import install_snapshot_binary as installer
from scripts import p2p_release as release

ROOT = Path(__file__).resolve().parents[1]
OWNER = Path('/home/lagyeongjun/CD/METAHUMOTONIC_DASHBOARD')
sys.path.insert(0, str(OWNER / 'scripts'))
import resource_remote


@unittest.skipUnless(os.environ.get('OMC_RESOURCE_REMOTE') == '1', 'Explicit Dell native GPU pre-cutover test')
class NativeRemoteTests(unittest.TestCase):
    def test_signed_native_gpu_contract_without_source_delivery(self):
        lock_path = OWNER / '.cache/resource-broker/execution.lock'
        self.assertEqual(lock_path.parent.resolve(), lock_path.parent)
        self.assertFalse(lock_path.is_symlink())
        with lock_path.open('a') as lock, tempfile.TemporaryDirectory() as temporary:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            status = subprocess.run([sys.executable, str(OWNER / 'scripts/resource_broker.py'), 'status'],
                                    capture_output=True, timeout=15, check=True)
            self.assertFalse(any(j.get('reservation_active') for j in json.loads(status.stdout).get('jobs', [])))
            root = Path(temporary)
            keys = release.keygen(root / 'keys')
            binary = ROOT / '.local/bin/omc-resource-endpoint'
            manifest = release.release(binary, keys['private_key'], root / 'release', artifact='omc-resource-endpoint')
            ssh = installer.route(OWNER, 'delltower', 'host:delltower-precision-7960')
            uid = int(installer.remote(ssh, 'id', '-u'))
            # Runtime state must remain visible inside PrivateTmp/ProtectHome.
            runtime = '/run/user/' + str(uid)
            remote_root = installer.remote(ssh, 'mktemp', '-d', runtime + '/omc-native-test-XXXXXXXXXX').decode().strip()
            installer.remote_path(remote_root)
            self.assertEqual(str(Path(remote_root).parent), runtime)
            installed = None
            run_id = 'native-migration-' + secrets.token_hex(8)
            unit = 'resource-runner-' + hashlib.sha256(run_id.encode()).hexdigest()[:24] + '.service'
            try:
                for name in ('policy', 'state'):
                    installer.remote(ssh, 'mkdir', '-m', '700', '--', remote_root + '/' + name)
                public = remote_root + '/policy/dw.pub.der'
                installer.remote(ssh, 'dd', 'of=' + public, 'conv=excl', 'status=none', data=Path(keys['public_key']).read_bytes())
                installer.remote(ssh, 'chmod', '644', public)
                installed = installer.install(OWNER, 'delltower', 'host:delltower-precision-7960',
                    root / 'release', keys['public_key'], public, remote_root)
                policy = dict(schema='omc-resource-owner-policy/1', revision=1, enabled=True,
                    host_uid='host:delltower-precision-7960', runtime_uid=uid, state_directory=remote_root + '/state',
                    artifact_sha256=manifest['sha256'], templates=[resource_remote.DELL_TEMPLATE],
                    gpu_uuid='GPU-e54c7484-3b1a-371e-e788-58d818401825', service=None)
                installer.remote(ssh, 'dd', 'of=' + remote_root + '/policy/policy.json', 'conv=excl', 'status=none', data=json.dumps(policy).encode())
                installer.remote(ssh, 'chmod', '644', remote_root + '/policy/policy.json')

                def rpc(action, payload):
                    now = int(time.time())
                    request = dict(schema='omc-resource-request/1', host_uid=policy['host_uid'], artifact_sha256=manifest['sha256'],
                        action=action, payload=payload, nonce=secrets.token_hex(32), issued_at=now, expires_at=now + 30)
                    raw = json.dumps(request, sort_keys=True, separators=(',', ':'), ensure_ascii=False).encode()
                    envelope = dict(schema='omc-resource-signed-request/1', request_hex=raw.hex(),
                                    signature_hex=release.sign(raw, keys['private_key']).hex())
                    response = json.loads(installer.remote(ssh, installed['directory'] + '/omc-resource-endpoint',
                        'rpc', '--directory', remote_root + '/policy', '--owner-uid', str(uid), data=json.dumps(envelope).encode()))
                    self.assertEqual(response['request_sha256'], hashlib.sha256(raw).hexdigest())
                    self.assertEqual(response['nonce'], request['nonce'])
                    return response['result']

                caps = rpc('capabilities', {})
                self.assertTrue(caps['enforcement_available'], caps)
                self.assertTrue(caps['admission']['eligible'], caps['admission'])
                inline = json.dumps({'uuid': policy['gpu_uuid'], 'buffer_bytes': 1048576}, separators=(',', ':'))
                spec = dict(template=resource_remote.DELL_TEMPLATE, code_sha256=manifest['sha256'], limits=resource_remote.LIMITS,
                    input=dict(path='/dw/test/canary.json', sha256=hashlib.sha256(inline.encode()).hexdigest(), size_bytes=len(inline.encode()), input_inline=inline))
                started = rpc('start', {'run_id': run_id, 'spec': spec})
                self.assertEqual(started['status'], 'GATED', started)
                # One bounded native wait before polling; no fast agent/host loop.
                installer.remote(ssh, '/usr/bin/timeout', '35', '/usr/bin/systemctl', '--user', 'show', '--property=InvocationID', unit)
                time.sleep(30)
                finished = rpc('status', {'run_id': run_id})
                self.assertEqual(finished['status'], 'SUCCEEDED', finished)
                self.assertTrue(finished['termination_confirmed'])
                self.assertTrue(resource_remote.validate_result(spec, finished))
                self.assertEqual(finished['receipt']['allocation_bytes'], 1048576)
                self.assertEqual(finished['receipt']['measurement_scope'], 'CUDA_INIT_ALLOC_COPY_VERIFY_RELEASE')
                print(json.dumps({'native_gpu_result': 'SUCCEEDED', 'host_uid': policy['host_uid'], 'binary_sha256': manifest['sha256'],
                    'canary_elapsed_seconds': finished['receipt']['canary_elapsed_seconds'], 'limit_readback': started['limit_readback'],
                    'invocation_id': finished['invocation_id'], 'source_transferred': False}), flush=True)
            finally:
                # Stop only our digest-derived test unit; never touch an existing job.
                if installed:
                    stop = subprocess.run([*ssh, shlex.join(['/usr/bin/systemctl', '--user', 'stop', unit])],
                                          capture_output=True, timeout=20)
                    # A rejected start has no unit. Any other stop failure must
                    # retain its state for investigation rather than erase it.
                    self.assertTrue(stop.returncode == 0 or b'not loaded' in stop.stderr, stop.stderr.decode(errors='replace'))
                if installed:
                    installer.remove(ssh, installed['directory'], artifact='omc-resource-endpoint')
                # All paths are beneath the exact mktemp directory we created.
                installer.remote(ssh, 'rm', '-f', '--', remote_root + '/policy/dw.pub.der', remote_root + '/policy/policy.json')
                installer.remote(ssh, 'find', remote_root + '/state', '-maxdepth', '2', '-type', 'f', '-delete')
                installer.remote(ssh, 'find', remote_root + '/state', '-depth', '-type', 'd', '-empty', '-delete')
                installer.remote(ssh, 'rmdir', '--', remote_root + '/policy', remote_root)


if __name__ == '__main__':
    unittest.main()
