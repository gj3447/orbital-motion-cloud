import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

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
        granter = '0x' + 'ee' * 20
        grant = {'status': 'ACTIVE', 'recipient': address, 'granter': granter, 'commitment': request['commitment'],
                 'job': request['job'], 'expires_at': request['expires_at']}
        self.assertEqual(self.open(raw, grant=grant, address=address, granter=granter), SECRET)
        for change, message in (({'status': 'REVOKED'}, 'REVOKED'), ({'status': 'MISSING'}, 'MISSING'),
                                ({'commitment': '0x' + '0' * 64}, 'terms differ'),
                                ({'recipient': '0x' + 'cd' * 20}, 'another recipient'),
                                ({'granter': '0x' + 'cd' * 20}, 'not made by the trusted sender')):
            with self.assertRaisesRegex(ValueError, message):
                self.open(raw, grant={**grant, **change}, address=address, granter=granter)

    def test_wrong_field_types_are_refused_as_invalid_envelopes(self):
        envelope = json.loads(self.raw(self.seal()[0]))
        for change in ({'signature': 7}, {'nonce': None}):
            with self.assertRaisesRegex(ValueError, 'Invalid envelope field type'):
                self.open(self.raw({**envelope, **change}))
        with self.assertRaisesRegex(ValueError, 'Invalid envelope field type'):
            self.open(self.raw({**envelope, 'header': {**envelope['header'], 'job': 5}}))
        with self.assertRaisesRegex(ValueError, 'Invalid envelope'):
            se.unpack(b'[' * 100000)


class AuthorityTests(Base):
    def test_dw_secret_does_not_reach_metahumo_or_p2p_without_a_recorded_decision(self):
        root = self.dir / 'root'
        (root / 'records/2026-12-03').mkdir(parents=True)
        (root / 'records/2026-12-03/decision.txt').write_text('worker-a에게 이 비밀을 건넨다')
        (root / 'records/2026-12-03/unrelated.txt').write_text('다른 내용')
        (root / 'outside.txt').write_text('worker-a')
        for authority in ('METAHUMO', 'P2P'):
            target = {**self.recipient, 'authority': authority}
            with self.assertRaisesRegex(ValueError, 'requires a recorded decision'):
                self.seal(recipient=target, root=root)
            for wrong in ('outside.txt', 'records/../outside.txt', 'records/2026-12-03/missing.txt'):
                with self.assertRaisesRegex(ValueError, 'existing file under records'):
                    self.seal(recipient=target, decision=wrong, root=root)
            with self.assertRaisesRegex(ValueError, 'does not name recipient'):
                self.seal(recipient=target, decision='records/2026-12-03/unrelated.txt', root=root)
            decision = 'records/2026-12-03/decision.txt'
            header = self.seal(recipient=target, decision=decision, root=root)[0]['header']
            self.assertEqual((header['origin_authority'], header['recipient_authority'], header['decision']),
                             ('DW', authority, decision))
            self.assertEqual(header['decision_sha256'], se.sha((root / decision).read_bytes()))

    def test_origin_comes_from_the_secret_file_label_and_defaults_to_dw(self):
        secret = self.dir / 'token'
        se.write_private(secret, SECRET)
        self.assertEqual(se.secret_origin(secret), 'DW')
        se.write_private(self.dir / 'token.authority', b'METAHUMO\n')
        self.assertEqual(se.secret_origin(secret), 'METAHUMO')
        os.chmod(self.dir / 'token.authority', 0o644)
        with self.assertRaisesRegex(ValueError, 'Owner-only'):
            se.secret_origin(secret)
        (self.dir / 'token.authority').unlink()
        se.write_private(self.dir / 'token.authority', b'P2P\n')
        with self.assertRaisesRegex(ValueError, 'Unknown authority label'):
            se.secret_origin(secret)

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

    def packet(self, envelope, **options):
        status = se.sign_status(envelope['header']['grant_id'], options.pop('signer', self.signer), **options)
        return se.canonical({'envelope': envelope, 'status': status})

    def test_host_off_the_chain_needs_a_fresh_status_signed_by_the_sender(self):
        envelope, _ = self.seal()
        gid = envelope['header']['grant_id']
        raw, status = se.unpack(self.packet(envelope))
        self.assertEqual(raw, self.raw(envelope))
        se.check_status(status, gid, self.sender)
        with self.assertRaisesRegex(ValueError, 'signed grant status is required'):
            se.check_status(se.unpack(self.raw(envelope))[1], gid, self.sender)
        with self.assertRaisesRegex(ValueError, 'stale'):
            se.check_status(status, gid, self.sender, now=status['valid_until'])
        with self.assertRaisesRegex(ValueError, 'another grant'):
            se.check_status(status, '0' * 64, self.sender)
        with self.assertRaisesRegex(ValueError, 'signature is invalid'):
            se.check_status({**status, 'valid_until': status['valid_until'] + 100}, gid, self.sender)
        se.generate_key(self.dir / 'forger.key')
        forged = se.sign_status(gid, se.load_key(self.dir / 'forger.key'))
        with self.assertRaisesRegex(ValueError, 'signature is invalid'):
            se.check_status(forged, gid, self.sender)
        with self.assertRaisesRegex(ValueError, '1..300'):
            se.sign_status(gid, self.signer, valid=301)

    def test_cli_pipes_an_envelope_over_stdin_to_the_worker_command(self):
        envelope = self.seal()[0]
        bare, raw = self.raw(envelope), self.packet(envelope)
        command = [sys.executable, str(ROOT / 'cli.py'), 'secret', 'open', '--key', str(self.key_path), '--sender', self.sender,
                   '--no-chain',
                   '--', sys.executable, '-c', READ_FD]
        refused = subprocess.run(command, input=bare, capture_output=True)
        self.assertEqual((refused.returncode, refused.stdout), (1, b''))
        self.assertIn(b'signed grant status is required', refused.stderr)
        stale = subprocess.run(command, input=self.packet(envelope, now=time.time() - 1000), capture_output=True)
        self.assertEqual((stale.returncode, stale.stdout), (1, b''))
        self.assertIn(b'stale', stale.stderr)
        done = subprocess.run(command, input=raw, capture_output=True)
        self.assertEqual((done.returncode, done.stdout), (0, SECRET), done.stderr)
        self.assertIn(b'ACTIVE_BY_SIGNED_STATUS', done.stderr)
        typo = [*command[:-3], '/nonexistent/program']
        missing = subprocess.run(typo, input=self.packet(self.seal(job='job-typo')[0]), capture_output=True)
        self.assertIn(b'Command not found', missing.stderr)
        self.assertFalse((self.dir / 'opened').exists() and len(list((self.dir / 'opened').iterdir())) > 1)
        again = subprocess.run(command, input=raw, capture_output=True)
        self.assertEqual((again.returncode, again.stdout), (1, b''))
        self.assertIn(b'already opened', again.stderr)


