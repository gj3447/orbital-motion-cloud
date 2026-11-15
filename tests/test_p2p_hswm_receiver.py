import json
import os
from contextlib import contextmanager
from pathlib import Path
import selectors
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from scripts import p2p_hswm_receiver as receiver
from scripts import p2p_hswm_probe as snapshot
from scripts.placement import Refused


class SelectionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.control = self.root / 'selection'
        self.archive = self.root / 'cached.zip'
        model = {'schema': 'omc-agent-cloud-research/1', 'nodes': [
            {'type': 'SOURCE', 'path': 'docs/source.txt'}]}
        files = {'bundle/' + n: b'{}' for n in snapshot.BUNDLE}
        files['bundle/content.json'] = snapshot.encoded(model)
        files['sources/docs/source.txt'] = b'source'
        raw = snapshot.pack(files)
        self.archive.write_bytes(raw)
        self.options = dict(archive_sha256=snapshot.sha(raw), size_bytes=len(raw),
                            model_sha256=snapshot.sha(files['bundle/content.json']), peer_id='Peer123')
        self.select()
        self.addCleanup(patch.stopall)
        self.runtime = patch.object(receiver, '_runtime_pins', return_value={'test': 'fixed'}).start()
        self.native = patch.object(receiver, 'native_read', return_value={'status': 'PASS', 'rows': [{'answer': 'ok'}]}).start()

    def select(self, revision=0, **changes):
        return receiver.select(self.control, expected_revision=revision, clock=lambda: 100,
                               **(self.options | changes))

    def read(self, revision=1, **changes):
        return receiver.read(self.control, expected_revision=revision, archive=self.archive,
                             question='test', clock=lambda: 101, **changes)

    def test_cached_read_revalidates_and_returns_actual_reader_rows(self):
        value = self.read()
        self.assertEqual(value['native']['rows'], [{'answer': 'ok'}])
        self.assertEqual(value['transfer']['status'], 'CACHE_VERIFIED')
        self.assertFalse(value['transfer']['peer_authenticated_this_call'])
        self.assertEqual(value['remote_use_authority'], 'NOT_CONNECTED')
        self.native.assert_called_once()
        self.assertFalse(self.native.call_args.args[0].exists())  # isolated expansion cleaned

    def test_revoked_cache_is_not_used(self):
        receiver.revoke(self.control, expected_revision=1)
        with self.assertRaisesRegex(Refused, 'revision'):
            self.read()
        with self.assertRaisesRegex(Refused, 'revoked'):
            self.read(2)
        self.native.assert_not_called()
        self.assertTrue(self.archive.exists())

    def test_expired_selection_blocks_before_cache_read(self):
        self.select(1, ttl_seconds=1)
        with self.assertRaisesRegex(Refused, 'expired'):
            self.read(2)
        self.native.assert_not_called()

    def test_reselect_requires_new_revision_even_for_same_bytes(self):
        self.select(1)
        with self.assertRaisesRegex(Refused, 'revision'):
            self.read()
        self.assertEqual(self.read(2)['selection_revision'], 2)
        with self.assertRaisesRegex(Refused, 'revision'):
            self.select(1)

    def test_revoke_during_validation_discards_result(self):
        self.native.side_effect = lambda *args: receiver.revoke(self.control, expected_revision=1)
        with self.assertRaisesRegex(Refused, 'revision'):
            self.read()

    def test_reselect_during_validation_discards_result_even_same_bytes(self):
        self.native.side_effect = lambda *args: self.select(1)
        with self.assertRaisesRegex(Refused, 'revision'):
            self.read()

    def test_expiry_during_validation_discards_result(self):
        ticks = iter([101, 1000])
        with self.assertRaisesRegex(Refused, 'expired'):
            receiver.read(self.control, expected_revision=1, archive=self.archive,
                          question='test', clock=lambda: next(ticks))

    def test_revoke_during_slow_cleanup_discards_result(self):
        temporary_directory = tempfile.TemporaryDirectory

        @contextmanager
        def cleanup_then_revoke(*args, **kwargs):
            with temporary_directory(*args, **kwargs) as directory:
                yield directory
            receiver.revoke(self.control, expected_revision=1)

        with patch.object(receiver.tempfile, 'TemporaryDirectory', cleanup_then_revoke):
            with self.assertRaisesRegex(Refused, 'revision'):
                self.read()

    def test_archive_and_model_pins_fail_closed(self):
        raw = self.archive.read_bytes()
        self.archive.write_bytes(raw[:-1] + bytes([raw[-1] ^ 1]))
        with self.assertRaisesRegex(Refused, 'pin mismatch'):
            self.read()
        self.archive.write_bytes(raw)
        self.select(1, model_sha256='0' * 64)
        with self.assertRaisesRegex(Refused, 'Selected model'):
            self.read(2)
        self.native.assert_not_called()

    def test_validation_failure_and_runtime_drift_never_release_rows(self):
        self.native.side_effect = Refused('bad journal')
        with self.assertRaisesRegex(Refused, 'bad journal'):
            self.read()
        self.native.side_effect = None
        self.runtime.side_effect = [{'runtime': 1}, {'runtime': 2}]
        with self.assertRaisesRegex(Refused, 'validator changed'):
            self.read()

    def test_private_control_boundary_and_symlinks(self):
        self.control.chmod(0o755)
        with self.assertRaisesRegex(Refused, 'private'):
            self.read()
        self.control.chmod(0o700)
        path = self.control / 'selection.json'
        original = self.root / 'outside.json'
        path.rename(original)
        path.symlink_to(original)
        with self.assertRaises(Refused):
            self.read()
        link = self.root / 'selection-link'
        link.symlink_to(self.control)
        with self.assertRaisesRegex(Refused, 'Direct'):
            receiver.revoke(link, expected_revision=1)

    def test_missing_selection_and_conflicting_writer(self):
        with self.assertRaises(OSError):
            receiver.read(self.root / 'missing', expected_revision=1, archive=self.archive, question='test')
        with receiver._locked(self.control, write=True):
            with self.assertRaisesRegex(Refused, 'busy'):
                self.read()
            with self.assertRaisesRegex(Refused, 'busy'):
                self.select(1)

    def test_missing_cache_does_not_invent_a_provider(self):
        self.archive.unlink()
        with self.assertRaisesRegex(Refused, 'not cached'):
            self.read()
        self.native.assert_not_called()

    def test_cli_blocked_exit_has_no_query_rows(self):
        receiver.revoke(self.control, expected_revision=1)
        result = subprocess.run(['python3', str(snapshot.ROOT / 'cli.py'), 'snapshot', 'read',
                                 '--selection-dir', str(self.control), '--expected-revision', '2',
                                 '--archive', str(self.archive), '--question', 'test'],
                                capture_output=True, text=True, timeout=5)
        self.assertEqual(result.returncode, 2)
        value = json.loads(result.stdout)
        self.assertEqual(value['status'], 'BLOCKED')
        self.assertNotIn('rows', value)


