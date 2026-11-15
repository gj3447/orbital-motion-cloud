import copy
import hashlib
import json
import os
from pathlib import Path
import selectors
import subprocess
import tempfile
import unittest
from contextlib import contextmanager
from unittest.mock import patch

from scripts import p2p_transfer as p2p
from scripts import rebalance_corpus as corpus
from scripts.placement import Refused, canonical, digest
from scripts.rebalance_workload_evidence import validate_bundle


class StagingTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        (self.root / 'user.txt').write_text('원본 출처\r\n', encoding='utf-8')
        (self.root / 'ai.txt').write_text('Separate interpretation\n', encoding='utf-8')
        self.bundle = corpus.prepare(self.root, ['user.txt', 'ai.txt'], {
            'usl_graph': {'schema': 'usl-resource-graph/v1', 'resources': []},
            'hswm_read_set': {'status': 'NOT_CONNECTED'},
        }, self.root / 'sender.jsonl')
        self.raw = (self.root / 'sender.jsonl').read_bytes()
        self.transport = dict(binary='/unused/native', identity=self.root / 'client.key',
                              peer='pinned-peer', address='/ip4/127.0.0.1/tcp/1234', timeout=2)
        self.staging = dict(input_out=self.root / 'received.jsonl', bundle_out=self.root / 'received.json', **self.transport)

    def tearDown(self):
        self.temp.cleanup()

    def network(self, raw=None, code=0):
        return patch.object(p2p.subprocess, 'run', return_value=subprocess.CompletedProcess(
            [], code, self.raw if raw is None else raw, b'network error' if code else b''))

    def test_received_copy_preserves_sources_and_context_when_sender_path_is_absent(self):
        (self.root / 'sender.jsonl').unlink()
        with self.network(), patch.object(p2p, 'executable', return_value='/unused/native'):
            bound, receipt = p2p.stage(self.bundle, **self.staging)
        self.assertEqual(receipt['status'], 'RECEIVED_VERIFIED')
        self.assertTrue(receipt['peer_authenticated_this_call'])
        for field in ('source_documents', 'semantic_context', 'semantic_context_digest', 'expected_result', 'template', 'data_mode'):
            self.assertEqual(bound[field], self.bundle[field])
        self.assertNotEqual(bound['bundle_digest'], self.bundle['bundle_digest'])
        self.assertEqual(validate_bundle(bound), bound)
        self.assertEqual(self.bundle['input']['path'], str(self.root / 'sender.jsonl'))

    def test_resume_reuses_verified_bytes_and_existing_owner_operation(self):
        p2p.publish(self.staging['input_out'], self.raw)
        (self.root / 'sender.jsonl').unlink()
        with patch.object(p2p.subprocess, 'run') as network, patch.object(p2p.rebalance_workload, 'run', return_value={'job_id': 'same-job'}) as owner:
            for _ in range(2):
                result = p2p.run(self.bundle, owner='/owner', operation='/operation', key='same-key', **self.staging)
                self.assertEqual(result['transfer']['status'], 'CACHE_VERIFIED')
                self.assertFalse(result['transfer']['peer_authenticated_this_call'])
                self.assertEqual(result['workload']['job_id'], 'same-job')
            network.assert_not_called()
            self.assertEqual(owner.call_args_list[0], owner.call_args_list[1])
            args = owner.call_args.args
            self.assertEqual((args[0], args[1], args[3]), ('/owner', '/operation', 'same-key'))
            validate_bundle(args[2])

    def test_changed_bytes_and_failed_fetch_do_not_publish(self):
        for raw, code in ((b'bad bytes', 0), (self.raw, 2)):
            with self.subTest(code=code), self.network(raw, code), patch.object(p2p, 'executable', return_value='/unused/native'):
                with self.assertRaises(Refused):
                    p2p.stage(self.bundle, **self.staging)
            self.assertFalse(self.staging['input_out'].exists())
            self.assertFalse(self.staging['bundle_out'].exists())

    def test_invalid_declaration_never_reaches_owner_even_with_valid_content(self):
        p2p.publish(self.staging['input_out'], self.raw)
        cases = []
        altered = copy.deepcopy(self.bundle)
        altered['expected_result']['characters'] += 1
        cases.append(altered)
        altered = copy.deepcopy(self.bundle)
        altered['semantic_context']['hswm_read_set']['status'] = 'FORGED'
        cases.append(altered)
        altered = copy.deepcopy(self.bundle)
        altered['source_documents'][0]['source_uri'] = 'different-source'
        cases.append(altered)
        altered = copy.deepcopy(self.bundle)
        altered['input']['path'] = 'relative/path'
        cases.append(altered)
        for altered in cases:
            altered['bundle_digest'] = digest({k: v for k, v in altered.items() if k != 'bundle_digest'})
            with self.subTest(bundle=altered), patch.object(p2p.rebalance_workload, 'run') as owner:
                with self.assertRaises(Refused):
                    p2p.run(altered, owner='/owner', operation='/operation', key='same-key', **self.staging)
                owner.assert_not_called()
        self.assertFalse(self.staging['bundle_out'].exists())

    def test_original_declaration_digest_is_checked_before_network(self):
        self.bundle['bundle_digest'] = 'sha256:' + '0' * 64
        with patch.object(p2p.subprocess, 'run') as network, self.assertRaises(Refused):
            p2p.stage(self.bundle, **self.staging)
        network.assert_not_called()

    def test_conflicting_destination_is_never_overwritten(self):
        self.staging['input_out'].write_bytes(b'keep me')
        with patch.object(p2p.subprocess, 'run') as network, self.assertRaises(Refused):
            p2p.stage(self.bundle, **self.staging)
        network.assert_not_called()
        self.assertEqual(self.staging['input_out'].read_bytes(), b'keep me')

    def test_conflicting_bound_declaration_does_not_submit(self):
        p2p.publish(self.staging['input_out'], self.raw)
        self.staging['bundle_out'].write_bytes(b'keep declaration')
        with patch.object(p2p.rebalance_workload, 'run') as owner, self.assertRaises(Refused):
            p2p.run(self.bundle, owner='/owner', operation='/operation', key='same-key', **self.staging)
        owner.assert_not_called()
        self.assertEqual(self.staging['bundle_out'].read_bytes(), b'keep declaration')

    def test_symlinks_empty_oversize_and_boolean_sizes_are_rejected(self):
        self.staging['input_out'].symlink_to(self.root / 'sender.jsonl')
        with self.assertRaises(Refused):
            p2p.stage(self.bundle, **self.staging)
        for size in (0, corpus.MAX_BYTES + 1, True):
            with self.subTest(size=size), self.assertRaises(Refused):
                p2p.pin(self.bundle['input']['sha256'], size)

    def test_atomic_publication_is_private_and_idempotent(self):
        path = self.root / 'result.json'
        p2p.publish(path, b'{"result":"verified"}\n')
        p2p.publish(path, b'{"result":"verified"}\n')
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(list(self.root.glob('.result.json.*')), [])