@unittest.skipUnless(CHAIN_READY, 'NOT_HYDRATED: sibling metahumocoin EVM toolchain is not installed')
class ChainTests(Base):
    def setUp(self):
        super().setUp()
        self.chain_dir = self.dir / 'chain'
        self.address = se.chain({'action': 'address', 'public_key': self.recipient['public_key']}, self.chain_dir)['address']
        self.granter = se.chain({'action': 'init'}, self.chain_dir)['registry']['granter']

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
        self.assertEqual(self.open(raw, grant=self.state(envelope), address=self.address, granter=self.granter), SECRET)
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
            self.open(raw, grant=self.state(envelope), address=self.address, granter=self.granter)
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
            self.open(self.raw(envelope), grant=self.state(envelope), address=self.address, granter=self.granter)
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


MHC_TOOL = RUNTIME / 'tools/secret_grant.mjs'


@unittest.skipUnless(CHAIN_READY and MHC_TOOL.is_file(), 'NOT_HYDRATED: metahumocoin chain tool with secret_grant.mjs is not installed')
class MhcChainTests(ChainTests):
    """The same grant, revocation and opening checks, on the market chain tool owned by metahumocoin."""

    def setUp(self):
        self.backend = patch.dict(os.environ, {'OMC_SECRET_CHAIN': 'mhc'})
        self.backend.start()
        self.addCleanup(self.backend.stop)
        super().setUp()

    def test_grant_and_escrow_of_the_same_job_are_read_together(self):
        registry = se.chain({'action': 'init'}, self.chain_dir)['registry']
        self.assertEqual((registry['chain_id'], registry['scope']), (31337, 'MHC_LOCAL_ANVIL_ALPHA'))
        envelope, granted = self.grant()
        job = '0x' + se.sha(envelope['header']['job'].encode())
        self.assertEqual((granted['grant']['status'], granted['grant']['job']), ('ACTIVE', job))
        # No market job was funded under this name: the joint read says so instead of omitting the escrow.
        self.assertEqual((granted['escrow_job']['id'], granted['escrow_job']['state']), (job, 'MISSING'))
        deadline = int(time.time()) + 900
        funded = subprocess.run(['node', str(RUNTIME / 'tools/market_chain.mjs'), str(self.chain_dir)], capture_output=True,
                                input=json.dumps({'action': 'fund', 'id': job, 'requester': 'requester', 'provider': 'provider-a',
                                                  'price': 10, 'cap': 10, 'deadline': deadline, 'terms': '0x' + '11' * 32}).encode())
        self.assertEqual(funded.returncode, 0, funded.stderr)
        state = se.chain({'action': 'state', 'id': '0x' + envelope['header']['grant_id']}, self.chain_dir)
        self.assertEqual((state['grant']['status'], state['escrow_job']['state'], state['escrow_job']['price']), ('ACTIVE', 'FUNDED', '10'))


if __name__ == '__main__':
    unittest.main()
