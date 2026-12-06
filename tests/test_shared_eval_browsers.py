import os
from pathlib import Path
import tempfile
import unittest
from types import SimpleNamespace

from deploy import share_eval_browsers as browsers


class BrowserIdentityTests(unittest.TestCase):
    def test_equal_bytes_required_before_sharing(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);a=root/'a';b=root/'b';name='chromium-1234'
            for directory in (a/name,b/name):
                directory.mkdir(parents=True)
                (directory/'INSTALLATION_COMPLETE').touch()
                (directory/'chrome').write_bytes(b'one')
                (directory/'chrome').chmod(0o755)
            account=SimpleNamespace(pw_uid=os.getuid(),pw_gid=os.getgid())
            def inspect():return browsers.share([a,b],root/'store',name,account,False,1024)['status']
            self.assertEqual(inspect(),'MATCH')
            (b/name/'chrome').chmod(0o700)
            self.assertEqual(inspect(),'PERMISSIONS_DIFFER')
            (b/name/'chrome').write_bytes(b'two')
            self.assertEqual(inspect(),'DIFFERENT')
            (b/name/'chrome').unlink()
            (b/name/'chrome').symlink_to(a/name/'chrome')
            with self.assertRaisesRegex(ValueError,'Special file'):
                inspect()
