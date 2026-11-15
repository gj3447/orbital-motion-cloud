import io
import json
from pathlib import Path
import stat
import tempfile
import unittest
import warnings
import zipfile

from scripts import p2p_hswm_probe as probe
from scripts.placement import Refused


class ArchiveBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        model = {'schema': 'omc-agent-cloud-research/1', 'nodes': [
            {'type': 'SOURCE', 'path': 'docs/source.txt'}]}
        self.files = {'bundle/' + n: b'{}' for n in probe.BUNDLE}
        self.files['bundle/content.json'] = probe.encoded(model)
        self.files['sources/docs/source.txt'] = b'original source'
        self.expected = probe.sha(self.files['bundle/content.json'])

    def tearDown(self):
        self.temp.cleanup()

    def test_complete_inventory_restores_into_fresh_root_only(self):
        raw = probe.pack(self.files)
        out = self.root / 'receiver'
        probe.unpack(raw, out, self.expected)
        self.assertEqual((out / 'sources/docs/source.txt').read_bytes(), b'original source')
        with self.assertRaises(FileExistsError):
            probe.unpack(raw, out, self.expected)

    def test_missing_or_extra_sources_fail_before_writing(self):
        for change in ('missing', 'extra'):
            files = dict(self.files)
            if change == 'missing':
                files.pop('sources/docs/source.txt')
            else:
                files['sources/not-requested.txt'] = b'unrequested'
            out = self.root / change
            with self.assertRaisesRegex(Refused, 'inventory'):
                probe.unpack(probe.pack(files), out, self.expected)
            self.assertFalse(out.exists())

    def test_selected_model_mismatch_fails_before_writing(self):
        with self.assertRaisesRegex(Refused, 'Selected model'):
            probe.unpack(probe.pack(self.files), self.root / 'receiver', '0' * 64)
        self.assertFalse((self.root / 'receiver').exists())

    def test_duplicate_symlink_and_escaping_entries_are_rejected(self):
        for kind in ('duplicate', 'symlink', 'escape'):
            stream = io.BytesIO()
            with warnings.catch_warnings(), zipfile.ZipFile(stream, 'w') as archive:
                warnings.simplefilter('ignore', UserWarning)
                for name, content in self.files.items():
                    archive.writestr(name, content)
                if kind == 'duplicate':
                    archive.writestr('bundle/content.json', b'{}')
                elif kind == 'symlink':
                    info = zipfile.ZipInfo('link')
                    info.external_attr = (stat.S_IFLNK | 0o777) << 16
                    archive.writestr(info, '/outside')
                else:
                    archive.writestr('../outside', b'escape')
            with self.subTest(kind=kind), self.assertRaises(Refused):
                probe.unpack(stream.getvalue(), self.root / kind, self.expected)
            self.assertFalse((self.root / kind).exists())

    def test_compressed_oversize_is_rejected_before_expansion(self):
        stream = io.BytesIO()
        with zipfile.ZipFile(stream, 'w', compression=zipfile.ZIP_DEFLATED) as archive:
            archive.writestr('bundle/content.json', b' ' * (probe.MAX_ARCHIVE + 1))
        with self.assertRaisesRegex(Refused, 'Unsupported'):
            probe.unpack(stream.getvalue(), self.root / 'receiver', self.expected)


if __name__ == '__main__':
    unittest.main()
