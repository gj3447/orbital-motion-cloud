import contextlib
import hashlib
import io
import json
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import patch

from deploy.configure_cluster_storage import INSTALL


class StoragePolicyTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name);(self.root/'runs').mkdir()
        self.path=self.root/'owner.json'
        self.policy={'enabled':True,'authority':'Dimension Walker','host_uid':'host:windows-metahumo-wsl',
                     'root':str(self.root),'work_root':str(self.root),'backing_path':str(self.root),
                     'max_retained_bytes':16*1024**3,'max_package_bytes':2*1024**3,'max_run_bytes':2*1024**3,'disk_reserve_bytes':8*1024**3,
                     'max_memory_bytes':4*1024**3,'cpu_cores':4,'worker':'existing-feedback-dispatcher',
                     'tasks':{'acceptance':'acceptance','feedback-browser':'feedback-browser'}}
        self.path.write_text(json.dumps(self.policy));self.before=self.path.read_bytes()
        self.request={'config':str(self.path),'host_uid':self.policy['host_uid'],
                      'expected_policy':hashlib.sha256(self.before).hexdigest(),'retained_bytes':24*1024**3}

    def execute(self,free=200*1024**3):
        output=io.StringIO()
        with patch('sys.stdin',io.StringIO(json.dumps(self.request))),contextlib.redirect_stdout(output),patch('shutil.disk_usage',return_value=SimpleNamespace(free=free)):
            exec(INSTALL,{})
        return json.loads(output.getvalue())

    def test_changes_only_retention_and_preserves_existing_workers_and_caps(self):
        result=self.execute();after=json.loads(self.path.read_text())
        self.assertEqual(after,{**self.policy,'max_retained_bytes':24*1024**3})
        self.assertEqual(result['changed_fields'],['max_retained_bytes'])
        self.assertEqual(next(self.root.glob('owner.before-storage-*.json')).read_bytes(),self.before)

    def test_rejects_insufficient_real_backing_space(self):
        with self.assertRaisesRegex(AssertionError,'physical'):self.execute(free=10*1024**3)
        self.assertEqual(self.path.read_bytes(),self.before)

    def test_package_budget_keeps_retention_runtime_and_workers_unchanged(self):
        self.request['retained_bytes']=None;self.request['package_bytes']=3*1024**3
        result=self.execute();after=json.loads(self.path.read_text())
        self.assertEqual(after,{**self.policy,'max_package_bytes':3*1024**3})
        self.assertEqual(result['changed_fields'],['max_package_bytes'])

    def test_rejects_active_unknown_and_stale_owner(self):
        run=self.root/'runs/job';run.mkdir();record=run/'run.json'
        for status in ['RUNNING','UNKNOWN']:
            record.write_text(json.dumps({'status':status}))
            with self.assertRaisesRegex(AssertionError,'uncertain'):self.execute()
            self.assertEqual(self.path.read_bytes(),self.before)
        record.unlink();self.request['expected_policy']='0'*64
        with self.assertRaisesRegex(AssertionError,'Policy'):self.execute()


if __name__=='__main__':unittest.main()
