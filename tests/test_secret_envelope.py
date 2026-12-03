import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts import secret_envelope as se  # noqa: E402

SECRET = b'sk-test-NOT-A-REAL-KEY-0123456789'
READ_FD = 'import os,sys;sys.stdout.buffer.write(os.read(int(os.environ["OMC_SECRET_FD"]),1<<16))'
RUNTIME = Path(os.environ.get('OMC_EVM_RUNTIME') or ROOT.parent / 'metahumocoin')
CHAIN_READY = (RUNTIME / 'node_modules/@foundry-rs/anvil-linux-amd64/bin/anvil').exists()


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir=os.environ.get('XDG_RUNTIME_DIR'))
        self.dir = Path(self.tmp.name)
        os.chmod(self.dir, 0o700)
        self.addCleanup(self.tmp.cleanup)
        self.key_path = self.dir / 'worker.key'
        public = se.generate_key(self.key_path)
        self.key = se.load_key(self.key_path)
        self.recipient = {'name': 'worker-a', 'public_key': public, 'authority': 'DW'}
        se.generate_key(self.dir / 'sender.key')
        self.signer = se.load_key(self.dir / 'sender.key')
        self.sender = se.public_hex(self.signer.public_key())

    def open(self, raw, key=None, **options):
        return se.open_envelope(raw, key or self.key, sender=self.sender, **options)

    def seal(self, **changes):
        options = {'job': 'job-1', 'recipient': self.recipient, 'signer': self.signer, 'purpose': 'unit test', 'ttl': 60,
                   **changes}
        return se.seal(SECRET, **options)

    def raw(self, envelope):
        return se.canonical(envelope)


class EnvelopeTests(Base):
    def test_only_the_named_recipient_key_decrypts(self):
        envelope, request = self.seal()
        raw = self.raw(envelope)
        self.assertNotIn(SECRET, raw)
        self.assertNotIn(SECRET.hex().encode(), raw)
        self.assertEqual(self.open(raw), SECRET)
        self.assertEqual(request['id'], '0x' + envelope['header']['grant_id'])
        se.generate_key(self.dir / 'other.key')
        with self.assertRaisesRegex(ValueError, 'another recipient'):
            self.open(raw, se.load_key(self.dir / 'other.key'))

    def test_changed_header_or_ciphertext_is_rejected(self):
        envelope, _ = self.seal()
        moved = json.loads(self.raw(envelope))
        moved['header']['job'] = 'job-2'
        with self.assertRaisesRegex(ValueError, 'Grant id'):
            self.open(self.raw(moved))
        moved['header']['grant_id'] = se.grant_id(moved['header'])
        with self.assertRaisesRegex(ValueError, 'signature is invalid'):
            self.open(self.raw(moved))
        flipped = json.loads(self.raw(envelope))
        flipped['ciphertext'] = ('00' if flipped['ciphertext'][:2] != '00' else '01') + flipped['ciphertext'][2:]
        with self.assertRaisesRegex(ValueError, 'signature is invalid'):
            self.open(self.raw(flipped))

    def test_envelope_from_an_untrusted_sender_is_rejected(self):
        se.generate_key(self.dir / 'forger.key')
        forged, _ = self.seal(signer=se.load_key(self.dir / 'forger.key'))
        with self.assertRaisesRegex(ValueError, 'not from the trusted sender'):
            self.open(self.raw(forged))
        relabelled = json.loads(self.raw(forged))
        relabelled['sender_public_key'] = self.sender
        with self.assertRaisesRegex(ValueError, 'signature is invalid'):
            self.open(self.raw(relabelled))

    def test_expired_envelope_is_rejected_without_a_chain(self):
        envelope, _ = self.seal(ttl=5)
        with self.assertRaisesRegex(ValueError, 'expired'):
            self.open(self.raw(envelope), now=envelope['header']['expires_at'])

    def test_secret_length_is_hidden_in_fixed_blocks(self):
        short, _ = se.seal(b'a', job='j', recipient=self.recipient, signer=self.signer, purpose='p', ttl=60)
        longer, _ = se.seal(b'a' * 150, job='j', recipient=self.recipient, signer=self.signer, purpose='p', ttl=60)
        self.assertEqual(len(short['ciphertext']), len(longer['ciphertext']))

    def test_envelope_opens_once_per_worker(self):
        raw = self.raw(self.seal()[0])
        self.assertEqual(self.open(raw, consumed=self.dir / 'opened'), SECRET)
        with self.assertRaisesRegex(ValueError, 'already opened'):
            self.open(raw, consumed=self.dir / 'opened')

    def test_key_file_readable_by_others_is_refused(self):
        os.chmod(self.key_path, 0o640)
        with self.assertRaisesRegex(ValueError, 'Owner-only'):
            se.load_key(self.key_path)

    def test_grant_record_must_be_active_and_match(self):
        envelope, request = self.seal()
        raw, address = self.raw(envelope), '0x' + 'ab' * 20
        grant = {'status': 'ACTIVE', 'recipient': address, 'commitment': request['commitment'],
                 'job': request['job'], 'expires_at': request['expires_at']}
        self.assertEqual(self.open(raw, grant=grant, address=address), SECRET)
        for change, message in (({'status': 'REVOKED'}, 'REVOKED'), ({'status': 'MISSING'}, 'MISSING'),
                                ({'commitment': '0x' + '0' * 64}, 'terms differ'),
                                ({'recipient': '0x' + 'cd' * 20}, 'another recipient')):
            with self.assertRaisesRegex(ValueError, message):
                self.open(raw, grant={**grant, **change}, address=address)


