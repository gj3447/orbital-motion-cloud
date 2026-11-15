"""Explicit real-host verification of the staged dedicated native account."""
import fcntl
import hashlib
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
OWNER = ROOT.parent / 'METAHUMOTONIC_DASHBOARD'
sys.path.insert(0, str(OWNER / 'scripts'))
import fleet
import resource_native
import resource_remote


@unittest.skipUnless(os.environ.get('OMC_RESOURCE_ACCOUNT') in {'delltower', 'dgx'}, 'Explicit staged native account test')
class DedicatedNativeTests(unittest.TestCase):
    def test_native_observe_gpu_and_forced_command(self):
        alias = os.environ['OMC_RESOURCE_ACCOUNT']
        candidate = json.loads((ROOT / '.cache/native-resource' / alias / 'candidate.json').read_text())
        host, entry = next(iter(candidate['endpoints'].items()))
        with (OWNER / '.cache/resource-broker/execution.lock').open('a') as lock, tempfile.TemporaryDirectory() as tmp:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            result = subprocess.run([sys.executable, str(OWNER / 'scripts/resource_broker.py'), 'status'], check=True, capture_output=True, timeout=15)
            self.assertFalse(any(j.get('reservation_active') for j in json.loads(result.stdout)['jobs']))
            root = Path(tmp); config = resource_native.registration_path(root); config.parent.mkdir(parents=True)
            config.write_bytes(resource_native.encoded(candidate)); config.chmod(0o600)
            def call(action, payload=None): return resource_native.call(root, host, alias, action, payload or {})
            observation = fleet.validate_probe(call('observe'))
            cap = call('capabilities')
            self.assertTrue(cap['enforcement_available'], cap.get('details'))
            self.assertTrue(cap['admission']['eligible'], cap['admission'])
            self.assertTrue(cap['native_boundary']['dw_signature_required'])
            uid = cap['native_boundary']['runtime_uid']
            self.assertNotIn(uid, (0, 1000, 1001))
            self.assertEqual(cap['cgroup_context']['self_cgroup_namespace'], cap['cgroup_context']['pid1_cgroup_namespace'])
            rejected = subprocess.run(['ssh', '-o', 'BatchMode=yes', '-o', 'IdentitiesOnly=yes', '-o', 'StrictHostKeyChecking=yes',
                '-o', 'ControlPath=none', '-i', entry['ssh_identity'], '-l', 'omc-worker', alias, 'id'], input='{}', text=True, capture_output=True, timeout=15)
            self.assertNotEqual(rejected.returncode, 0)
            self.assertIn('error', json.loads(rejected.stdout))
            uuid = 'GPU-e54c7484-3b1a-371e-e788-58d818401825' if alias == 'delltower' else 'GPU-ffed5bca-3452-8e9e-03fb-b2a4d8f40bc5'
            inline = json.dumps({'uuid': uuid, 'buffer_bytes': 1048576}, separators=(',', ':'))
            template = resource_remote.DELL_TEMPLATE if alias == 'delltower' else resource_remote.TEMPLATE
            spec = dict(template=template, code_sha256=entry['binary_sha256'], limits=resource_remote.LIMITS,
                input=dict(path='/dw/native-account-canary.json', input_inline=inline, size_bytes=len(inline.encode()), sha256=hashlib.sha256(inline.encode()).hexdigest()))
            run_id = 'native-account-' + secrets.token_hex(8)
            started = call('start', dict(run_id=run_id, spec=spec))
            self.assertEqual(started['status'], 'GATED', started)
            time.sleep(30)
            final = call('status', dict(run_id=run_id))
            evidence = dict(schema='omc-native-account-verification/1', host_uid=host, runtime_uid=uid,
                binary_sha256=entry['binary_sha256'], run_id=run_id, invocation_id=final['invocation_id'],
                status=final['status'], termination_confirmed=final['termination_confirmed'],
                observation_schema=observation['schema'], arbitrary_ssh_command_rejected=True,
                limit_readback=started['limit_readback'], receipt=final['receipt'], source_transferred=False)
            path = ROOT / '.cache/native-resource' / alias / 'verification.json'
            path.write_text(json.dumps(evidence, indent=2) + '\n')
            print(json.dumps({k: evidence[k] for k in ('host_uid', 'runtime_uid', 'run_id', 'status', 'termination_confirmed', 'arbitrary_ssh_command_rejected')}), flush=True)
            self.assertEqual(final['status'], 'SUCCEEDED', final)
            self.assertTrue(final['termination_confirmed'])
            self.assertTrue(resource_remote.validate_result(spec, final))


if __name__ == '__main__': unittest.main()
