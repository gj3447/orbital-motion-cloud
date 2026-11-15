"""Verify native-only privileged deployment and pinned owner updates locally."""
import hashlib
import subprocess
import unittest
from unittest.mock import patch

from deploy.install_resource_native import Admin, IMAGE


class NativeInstallTests(unittest.TestCase):
    def admin(self):
        value = object.__new__(Admin)
        value.alias = 'delltower'; value.ssh = ['ssh', 'delltower']
        return value

    def test_admin_uses_fixed_native_utilities_and_confined_image(self):
        with patch('subprocess.run', return_value=subprocess.CompletedProcess([], 0, b'', b'')) as run:
            self.admin().root('/usr/bin/dd', 'of=/etc/omc/resource/policy.json', 'conv=excl', 'status=none', data=b'{}')
        argv = run.call_args.args[0]
        command = argv[-1]
        self.assertIn(IMAGE, command)
        self.assertIn('--cap-drop=ALL', command)
        self.assertIn('--network=none', command)
        self.assertIn('--memory=64m', command)
        self.assertNotIn('--privileged', command)
        self.assertNotIn('SYS_ADMIN', command)
        self.assertNotIn('python', command)
        self.assertEqual(run.call_args.kwargs['input'], b'{}')

    def test_owner_file_drift_and_wrong_expected_revision_never_overwrite(self):
        admin = self.admin()
        def root(*args, **kwargs):
            self.assertEqual(args[0], '/usr/bin/sha256sum')
            return (hashlib.sha256(b'owner-revoked').hexdigest() + '  /policy\n').encode()
        with patch.object(admin, 'root', side_effect=root) as calls:
            for expected in (None, b'previous-grant'):
                with self.assertRaisesRegex(ValueError, 'owner file differs'):
                    admin.file('/policy', b'new-grant', expected=expected)
            self.assertEqual(calls.call_count, 2)

    def test_identical_file_is_idempotent(self):
        admin = self.admin()
        with patch.object(admin, 'root', return_value=(hashlib.sha256(b'public').hexdigest() + '  /key\n').encode()) as calls:
            admin.file('/key', b'public')
            calls.assert_called_once_with('/usr/bin/sha256sum', '--', '/key', allowed=(0, 1))

    def test_staging_hash_mismatch_prevents_publication(self):
        admin = self.admin()
        def root(*args, **kwargs):
            if args[0] == '/usr/bin/sha256sum':
                return b'' if args[-1] == '/policy' else b'wrong  /staged\n'
            return b''
        with patch.object(admin, 'root', side_effect=root) as calls:
            with self.assertRaisesRegex(ValueError, 'Staged owner bytes differ'):
                admin.file('/policy', b'public')
            self.assertFalse(any(c.args[0] == '/usr/bin/mv' for c in calls.call_args_list))


if __name__ == '__main__': unittest.main()
