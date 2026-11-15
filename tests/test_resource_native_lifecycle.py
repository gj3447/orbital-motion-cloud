"""Opt-in real owner revocation, cancellation and idempotent recovery exercise."""
import fcntl
import hashlib
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]; OWNER = ROOT.parent / 'METAHUMOTONIC_DASHBOARD'
sys.path.insert(0, str(OWNER / 'scripts'))
import resource_native as native
import resource_remote
from deploy.install_resource_native import Admin


@unittest.skipUnless(os.environ.get('OMC_NATIVE_LIFECYCLE') == '1', 'Explicit real native lifecycle verification')
class NativeLifecycleTests(unittest.TestCase):
    def test_cancel_running_model(self):
        with (OWNER / '.cache/resource-broker/execution.lock').open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            jobs = json.loads(subprocess.run([sys.executable, str(OWNER / 'scripts/resource_broker.py'), 'status'],
                check=True, capture_output=True, timeout=15).stdout)['jobs']
            self.assertFalse(any(j.get('reservation_active') for j in jobs))
            policy = json.loads(Admin('dgx').root('/usr/bin/cat', '/etc/omc/resource/policy.json'))
            entry, _ = native.registration(OWNER, 'host:dgx', 'dgx')
            body = {'schema': 'omc-placement-proposal-input/1', 'uuid': policy['gpu_uuid'],
                'service_uid': policy['service']['service_uid'], 'context_digest': 'sha256:' + hashlib.sha256(b'cancel-canary').hexdigest(),
                'hardware_summary': {'purpose': 'bounded active cancellation verification'},
                'candidates': [{'id': 'native:cancel:' + 'a' * 64, 'summary': {'eligible': True}}]}
            raw = native.encoded(body); run_id = 'native-cancel-' + secrets.token_hex(8)
            spec = {'template': resource_remote.PROPOSAL_TEMPLATE, 'code_sha256': entry['binary_sha256'],
                    'limits': resource_remote.LIMITS, 'service': policy['service'],
                    'input': {'path': '/dw/native-cancel.json', 'input_inline': raw.decode(),
                              'sha256': hashlib.sha256(raw).hexdigest(), 'size_bytes': len(raw)}}
            def call(action, payload): return native.call(OWNER, 'host:dgx', 'dgx', action, payload)
            started = call('start', {'run_id': run_id, 'spec': spec})
            cancelled = call('cancel', {'run_id': run_id})
            print(json.dumps({'run_id': run_id, 'cancel_response': cancelled['status']}), flush=True)
            time.sleep(30)
            final = call('status', {'run_id': run_id})
            evidence = {'schema': 'omc-native-active-cancel/1', 'run_id': run_id, 'artifact_sha256': entry['binary_sha256'],
                'invocation_id': started['invocation_id'], 'cancel_response': cancelled['status'],
                'final_status': final['status'], 'termination_confirmed': final['termination_confirmed'], 'readback': final.get('readback')}
            (ROOT / '.cache/native-resource/dgx/active-cancel-verification.json').write_text(json.dumps(evidence, indent=2) + '\n')
            self.assertEqual(cancelled['status'], 'CANCEL_REQUESTED', evidence)
            self.assertEqual(final['status'], 'CANCELLED', evidence)
            self.assertTrue(final['termination_confirmed'])

    def test_cancel_retry_revocation_and_runtime_permissions(self):
        alias, host = 'dgx', 'host:dgx'; admin = Admin(alias)
        with (OWNER / '.cache/resource-broker/execution.lock').open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            jobs = json.loads(subprocess.run([sys.executable, str(OWNER / 'scripts/resource_broker.py'), 'status'],
                check=True, capture_output=True, timeout=15).stdout)['jobs']
            self.assertFalse(any(j.get('reservation_active') for j in jobs))
            entry, _ = native.registration(OWNER, host, alias)
            def call(action, payload): return native.call(OWNER, host, alias, action, payload)
            policy_path = '/etc/omc/resource/policy.json'
            original = admin.root('/usr/bin/cat', policy_path); policy = json.loads(original)
            self.assertTrue(policy['enabled'], 'Owner has already revoked execution')
            inline = native.encoded({'uuid': policy['gpu_uuid'], 'buffer_bytes': 1048576})
            spec = {'template': resource_remote.TEMPLATE, 'code_sha256': entry['binary_sha256'],
                    'limits': resource_remote.LIMITS, 'input': {'path': '/dw/native-lifecycle.json',
                    'input_inline': inline.decode(), 'sha256': hashlib.sha256(inline).hexdigest(), 'size_bytes': len(inline)}}
            run_id = 'native-lifecycle-' + secrets.token_hex(8)
            started = call('start', {'run_id': run_id, 'spec': spec})
            self.assertEqual(started['status'], 'GATED')
            cancelled = call('cancel', {'run_id': run_id})
            print(json.dumps({'run_id': run_id, 'cancel_response': cancelled['status']}), flush=True)
            time.sleep(30)
            final = call('status', {'run_id': run_id})
            self.assertIn(final['status'], {'CANCELLED', 'SUCCEEDED'})
            self.assertTrue(final['termination_confirmed'])
            retry = call('start', {'run_id': run_id, 'spec': spec})
            self.assertEqual(retry['invocation_id'], started['invocation_id'])
            self.assertEqual(retry['status'], final['status'])
            revoked = native.encoded(policy | {'enabled': False, 'revision': policy['revision'] + 1})
            restored = native.encoded(policy | {'revision': policy['revision'] + 2})
            admin.file(policy_path, revoked, expected=original)
            try:
                with self.assertRaisesRegex(ValueError, 'revoked'):
                    call('start', {'run_id': run_id + '-denied', 'spec': spec})
                with self.assertRaisesRegex(ValueError, 'revoked'):
                    call('diagnostic', {'kind': 'counter', 'interface': 'enP7s7'})
                self.assertEqual(call('status', {'run_id': run_id})['status'], final['status'])
                self.assertEqual(call('cancel', {'run_id': run_id})['status'], final['status'])
            finally:
                # CAS refuses to overwrite a concurrent owner change.
                admin.file(policy_path, restored, expected=revoked)
            self.assertTrue(call('capabilities', {})['enforcement_available'])
            for path in (policy_path, '/etc/omc/resource/dw.pub.der', '/var/lib/omc-worker/.ssh/authorized_keys', '/var/run/docker.sock'):
                result = admin.root('/usr/sbin/runuser', '-u', 'omc-worker', '--', '/usr/bin/test', '!', '-w', path)
                self.assertEqual(result, b'')
            self.assertEqual(admin.remote('/usr/bin/id', '-G', 'omc-worker').decode().split(),
                             [admin.remote('/usr/bin/id', '-g', 'omc-worker').decode().strip()])
            evidence = {'schema': 'omc-native-lifecycle-verification/1', 'run_id': run_id,
                'artifact_sha256': entry['binary_sha256'], 'invocation_id': started['invocation_id'],
                'cancel_response': cancelled['status'], 'final_status': final['status'],
                'active_cancel_observed': cancelled['status'] == 'CANCEL_REQUESTED' and final['status'] == 'CANCELLED',
                'termination_confirmed': True, 'retry_invocation_unchanged': True, 'revoked_start_denied': True,
                'revoked_diagnostic_denied': True, 'revoked_status_cancel_available': True,
                'owner_policy_restored_revision': policy['revision'] + 2, 'root_policy_key_and_socket_not_writable': True}
            (ROOT / '.cache/native-resource/dgx/lifecycle-verification.json').write_text(json.dumps(evidence, indent=2) + '\n')
            print(json.dumps(evidence), flush=True)


if __name__ == '__main__': unittest.main()
