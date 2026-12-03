import base64
import contextlib
import copy
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch
from deploy.bind_cluster_storage import INSTALL
from scripts import cluster_job as job


class StorageTransitionTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        for d in ('runs','cache','packages','runtime'):(self.root/d).mkdir()
        self.old=self.root/'old.py';self.old.write_text('# old runner\n')
        self.worker=self.root/'worker.py';self.worker.write_text('# preserved worker\n')
        self.policy={'enabled':True,'authority':'Dimension Walker','host_uid':'host:inspect-eval-01',
            'root':str(self.root),'runner':str(self.old),'worker':str(self.worker),'worker_sha256':job.sha(self.worker),
            'max_memory_bytes':1024**3,'tasks':{'preserve':'preserve'}}
        self.config=self.root/'owner.json';self.config.write_text(json.dumps(self.policy));self.before=self.config.read_bytes()
        source=Path(job.__file__).read_bytes()
        self.mount={'target':'/','source':'/dev/test','fstype':'ext4','uuid':'expected','fsroot':'/'}
        self.identity={'target':'/','fstype':'ext4','fsroot':'/','kind':'FILESYSTEM_UUID','value':'expected'}
        self.binding={'schema':'omc-storage-binding/1','volumes':{k:{'path':v,'identity':self.identity,'min_free_inodes':1}
                     for k,v in job.storage_paths(self.policy).items()}}
        self.request={'operation_id':'same','config':str(self.config),'host_uid':self.policy['host_uid'],
            'expected_policy':hashlib.sha256(self.before).hexdigest(),'expected_runner':job.sha(self.old),
            'runner':base64.b64encode(source).decode(),'runner_sha256':hashlib.sha256(source).hexdigest(),
            'storage_binding':self.binding}

    def execute(self):
        output=io.StringIO()
        with patch('sys.stdin',io.StringIO(json.dumps(self.request))),contextlib.redirect_stdout(output),\
             patch.object(job.sys,'platform','linux'),\
             patch('subprocess.run',return_value=subprocess.CompletedProcess([],0,json.dumps({'filesystems':[self.mount]}),'')):
            try:exec(INSTALL,{})
            except SystemExit as e:self.assertEqual(e.code,0)
        return json.loads(output.getvalue())

    def test_same_operation_replays_and_only_adds_binding_and_runner(self):
        one=self.execute();two=self.execute();self.assertEqual(one,two)
        after=json.loads(self.config.read_text())
        self.assertEqual({k:v for k,v in after.items() if k not in ('runner','storage_binding')},
                         {k:v for k,v in self.policy.items() if k!='runner'})
        self.assertEqual(one['policy_sha256'],job.sha(self.config))

    def test_remote_policy_commit_with_lost_response_resumes_from_prepared_intent(self):
        replace=os.replace
        def crash(source,target):
            replace(source,target)
            if Path(target)==self.config:raise OSError('Injected loss after policy publication')
        with patch('os.replace',side_effect=crash):
            with self.assertRaisesRegex(OSError,'Injected loss'):self.execute()
        record=self.root/'owner-transition.same.json'
        self.assertEqual(json.loads(record.read_text())['phase'],'PREPARED')
        result=self.execute();self.assertEqual(result['policy_sha256'],job.sha(self.config))
        self.assertEqual(json.loads(record.read_text())['phase'],'COMMITTED')

    def test_operation_identity_cannot_be_reused_for_new_intent(self):
        self.execute();before=self.config.read_bytes()
        self.request['storage_binding']=copy.deepcopy(self.binding)
        self.request['storage_binding']['volumes']['root']['min_free_inodes']=2
        with self.assertRaisesRegex(AssertionError,'intent changed'):self.execute()
        self.assertEqual(self.config.read_bytes(),before)

    def test_idle_then_busy_race_is_rejected_under_owner_lock(self):
        run=self.root/'runs/busy';run.mkdir();(run/'run.json').write_text(json.dumps({'status':'RUNNING'}))
        with self.assertRaisesRegex(AssertionError,'unsettled'):self.execute()
        self.assertEqual(self.config.read_bytes(),self.before)

    def test_mount_replacement_between_plan_and_apply_refuses_before_policy_write(self):
        self.mount['uuid']='wrong'
        with self.assertRaisesRegex(AssertionError,'volume binding changed'):self.execute()
        self.assertEqual(self.config.read_bytes(),self.before)

    def test_committed_operation_readback_rejects_changed_worker(self):
        self.execute();self.worker.write_text('# foreign worker\n')
        with self.assertRaisesRegex(AssertionError,'code changed'):self.execute()


if __name__=='__main__':unittest.main()