@unittest.skipUnless(os.environ.get('OMC_SNAPSHOT_INTEGRATION') == '1',
                     'Set OMC_SNAPSHOT_INTEGRATION=1 with hydrated research sources and native runtime')
class NativeReceiverTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.temp.cleanup)
        cls.root = Path(cls.temp.name)
        model_path = snapshot.ROOT / 'graph/p2p-hswm-research.json'
        model = json.loads(model_path.read_bytes())
        snapshot.node('export', '--model', model_path, '--output-dir', cls.root / 'sender')
        cls.files = {'bundle/' + name: (cls.root / 'sender' / name).read_bytes() for name in snapshot.BUNDLE}
        cls.files.update({'sources/' + p: (snapshot.ROOT / p).read_bytes() for p in snapshot.source_paths(model)})
        cls.question = model['questions'][0]
        cls.keys = {}
        for name in ('server', 'client'):
            key = cls.root / (name + '.key')
            result = subprocess.run([str(receiver.transport.DEFAULT_BINARY), 'keygen', '--identity', str(key)],
                                    capture_output=True, check=True, timeout=5)
            cls.keys[name] = key, json.loads(result.stdout)['peer_id']

    def prepare(self, name, files=None):
        directory = self.root / name
        directory.mkdir()
        raw = snapshot.pack(files or self.files)
        control, archive = directory / 'selection', directory / 'cache.zip'
        selection = receiver.select(control, expected_revision=0, archive_sha256=snapshot.sha(raw),
                                    size_bytes=len(raw), model_sha256=snapshot.sha(self.files['bundle/content.json']),
                                    peer_id=self.keys['server'][1])
        return raw, control, archive, selection

    def test_actual_transfer_native_query_cached_reread_and_revocation(self):
        raw, control, archive, _ = self.prepare('transport')
        provider = subprocess.Popen([str(receiver.transport.DEFAULT_BINARY), 'serve', '--identity', str(self.keys['server'][0]),
            '--allow-peer', self.keys['client'][1], '--sha256', snapshot.sha(raw), '--size', str(len(raw)), '--timeout', '20'],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        try:
            provider.stdin.write(raw)
            provider.stdin.close()
            with selectors.DefaultSelector() as ready:
                ready.register(provider.stdout, selectors.EVENT_READ)
                self.assertTrue(ready.select(5))
                address = json.loads(provider.stdout.readline())['address']
            value = receiver.read(control, expected_revision=1, archive=archive, question=self.question['id'],
                                  identity=self.keys['client'][0], address=address, timeout=10)
            self.assertEqual(provider.wait(timeout=5), 0)
            self.assertEqual(value['native']['rows'], self.question['expected'])
            self.assertEqual(value['transfer']['status'], 'RECEIVED_VERIFIED')
            self.assertEqual(value['native']['replay']['atoms'], 35)
            completed = subprocess.run(['python3', str(snapshot.ROOT / 'cli.py'), 'snapshot', 'read',
                '--selection-dir', str(control), '--expected-revision', '1', '--archive', str(archive),
                '--question', self.question['id']], capture_output=True, text=True, check=True, timeout=90)
            cached = json.loads(completed.stdout)
            self.assertEqual(cached['native']['rows'], value['native']['rows'])
            self.assertEqual(cached['transfer']['status'], 'CACHE_VERIFIED')
            receiver.revoke(control, expected_revision=1)
            with self.assertRaisesRegex(Refused, 'revoked'):
                receiver.read(control, expected_revision=2, archive=archive, question=self.question['id'])
        finally:
            if provider.poll() is None:
                provider.terminate()
            provider.wait(timeout=5)
            provider.stdout.close()
            provider.stderr.close()

    def test_new_archive_hash_does_not_hide_source_corruption(self):
        files = dict(self.files)
        name = next(n for n in files if n.startswith('sources/'))
        files[name] = bytes([files[name][0] ^ 1]) + files[name][1:]
        raw, control, archive, _ = self.prepare('corrupt', files)
        archive.write_bytes(raw)
        with self.assertRaisesRegex(Refused, 'Source changed|Pinned file changed'):
            receiver.read(control, expected_revision=1, archive=archive, question=self.question['id'])


if __name__ == '__main__':
    unittest.main()
