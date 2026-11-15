"""Retirement must preserve exact bytes and refuse uncertain source identity."""
import hashlib
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from deploy import remove_legacy_resource_sources as m


class RetirementTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        (Path(self.tmp.name) / '.cache/native-resource/delltower').mkdir(parents=True)
        self.home = '/data/kjra'; self.directory = self.home + '/.cache/metahumotonic-resource'
        self.path = self.directory + '/resource_runner.py'
        self.raw = b'# exact old project bytes\n'
        self.files = [self.path]; self.removed = []; self.live = False; self.changed = False
        self.entry = {'binary_sha256': 'a' * 64}
        self.jobs = [{'state': 'SUCCEEDED', 'reservation_active': False,
                      'allocation': {'code_digest_kind': 'FILE_BYTES'},
                      'spec': {'template': 'dell-gpu-buffer-audit/v1', 'code_sha256': 'a' * 64}}]
        self.admin = type('Admin', (), {'remote': self.command, 'root': self.command})()
        for p in (patch.object(m, 'ROOT', Path(self.tmp.name)),
                  patch.object(m, 'Admin', return_value=self.admin),
                  patch.object(m.resource_native, 'registration', return_value=(self.entry, 'registration'))):
            p.start(); self.addCleanup(p.stop)

    def command(self, *args, **kwargs):
        cmd = Path(args[0]).name
        if cmd == 'id': return b'1001\n' if args[1] == '-u' else b'kjra\n'
        if cmd == 'getent': return f'kjra:x:1001:1001::{self.home}:/bin/bash\n'.encode()
        if cmd == 'pgrep': return b'123\n' if self.live else b''
        if cmd == 'find':
            if '*.json' in args: return (self.directory + '/run.json\n').encode()
            return ('\n'.join(self.files) + ('\n' if self.files else '')).encode()
        if cmd == 'jq': return b'["old-run","SUCCEEDED","COMMITTED",true]'
        if cmd == 'readlink': return (args[-1] + '\n').encode()
        if cmd == 'stat': return b'1001\n' if args[2] == '%u' else f'regular file:1:1001:{len(self.raw)}'.encode()
        if cmd == 'dd': return self.raw
        if cmd == 'sha256sum': return (('0' * 64 if self.changed else hashlib.sha256(self.raw).hexdigest()) + '  file').encode()
        if cmd == 'rm': self.removed.append(args[-1]); self.files.remove(args[-1]); return b''
        raise AssertionError(args)

    def test_apply_archives_exact_bytes_and_preserves_records(self):
        result = m.retire('delltower', self.jobs, True)
        self.assertEqual(result['status'], 'RETIRED'); self.assertEqual(result['preserved_run_records'], 1)
        self.assertEqual(self.removed, [self.path])
        archive = Path(self.tmp.name) / '.cache/native-resource/delltower/retired-sources' / hashlib.sha256(self.raw).hexdigest() / 'resource_runner.py'
        self.assertEqual(archive.read_bytes(), self.raw)
        self.assertEqual(archive.stat().st_mode & 0o777, 0o600)

    def test_busy_missing_native_proof_and_drift_never_delete(self):
        for mode in ('busy', 'missing', 'drift'):
            self.live = mode == 'busy'; self.changed = mode == 'drift'
            with self.subTest(mode=mode), self.assertRaises(ValueError):
                m.retire('delltower', [] if mode == 'missing' else self.jobs, True)
            self.assertEqual(self.removed, [])

    def test_unknown_source_and_symlink_refuse_before_any_deletion(self):
        self.files.append(self.directory + '/unowned.py')
        with self.assertRaisesRegex(ValueError, 'Unregistered source'): m.retire('delltower', self.jobs, True)
        self.assertEqual(self.removed, [])
        self.files = [self.path]
        original = self.admin.root
        with patch.object(self.admin, 'root', side_effect=lambda *a, **k: b'/other/source.py\n' if a[0].endswith('/readlink') else original(*a, **k)):
            with self.assertRaisesRegex(ValueError, 'must be direct'): m.retire('delltower', self.jobs, True)
        self.assertEqual(self.removed, [])


if __name__ == '__main__': unittest.main()