class AuthorityTests(Base):
    def test_dw_secret_does_not_reach_metahumo_or_p2p_without_a_recorded_decision(self):
        for authority in ('METAHUMO', 'P2P'):
            target = {**self.recipient, 'authority': authority}
            with self.assertRaisesRegex(ValueError, 'requires a recorded decision'):
                self.seal(recipient=target)
            with self.assertRaisesRegex(ValueError, 'existing file under records'):
                self.seal(recipient=target, decision='docs/OMC_CONSTITUTION.md')
            with self.assertRaisesRegex(ValueError, 'existing file under records'):
                self.seal(recipient=target, decision='records/../cli.py')
            decision = 'records/2026-11-22/metahumo-public-p2p-dw-private/user-verbatim.txt'
            envelope, _ = self.seal(recipient=target, decision=decision)
            self.assertEqual((envelope['header']['origin_authority'], envelope['header']['recipient_authority'],
                              envelope['header']['decision']), ('DW', authority, decision))

    def test_purpose_is_always_required(self):
        with self.assertRaisesRegex(ValueError, 'purpose'):
            self.seal(purpose='  ')


class DeliveryTests(Base):
    def test_child_reads_the_secret_from_a_descriptor_not_argv_or_environment(self):
        probe = ('import os,sys;fd=int(os.environ["OMC_SECRET_FD"]);s=os.read(fd,1<<16);'
                 'leak=s in open("/proc/self/cmdline","rb").read() or s in open("/proc/self/environ","rb").read();'
                 'w=0\ntry:\n os.write(fd,b"x");w=1\nexcept OSError:\n pass\n'
                 'sys.stdout.buffer.write(s+b"|"+str(int(leak)).encode()+b"|"+str(w).encode())')
        done = se.run_with_secret(SECRET, [sys.executable, '-c', probe], capture_output=True)
        self.assertEqual(done.stdout, SECRET + b'|0|0')

    def test_cli_pipes_an_envelope_over_stdin_to_the_worker_command(self):
        raw = self.raw(self.seal()[0])
        command = [sys.executable, str(ROOT / 'cli.py'), 'secret', 'open', '--key', str(self.key_path), '--sender', self.sender,
                   '--no-chain',
                   '--', sys.executable, '-c', READ_FD]
        done = subprocess.run(command, input=raw, capture_output=True)
        self.assertEqual((done.returncode, done.stdout), (0, SECRET), done.stderr)
        self.assertIn(b'NOT_CHECKED_AT_OPEN', done.stderr)
        again = subprocess.run(command, input=raw, capture_output=True)
        self.assertEqual((again.returncode, again.stdout), (1, b''))
        self.assertIn(b'already opened', again.stderr)