@unittest.skipUnless(os.environ.get('OMC_P2P_BINARY'), 'Set OMC_P2P_BINARY for real libp2p process tests')
class NativeTransportTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.binary = str(Path(os.environ['OMC_P2P_BINARY']).resolve())
        self.ids = {}
        for name in ('server', 'client', 'stranger'):
            output = subprocess.run([self.binary, 'keygen', '--identity', str(self.root / (name + '.key'))],
                                    capture_output=True, check=True, timeout=5)
            self.ids[name] = json.loads(output.stdout)['peer_id']

    def tearDown(self):
        self.temp.cleanup()

    @contextmanager
    def provider(self, raw, *, transfers=1):
        process = subprocess.Popen([
            self.binary, 'serve', '--identity', str(self.root / 'server.key'),
            '--allow-peer', self.ids['client'], '--sha256', hashlib.sha256(raw).hexdigest(),
            '--size', str(len(raw)), '--timeout', '15', '--max-transfers', str(transfers),
        ], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        try:
            process.stdin.write(raw)
            process.stdin.close()
            with selectors.DefaultSelector() as selector:
                selector.register(process.stdout, selectors.EVENT_READ)
                self.assertTrue(selector.select(5), 'Provider readiness deadline')
                line = process.stdout.readline()
            self.assertTrue(line, 'Provider failed before listening')
            ready = json.loads(line)
            self.assertEqual(ready['peer_id'], self.ids['server'])
            yield process, ready['address']
        finally:
            if process.poll() is None:
                process.terminate()
            process.wait(timeout=5)
            process.stdout.close()
            process.stderr.close()

    def fetch(self, raw, address, **overrides):
        args = dict(binary=self.binary, identity=self.root / 'client.key', peer=self.ids['server'],
                    address=address, sha256=hashlib.sha256(raw).hexdigest(), size=len(raw),
                    output=self.root / 'received', timeout=3)
        args.update(overrides)
        return p2p.fetch(**args)

    def test_real_encrypted_transfer_and_offline_cache(self):
        raw = '원문\r\n해시 보존\n'.encode() * 2048
        with self.provider(raw) as (server, address):
            receipt = self.fetch(raw, address)
            self.assertEqual(receipt['status'], 'RECEIVED_VERIFIED')
            self.assertEqual(server.wait(timeout=5), 0)
        self.assertEqual((self.root / 'received').read_bytes(), raw)
        self.assertEqual(self.fetch(raw, address)['status'], 'CACHE_VERIFIED')

    def test_offhost_source_and_archive_are_rejected_before_listening(self):
        for raw in (b"print('private project source')", b'PK\x03\x04source archive'):
            result = subprocess.run([self.binary, 'serve', '--identity', str(self.root / 'server.key'),
                '--allow-peer', self.ids['client'], '--listen', '/ip4/0.0.0.0/tcp/0',
                '--sha256', hashlib.sha256(raw).hexdigest(), '--size', str(len(raw)), '--timeout', '1'],
                input=raw, capture_output=True, timeout=3)
            self.assertEqual(result.returncode, 2)
            self.assertNotIn(b'LISTENING', result.stdout)
            self.assertIn(b'document data only', result.stderr)

    def test_full_four_mib_blob(self):
        raw = bytes(range(256)) * (corpus.MAX_BYTES // 256)
        with self.provider(raw) as (server, address):
            self.fetch(raw, address, timeout=10)
            self.assertEqual(server.wait(timeout=5), 0)
        self.assertEqual((self.root / 'received').read_bytes(), raw)

    def test_unauthorized_client_cannot_fetch(self):
        raw = b'only authorized peer may read'
        with self.provider(raw) as (_, address):
            with self.assertRaises(Refused):
                self.fetch(raw, address, identity=self.root / 'stranger.key')
            self.assertFalse((self.root / 'received').exists())
            self.fetch(raw, address)

    def test_wrong_server_identity_cannot_fetch(self):
        raw = b'pinned server identity'
        with self.provider(raw) as (_, address):
            # Omit the suffix so the Noise handshake, not address validation,
            # must detect that the dialed peer differs from the expected peer.
            address = address.split('/p2p/')[0]
            with self.assertRaises(Refused):
                self.fetch(raw, address, peer=self.ids['stranger'])
        self.assertFalse((self.root / 'received').exists())

    def test_wrong_hash_or_size_never_publishes(self):
        raw = b'known immutable blob'
        with self.provider(raw, transfers=2) as (_, address):
            for changed in ({'sha256': '0' * 64}, {'size': len(raw) + 1}):
                with self.subTest(changed=changed), self.assertRaises(Refused):
                    self.fetch(raw, address, **changed)
                self.assertFalse((self.root / 'received').exists())
            self.fetch(raw, address)

    def test_real_transfer_stages_remote_declaration_before_owner_gate(self):
        source = self.root / 'source.txt'
        source.write_text('user source stays separate', encoding='utf-8')
        bundle = corpus.prepare(self.root, ['source.txt'], {
            'usl_graph': {'schema': 'usl-resource-graph/v1'}, 'hswm_read_set': {'status': 'NOT_CONNECTED'},
        }, self.root / 'sender.jsonl')
        raw = (self.root / 'sender.jsonl').read_bytes()
        (self.root / 'sender.jsonl').unlink()
        with self.provider(raw) as (_, address), patch.object(p2p.rebalance_workload, 'run', return_value={'state': 'QUEUED'}) as owner:
            result = p2p.run(bundle, owner='/owner', operation='/same-operation', key='p2p-test',
                             input_out=self.root / 'received', bundle_out=self.root / 'bound.json',
                             binary=self.binary, identity=self.root / 'client.key', peer=self.ids['server'], address=address)
            self.assertEqual(result['transfer']['status'], 'RECEIVED_VERIFIED')
            validate_bundle(owner.call_args.args[2])
            self.assertEqual(owner.call_args.args[2]['source_documents'], bundle['source_documents'])

    def test_provider_disappears_fetch_is_bounded(self):
        raw = b'provider gone'
        with self.provider(raw) as (server, address):
            server.terminate()
            server.wait(timeout=5)
        with self.assertRaises(Refused):
            self.fetch(raw, address, timeout=1)
        self.assertFalse((self.root / 'received').exists())

    def test_key_cannot_be_overwritten_or_world_readable(self):
        key = self.root / 'client.key'
        original = key.read_bytes()
        result = subprocess.run([self.binary, 'keygen', '--identity', str(key)], capture_output=True, timeout=5)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(key.read_bytes(), original)
        key.chmod(0o644)
        result = subprocess.run([self.binary, 'peer-id', '--identity', str(key)], capture_output=True, timeout=5)
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn(original, result.stdout + result.stderr)


if __name__ == '__main__':
    unittest.main()
