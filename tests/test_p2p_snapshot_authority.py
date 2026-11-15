import copy
import json
import os
from pathlib import Path
import shlex
import subprocess
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from scripts import p2p_snapshot_owner as owner, p2p_snapshot_authority as authority, p2p_release as release
from scripts import p2p_hswm_receiver as receiver, p2p_hswm_probe as snapshot
from scripts.placement import Refused


class OwnerPolicyTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.policy = self.root / 'owner'
        self.pins = dict(archive_sha256='a' * 64, model_sha256='b' * 64, size_bytes=4, peer_id='Peer123')
        owner.grant(self.policy, 0, self.pins, ['scope'], os.getuid(), clock=lambda: 100)
        self.request = dict(schema=owner.REQUEST, scope=owner.SCOPE, snapshot=self.pins, question='scope',
                            nonce='c' * 64, phase='BEFORE_READ', issued_at=100, expires_at=130)

    def check(self, request=None, now=101):
        return owner.check(self.policy, os.getuid(), (request or self.request) | {'issued_at': int(now), 'expires_at': int(now) + 30}, clock=lambda: now)

    def test_allow_binds_exact_request_and_os_principal(self):
        value = self.check()
        self.assertEqual(value['status'], 'ALLOW')
        self.assertEqual(value['request_sha256'], owner.sha(owner.encoded(self.request | {'issued_at': 101, 'expires_at': 131})))
        self.assertEqual(value['requester_uid'], os.getuid())
        self.assertEqual(value['execution_authority'], 'NOT_GRANTED')

    def test_roles_and_claimed_principals_do_not_grant_access(self):
        for field, value in [('requester_uid', os.getuid()), ('role', 'DIMENSION_WALKER'), ('execution', True)]:
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, 'schema'):
                self.check(self.request | {field: value})
        request = self.request | {'scope': 'ADMIN'}
        with self.assertRaisesRegex(ValueError, 'schema'):
            self.check(request)

    def test_revoke_regrant_and_stale_writer(self):
        owner.revoke(self.policy, 1)
        self.assertEqual(self.check()['reason'], 'REVOKED')
        with self.assertRaisesRegex(ValueError, 'revision'):
            owner.grant(self.policy, 1, self.pins, ['scope'], os.getuid(), clock=lambda: 100)
        owner.grant(self.policy, 2, self.pins, ['scope'], os.getuid(), clock=lambda: 100)
        self.assertEqual(self.check()['policy_revision'], 3)

    def test_wrong_identity_time_question_or_snapshot_is_denied(self):
        for field in self.pins:
            change = 5 if field == 'size_bytes' else 'OtherPeer' if field == 'peer_id' else 'd' * 64
            self.assertEqual(self.check(self.request | {'snapshot': self.pins | {field: change}})['reason'], 'SNAPSHOT_MISMATCH')
        self.assertEqual(self.check(self.request | {'question': 'admin'})['reason'], 'QUESTION_DENIED')
        for now in (99, 1000):
            self.assertEqual(self.check(now=now)['reason'], 'NOT_CURRENT')
        owner.grant(self.policy, 1, self.pins, ['scope'], os.getuid() + 1, clock=lambda: 100)
        self.assertEqual(self.check()['reason'], 'PRINCIPAL_MISMATCH')

    def test_insecure_symlink_missing_and_busy_policy_refused(self):
        path = self.policy / 'policy.json'
        path.chmod(0o666)
        with self.assertRaisesRegex(ValueError, 'permissions'):
            self.check()
        path.chmod(0o644)
        with owner.locked(self.policy, os.getuid(), write=True):
            with self.assertRaisesRegex(ValueError, 'busy'):
                self.check()
        other = self.root / 'original'
        path.rename(other)
        path.symlink_to(other)
        with self.assertRaisesRegex(ValueError, 'Direct'):
            self.check()
        path.unlink()
        with self.assertRaises(OSError):
            self.check()


class OwnerReceiverTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.policy = self.root / 'owner'
        self.selection = self.root / 'selection'
        self.archive = self.root / 'cache.zip'
        model = {'schema': 'omc-agent-cloud-research/1', 'nodes': [{'type': 'SOURCE', 'path': 'source.txt'}]}
        files = {'bundle/' + p: b'{}' for p in snapshot.BUNDLE}
        files['bundle/content.json'] = snapshot.encoded(model)
        files['sources/source.txt'] = b'source'
        raw = snapshot.pack(files)
        self.archive.write_bytes(raw)
        self.pins = dict(archive_sha256=snapshot.sha(raw), model_sha256=snapshot.sha(files['bundle/content.json']),
                         size_bytes=len(raw), peer_id='Peer123')
        owner.grant(self.policy, 0, self.pins, ['scope'], os.getuid())
        self.keys = release.keygen(self.root / 'keys')
        (self.policy / 'dw.pub.der').write_bytes(Path(self.keys['public_key']).read_bytes())
        self.binary = Path(__file__).resolve().parents[1] / '.local/bin/omc-snapshot-owner'
        self.registration = self.root / 'registration.json'
        self.registration.write_bytes(owner.encoded({'schema': authority.SCHEMA, 'ssh_alias': 'dgx',
            'binary_path': str(self.binary), 'binary_sha256': snapshot.sha(self.binary.read_bytes()),
            'dw_public_key': str(self.policy / 'dw.pub.der'), 'signing_key': self.keys['private_key'],
            'policy_directory': str(self.policy), 'owner_uid': os.getuid(), 'requester_uid': os.getuid(), 'timeout_seconds': 10}))
        self.registration.chmod(0o600)
        receiver.select(self.selection, expected_revision=0, owner_registration=self.registration, **self.pins)
        self.calls = []
        self.change_response = lambda value: value
        self.failure = None
        self.addCleanup(patch.stopall)
        cls = authority.Authority
        patch.object(authority, 'Authority', side_effect=lambda binding: cls(binding, runner=self.runner)).start()
        patch.object(receiver, '_runtime_pins', return_value={'test': 'fixed'}).start()
        self.native = patch.object(receiver, 'native_read', return_value={'rows': [{'result': 'ok'}]}).start()

    def runner(self, argv, **kwargs):
        self.calls.append(argv)
        if self.failure:
            raise self.failure
        parts = shlex.split(argv[-1])
        request = json.loads(bytes.fromhex(parts[-1]))
        result = owner.check(self.policy, os.getuid(), request)
        return SimpleNamespace(returncode=0, stdout=owner.encoded(self.change_response(result)), stderr=b'')

    def read(self):
        return receiver.read(self.selection, expected_revision=1, archive=self.archive, question='scope')

    def test_cached_read_requires_two_fresh_owner_checks(self):
        value = self.read()
        self.assertEqual(value['remote_use_authority'], 'CHECKED_OWNER_QUERY_ONLY')
        self.assertEqual(value['transfer']['status'], 'CACHE_VERIFIED')
        self.assertEqual(len(self.calls), 2)
        self.assertNotEqual(self.calls[0][-1], self.calls[1][-1])
        self.assertIn('StrictHostKeyChecking=yes', self.calls[0])

    def test_owner_revoke_blocks_cache_before_native_read(self):
        owner.revoke(self.policy, 1)
        with self.assertRaisesRegex(Refused, 'REVOKED'):
            self.read()
        self.native.assert_not_called()

    def test_revoke_during_read_blocks_release(self):
        self.native.side_effect = lambda *args: owner.revoke(self.policy, 1)
        with self.assertRaisesRegex(Refused, 'REVOKED'):
            self.read()
        self.assertEqual(len(self.calls), 2)

    def test_regrant_same_resource_during_read_is_a_new_policy(self):
        self.native.side_effect = lambda *args: owner.grant(self.policy, 1, self.pins, ['scope'], os.getuid())
        with self.assertRaisesRegex(Refused, 'policy changed'):
            self.read()

    def test_timeout_or_unavailable_owner_never_uses_cache(self):
        for error in (subprocess.TimeoutExpired('ssh', 10), OSError('unreachable')):
            self.failure = error
            with self.assertRaises(type(error)):
                self.read()
        self.native.assert_not_called()

    def test_owner_unavailable_at_release_discards_native_rows(self):
        def unavailable_after_read(*args):
            self.failure = OSError('owner went offline')
            return {'rows': [{'result': 'must not escape'}]}
        self.native.side_effect = unavailable_after_read
        with self.assertRaisesRegex(OSError, 'offline'):
            self.read()
        self.assertEqual(len(self.calls), 2)

    def test_registration_change_during_native_read_prevents_release(self):
        def alter(*args):
            self.registration.write_bytes(self.registration.read_bytes() + b' ')
            return {'rows': []}
        self.native.side_effect = alter
        with self.assertRaisesRegex(Refused, 'registration changed'):
            self.read()
        self.assertEqual(len(self.calls), 1)

    def test_wrong_nonce_request_identity_scope_time_and_expiry_rejected(self):
        for key, value in [('nonce', '0' * 64), ('request_sha256', '0' * 64), ('requester_uid', 99999),
                           ('owner_uid', 99999), ('scope', 'ADMIN'), ('checked_at', time.time() - 60),
                           ('expires_at', time.time() + 1), ('checked_at', float('inf'))]:
            self.change_response = lambda response, k=key, v=value: response | {k: v}
            with self.subTest(key=key), self.assertRaises((Refused, ValueError)):
                self.read()
        self.native.assert_not_called()

    def test_registration_drift_and_downgrade_are_refused(self):
        with self.assertRaisesRegex(Refused, 'downgrade'):
            receiver.select(self.selection, expected_revision=1, **self.pins)
        self.registration.write_bytes(self.registration.read_bytes() + b' ')
        with self.assertRaisesRegex(Refused, 'registration changed'):
            self.read()
        self.native.assert_not_called()

    def test_real_native_process_owner_and_binary_pin(self):
        # Run the exact remote native command locally, with a real Ed25519 signature.
        def local(argv, **kwargs):
            return subprocess.run(shlex.split(argv[-1]), capture_output=True, timeout=10)
        binding = authority.registration(self.registration)[0]
        a = authority.Authority.side_effect(binding)
        a.runner = local
        selected = receiver._load(self.selection / 'selection.json')
        self.assertEqual(a.check(selected, 'scope', 'BEFORE_READ')['status'], 'ALLOW')
        a.config['binary_sha256'] = '0' * 64
        # Change the pinned registration deliberately for this independent test.
        self.registration.write_bytes(owner.encoded(a.config))
        a.binding = authority.registration(self.registration)[0]
        with self.assertRaisesRegex(Refused, 'unavailable or refused'):
            a.check(selected, 'scope', 'BEFORE_READ')


if __name__ == '__main__':
    unittest.main()