@unittest.skipUnless(CHAIN_READY, 'NOT_HYDRATED: sibling metahumocoin EVM toolchain is not installed')
class ChainTests(Base):
    def setUp(self):
        super().setUp()
        self.chain_dir = self.dir / 'chain'
        self.address = se.chain({'action': 'address', 'public_key': self.recipient['public_key']}, self.chain_dir)['address']

    def grant(self, **changes):
        envelope, request = self.seal(**changes)
        return envelope, se.chain({**request, 'recipient': self.address}, self.chain_dir)

    def state(self, envelope):
        return se.chain({'action': 'state', 'id': '0x' + envelope['header']['grant_id']}, self.chain_dir)['grant']

    def test_grant_then_revoke_on_the_real_local_chain(self):
        envelope, granted = self.grant()
        self.assertEqual((granted['grant']['status'], granted['replayed']), ('ACTIVE', False))
        self.assertEqual(granted['grant']['recipient'], self.address)
        raw = self.raw(envelope)
        self.assertEqual(self.open(raw, grant=self.state(envelope), address=self.address), SECRET)
        again = se.chain({'action': 'grant', 'id': '0x' + envelope['header']['grant_id'], 'recipient': self.address,
                          'commitment': granted['grant']['commitment'], 'job': granted['grant']['job'],
                          'expires_at': granted['grant']['expires_at']}, self.chain_dir)
        self.assertTrue(again['replayed'])
        with self.assertRaisesRegex(ValueError, 'different terms'):
            se.chain({'action': 'grant', 'id': '0x' + envelope['header']['grant_id'], 'recipient': self.address,
                      'commitment': '0x' + '11' * 32, 'job': granted['grant']['job'],
                      'expires_at': granted['grant']['expires_at']}, self.chain_dir)
        reason = '0x' + se.sha(b'job cancelled')
        revoked = se.chain({'action': 'revoke', 'id': '0x' + envelope['header']['grant_id'], 'reason': reason}, self.chain_dir)
        self.assertEqual(revoked['grant']['status'], 'REVOKED')
        with self.assertRaisesRegex(ValueError, 'REVOKED'):
            self.open(raw, grant=self.state(envelope), address=self.address)
        log = se.chain({'action': 'log'}, self.chain_dir)['events']
        self.assertEqual([(e['event'], e['id']) for e in log],
                         [('Granted', '0x' + envelope['header']['grant_id']), ('Revoked', '0x' + envelope['header']['grant_id'])])
        text = (self.chain_dir / 'chain.json').read_bytes()
        self.assertNotIn(SECRET, text)
        self.assertNotIn(SECRET.hex().encode(), text)
        self.assertNotIn(envelope['ciphertext'].encode(), text)

    def test_unknown_grant_is_missing_and_short_grant_expires(self):
        envelope, _ = self.seal()
        self.assertEqual(self.state(envelope)['status'], 'MISSING')
        with self.assertRaisesRegex(ValueError, 'MISSING'):
            self.open(self.raw(envelope), grant=self.state(envelope), address=self.address)
        short, granted = self.grant(ttl=3)
        self.assertEqual(granted['grant']['status'], 'ACTIVE')
        time.sleep(max(0, short['header']['expires_at'] - time.time()) + 0.2)
        self.assertEqual(self.state(short)['status'], 'EXPIRED')

    def test_another_key_cannot_revoke_or_reuse_the_chain(self):
        envelope, _ = self.grant()
        (self.chain_dir / 'granter.key').unlink()
        with self.assertRaisesRegex(ValueError, 'Granter key missing'):
            se.chain({'action': 'revoke', 'id': '0x' + envelope['header']['grant_id'], 'reason': '0x' + '22' * 32}, self.chain_dir)
        se.write_private(self.chain_dir / 'granter.key', b'0x' + b'33' * 32 + b'\n')
        with self.assertRaisesRegex(ValueError, 'does not match'):
            se.chain({'action': 'revoke', 'id': '0x' + envelope['header']['grant_id'], 'reason': '0x' + '22' * 32}, self.chain_dir)


if __name__ == '__main__':
    unittest.main()
