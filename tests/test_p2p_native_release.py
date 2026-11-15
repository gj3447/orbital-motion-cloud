"""Real native/crypto checks: source-free transport and both independent grants."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch

from scripts import p2p_release as release, p2p_snapshot_owner as owner
from scripts import p2p_snapshot_authority as authority
from deploy import install_snapshot_binary as installer

BINARY = Path(__file__).resolve().parents[1] / '.local/bin/omc-snapshot-owner'


class NativeBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.keys = release.keygen(self.root / 'keys')
        self.policy = self.root / 'policy'
        self.pins = dict(archive_sha256='a' * 64, model_sha256='b' * 64, size_bytes=4, peer_id='Peer123')
        owner.grant(self.policy, 0, self.pins, ['질의'], os.getuid())
        (self.policy / 'dw.pub.der').write_bytes(Path(self.keys['public_key']).read_bytes())
        now = int(time.time())
        self.request = dict(schema=owner.REQUEST, scope=owner.SCOPE, snapshot=self.pins, question='질의',
                            nonce='c' * 64, phase='BEFORE_READ', issued_at=now, expires_at=now + 30)
        self.sha = owner.sha(BINARY.read_bytes())

    def invoke(self, request=None, *, signature=None, key=None, public_key=None):
        raw = owner.encoded(self.request if request is None else request)
        sig = release.sign(raw, key or self.keys['private_key']) if signature is None else signature
        args = [str(BINARY), 'check', '--directory', str(self.policy), '--owner-uid', str(os.getuid()),
                '--expected-sha256', self.sha, '--dw-public-key', public_key or str(self.policy / 'dw.pub.der'),
                '--request-hex', raw.hex(), '--signature-hex', sig.hex()]
        result = subprocess.run(args, capture_output=True, timeout=5)
        return result.returncode, json.loads(result.stdout)

    def test_signed_exact_unicode_query_and_local_admission_allow(self):
        code, value = self.invoke()
        self.assertEqual(code, 0)
        self.assertEqual(value['status'], 'ALLOW')
        self.assertEqual(value['request_sha256'], owner.sha(owner.encoded(self.request)))
        self.assertEqual(value['execution_authority'], 'NOT_GRANTED')

    def test_unsigned_wrong_signer_and_altered_request_fail(self):
        other = release.keygen(self.root / 'other')
        for sig, key in [(b'', None), (b'0' * 64, None), (None, other['private_key'])]:
            code, value = self.invoke(signature=sig, key=key)
            self.assertNotEqual(code, 0)
            self.assertIn('signature', value['reason'])
        sig = release.sign(owner.encoded(self.request), self.keys['private_key'])
        self.assertNotEqual(self.invoke(self.request | {'question': 'other'}, signature=sig)[0], 0)

    def test_caller_cannot_choose_a_different_trust_key_path(self):
        code, value = self.invoke(public_key=self.keys['public_key'])
        self.assertNotEqual(code, 0)
        self.assertIn('selected by local policy owner', value['reason'])

    def test_dw_signature_cannot_override_local_denials(self):
        for request, reason in [(self.request | {'question': 'admin'}, 'QUESTION_DENIED'),
                                (self.request | {'snapshot': self.pins | {'size_bytes': 3}}, 'SNAPSHOT_MISMATCH')]:
            self.assertEqual(self.invoke(request)[1]['reason'], reason)
        owner.grant(self.policy, 1, self.pins, ['질의'], os.getuid() + 1)
        self.assertEqual(self.invoke()[1]['reason'], 'PRINCIPAL_MISMATCH')
        owner.revoke(self.policy, 2)
        self.assertEqual(self.invoke()[1]['reason'], 'REVOKED')

    def test_signed_expired_admin_scope_or_code_is_refused(self):
        now = int(time.time())
        for delta in ({'issued_at': now - 40, 'expires_at': now - 10}, {'expires_at': now + 100},
                      {'scope': 'ADMIN'}, {'command': 'sh'}, {'source': 'print(1)'},
                      {'requester_uid': os.getuid()}, {'role': 'DIMENSION_WALKER'}):
            self.assertNotEqual(self.invoke(self.request | delta)[0], 0)

    def test_owner_file_permissions_links_lock_and_binary_pin_fail_closed(self):
        path = self.policy / 'policy.json'
        path.chmod(0o666)
        self.assertNotEqual(self.invoke()[0], 0)
        path.chmod(0o644)
        with owner.locked(self.policy, os.getuid(), write=True):
            self.assertNotEqual(self.invoke()[0], 0)
        original = self.root / 'old-policy'; path.rename(original); path.symlink_to(original)
        self.assertNotEqual(self.invoke()[0], 0)
        path.unlink(); original.rename(path)
        os.link(path, self.root / 'hardlink')
        self.assertNotEqual(self.invoke()[0], 0)
        (self.root / 'hardlink').unlink()
        self.sha = '0' * 64
        self.assertNotEqual(self.invoke()[0], 0)

    def test_native_local_admit_revoke_cas_matches_reference(self):
        policy = owner.validate(json.loads((self.policy / 'policy.json').read_bytes()) | {'revision': 2})
        args = [str(BINARY), 'admit', '--directory', str(self.policy), '--expected-revision', '1',
                '--policy-hex', owner.encoded(policy).hex()]
        self.assertEqual(subprocess.run(args, capture_output=True, timeout=5).returncode, 0)
        self.assertNotEqual(subprocess.run(args, capture_output=True, timeout=5).returncode, 0)
        result = subprocess.run([str(BINARY), 'revoke', '--directory', str(self.policy), '--expected-revision', '2'],
                                capture_output=True, timeout=5)
        self.assertEqual(result.returncode, 0)
        self.assertEqual(self.invoke()[1]['reason'], 'REVOKED')

    def test_release_rejects_source_extra_files_key_and_tampered_bytes(self):
        bundle = self.root / 'release'
        release.release(BINARY, self.keys['private_key'], bundle)
        value, files = release.verified_release(bundle, self.keys['public_key'])
        self.assertEqual(set(files), release.FILES)
        self.assertFalse(value['source_included'])
        for name in ('owner.py', 'signing.pem', '.git', 'Dockerfile'):
            (bundle / name).write_text('do not transmit')
            with self.assertRaisesRegex(ValueError, 'Exact native release'):
                release.verified_release(bundle, self.keys['public_key'])
            (bundle / name).unlink()
        binary = bundle / 'omc-snapshot-owner'
        binary.write_bytes(binary.read_bytes() + b'tamper')
        with patch.object(installer, 'route') as route:
            with self.assertRaisesRegex(ValueError, 'mismatch'):
                installer.install('/unused', 'delltower', 'uid', bundle, self.keys['public_key'], '/public', '/parent')
            route.assert_not_called()
        source = self.root / 'program'; source.write_text('#!/usr/bin/python3\nprint(1)\n')
        with self.assertRaisesRegex(ValueError, 'ELF64'):
            release.release(source, self.keys['private_key'], self.root / 'bad')

    def test_forged_release_and_legacy_script_registration_are_refused(self):
        bundle = self.root / 'release'
        release.release(BINARY, self.keys['private_key'], bundle)
        signature = bundle / 'release.sig'; signature.write_bytes(b'0' * 64)
        with self.assertRaisesRegex(ValueError, 'Ed25519'):
            release.verified_release(bundle, self.keys['public_key'])
        registration = self.root / 'registration.json'
        registration.write_text(json.dumps({'schema': 'omc-snapshot-owner-ssh/1', 'script_path': '/owner.py'}))
        registration.chmod(0o600)
        with self.assertRaisesRegex(Exception, 'schema'):
            authority.registration(registration)


if __name__ == '__main__':
    unittest.main()
