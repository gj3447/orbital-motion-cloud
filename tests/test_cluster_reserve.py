import contextlib
import hashlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from deploy.configure_cluster_reserve import INSTALL

GIB=1024**3


class ReserveInstallTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup);self.root=Path(self.temp.name)
        (self.root/'runs').mkdir()
        self.config=self.root/'owner.json'
        self.policy={'enabled':True,'authority':'Dimension Walker','host_uid':'host:inspect-eval-01','root':str(self.root),
                     'reserve_bytes':4*GIB,'max_memory_bytes':4*GIB,'tasks':{'acceptance':'acceptance'}}
        self.config.write_text(json.dumps(self.policy))
        self.request={'config':str(self.config),'host_uid':'host:inspect-eval-01',
                      'expected_policy':self.digest(),'reserve_bytes':3584*1024**2}

    def digest(self):
        return hashlib.sha256(self.config.read_bytes()).hexdigest()

    def install(self):
        env={};out=io.StringIO()
        try:
            with patch('sys.stdin',io.StringIO(json.dumps(self.request))),contextlib.redirect_stdout(out):exec(INSTALL,env)
        finally:
            if env.get('lock'):env['lock'].close()
        return json.loads(out.getvalue())

    def test_changes_only_the_reserve_and_keeps_a_restorable_copy(self):
        value=self.install();new=json.loads(self.config.read_text())
        self.assertEqual(value['changed_fields'],['reserve_bytes'])
        self.assertEqual(new['reserve_bytes'],3584*1024**2)
        self.assertEqual({k:v for k,v in new.items() if k!='reserve_bytes'},{k:v for k,v in self.policy.items() if k!='reserve_bytes'})
        self.assertEqual(json.loads(Path(value['backup']).read_text()),self.policy)

    def test_refuses_unsafe_or_foreign_changes(self):
        for change,error in [(lambda: self.request.update(reserve_bytes=1024**3),'Bounded reserve'),
                             (lambda: self.request.update(host_uid='host:windows-metahumo-wsl'),'Exact personal owner'),
                             (lambda: self.request.update(expected_policy='0'*64),'Policy changed')]:
            with self.subTest(error=error):
                self.setUp();before=self.config.read_bytes();change()
                with self.assertRaisesRegex(AssertionError,error):self.install()
                self.assertEqual(before,self.config.read_bytes())
        self.setUp();before=self.config.read_bytes()
        d=self.root/'runs'/'busy';d.mkdir();(d/'run.json').write_text(json.dumps({'status':'RUNNING'}))
        with self.assertRaisesRegex(AssertionError,'Active or uncertain'):self.install()
        self.assertEqual(json.loads(self.config.read_text())['reserve_bytes'],4*GIB)
        self.assertEqual(before,self.config.read_bytes())


if __name__=='__main__':
    unittest.main()
