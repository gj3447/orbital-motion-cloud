import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from scripts import cluster_job as job
from deploy.configure_cluster_owner import INSTALL


class ClusterMaintenanceTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name).resolve()
        for part in ('runs','packages','workspace'):(self.root/part).mkdir()
        self.policy={'root':str(self.root),'work_root':str(self.root/'workspace'),
                     'maintain_successful_ci':True}

    def completed(self,name,status='SUCCEEDED',payload=None,age=1200):
        data=payload or name.encode();digest=hashlib.sha256(data).hexdigest()
        archive=self.root/'packages'/(digest+'.tar');archive.write_bytes(data)
        os.utime(archive,(time.time()-age,)*2)
        directory=self.root/'runs'/name;directory.mkdir()
        work=Path(self.policy['work_root'])/name;work.mkdir(exist_ok=True)
        for part in ('source','tmp'):
            (work/part).mkdir();(work/part/'generated').write_text('reproducible')
        row={'key':name,'status':status,'task':'python','revision':'a'*40,
             'archive_sha256':digest,'finished_at_epoch':time.time()}
        (directory/'run.json').write_text(json.dumps(row))
        result={'schema':'hoh-cluster-shard/1','state':'success','group':'python',
                'repository':'gj3447/HOH','revision':'a'*40,'archiveSha256':digest,
                'steps':[{'name':'test','status':'passed','exitCode':0}]}
        (directory/'task-result.json').write_text(json.dumps(result))
        for part in ('request.json','stdout','stderr'):(directory/part).write_text('evidence')
        return directory,work,archive

    def test_removes_only_successful_scratch_and_keeps_evidence(self):
        directory,work,archive=self.completed('success')
        outside=self.root/'keep';outside.write_text('keep')
        (work/'source/link').symlink_to(outside)
        for name in ('failed','unknown','active'):
            self.completed(name,status={'failed':'FAILED','unknown':'START_INTENT','active':'RUNNING'}[name])
        answer=job.maintenance(self.policy)
        self.assertEqual(answer['cleaned'],['success'])
        self.assertFalse((work/'source').exists());self.assertTrue(archive.exists())
        self.assertEqual(outside.read_text(),'keep')
        self.assertEqual((directory/'stdout').read_text(),'evidence')
        self.assertTrue((self.root/'workspace/failed/source').is_dir())
        self.assertEqual(job.maintenance(self.policy)['cleaned'],[])

    def test_same_directory_layout_preserves_receipt_and_output(self):
        self.policy['work_root']=str(self.root/'runs')
        directory,work,_=self.completed('shared')
        job.maintenance(self.policy)
        self.assertTrue((directory/'run.json').is_file())
        self.assertTrue((directory/'task-result.json').is_file())
        self.assertFalse((work/'tmp').exists())

    def test_refuses_changed_archive_and_workspace_binding(self):
        _,work,archive=self.completed('changed');archive.write_text('corrupt')
        with self.assertRaisesRegex(ValueError,'archive'):job.maintenance(self.policy)
        self.assertTrue((work/'source').exists())
        archive.write_bytes(b'changed')
        (work/'tmp/generated').unlink();(work/'tmp').rmdir();(work/'tmp').symlink_to(self.root)
        with self.assertRaisesRegex(ValueError,'binding'):job.maintenance(self.policy)
        self.assertTrue((work/'source').exists())

    def test_missing_evidence_or_failed_task_is_preserved(self):
        directory,work,_=self.completed('unverified')
        value=json.loads((directory/'task-result.json').read_text());value['state']='failure'
        (directory/'task-result.json').write_text(json.dumps(value))
        self.assertEqual(job.maintenance(self.policy)['cleaned'],[])
        self.assertTrue((work/'source').exists())

    def test_package_collection_respects_references_and_staging_lease(self):
        _,_,old=self.completed('old')
        self.completed('one');self.completed('two')
        _,_,recent=self.completed('recent',age=0)
        self.completed('three');self.completed('four')
        _,_,protected=self.completed('with-failure',payload=b'shared')
        self.completed('failed',status='FAILED',payload=b'shared')
        orphan=self.root/'packages'/('b'*64+'.tar');orphan.write_text('staged but not submitted')
        result=job.maintenance(self.policy)
        self.assertIn(old.stem,result['packages_removed']);self.assertFalse(old.exists())
        self.assertTrue(recent.exists());self.assertTrue(protected.exists());self.assertTrue(orphan.exists())

    def failure(self,name,payload,finished):
        directory,work,archive=self.completed(name,status='FAILED',payload=payload)
        row=json.loads((directory/'run.json').read_text());row['finished_at_epoch']=finished
        (directory/'run.json').write_text(json.dumps(row))
        result=json.loads((directory/'task-result.json').read_text());result.update(state='failure',steps=[{'name':'test','status':'failed','exitCode':1}])
        (directory/'task-result.json').write_text(json.dumps(result))
        return directory,work,archive

    def test_failure_superseded_by_a_later_success_releases_scratch_and_input(self):
        now=time.time()
        directory,work,archive=self.failure('old-failure',b'failed-input',now-3600)
        later,_,_=self.completed('fixed',payload=b'fixed-input')
        self.completed('newer',payload=b'newer-input')
        answer=job.maintenance(self.policy)
        self.assertEqual(answer['superseded'],['old-failure'])
        self.assertFalse((work/'source').exists());self.assertFalse((work/'tmp').exists())
        for part in ('request.json','stdout','stderr','task-result.json'):self.assertTrue((directory/part).is_file())
        self.assertEqual(json.loads((directory/'run.json').read_text())['retired_as'],'SUPERSEDED_FAILURE')
        # Its input is collectable; the two newest successes keep theirs.
        self.assertIn(archive.stem,answer['packages_removed']);self.assertFalse(archive.exists())
        self.assertEqual(job.maintenance(self.policy)['superseded'],[])

    def test_failure_without_a_later_success_or_identity_is_kept(self):
        now=time.time()
        self.completed('earlier',payload=b'earlier-input')
        _,latest_work,_=self.failure('latest-failure',b'latest-failed',now+60)
        other,other_work,_=self.failure('other-group',b'other-failed',now-3600)
        result=json.loads((other/'task-result.json').read_text());result['group']='interface'
        (other/'task-result.json').write_text(json.dumps(result))
        missing,missing_work,_=self.failure('no-result',b'no-result',now-3600);(missing/'task-result.json').unlink()
        answer=job.maintenance(self.policy)
        self.assertEqual(answer['superseded'],[])
        for work in (latest_work,other_work,missing_work):self.assertTrue((work/'source').exists())

    def test_superseded_failure_needs_its_evidence(self):
        directory,work,_=self.failure('no-output',b'no-output',time.time()-3600)
        self.completed('fixed',payload=b'fixed-input');(directory/'stderr').unlink()
        with self.assertRaisesRegex(ValueError,'Failure evidence'):job.maintenance(self.policy)
        self.assertTrue((work/'source').exists())

    def test_chu_check_success_is_a_verified_ci_outcome(self):
        directory,work,_=self.completed('chu',payload=b'chu-input')
        row=json.loads((directory/'run.json').read_text());row['task']='chu-check';(directory/'run.json').write_text(json.dumps(row))
        result={'schema':'omc-chu-check/1','state':'success','group':'chu-check','repository':'gj3447/CHU_OS','revision':'a'*40,
                'archiveSha256':row['archive_sha256'],'steps':[{'name':'chu-check','status':'passed','exitCode':0}]}
        (directory/'task-result.json').write_text(json.dumps(result))
        self.assertEqual(job.maintenance(self.policy)['cleaned'],['chu'])
        self.assertFalse((work/'source').exists())

    def test_disabled_policy_has_no_effect(self):
        _,work,_=self.completed('disabled');self.policy['maintain_successful_ci']=False
        self.assertIsNone(job.maybe_maintain(self.policy));self.assertTrue((work/'source').exists())

    def test_retained_budget_is_visible_before_the_scheduler_selects_a_node(self):
        self.completed('retained',status='FAILED')
        self.policy.update(disk_reserve_bytes=0,max_run_bytes=1024,max_retained_bytes=1024)
        self.policy['policy_sha256']='a'*64
        (self.root/'storage-accounting.json').write_text(json.dumps({'bytes':100,
            'observed_at_epoch':time.time(),'policy_sha256':'a'*64}))
        observation=job.disk_admission(self.policy)
        self.assertIn('Retained owner storage budget',observation['admission_blockers'])

    def test_health_query_does_not_walk_a_slow_remote_filesystem(self):
        self.policy.update(disk_reserve_bytes=0,max_run_bytes=1024,max_retained_bytes=4096)
        with patch.object(job,'retained_bytes',side_effect=AssertionError('slow traversal')):
            self.assertIsNone(job.disk_admission(self.policy)['retained_bytes'])

    def test_missing_or_collected_memory_observation_is_not_zero(self):
        self.assertIsNone(job.kernel_memory_peak('sample',self.root))
        path=self.root/'sample.service';path.mkdir();(path/'memory.peak').write_text('123456')
        self.assertEqual(job.kernel_memory_peak('sample',self.root),123456)
        (path/'memory.peak').write_text('invalid')
        self.assertIsNone(job.kernel_memory_peak('sample',self.root))

    def test_existing_package_staging_renews_submission_lease(self):
        _,_,archive=self.completed('staged')
        self.policy.update(maintain_successful_ci=False,max_archive_bytes=1024,max_package_bytes=4096,disk_reserve_bytes=0)
        before=archive.stat().st_mtime
        result=job.stage(self.policy,archive.stem,io.BytesIO(b''))
        self.assertTrue(result['reused']);self.assertGreater(archive.stat().st_mtime,before)

    def test_completed_run_can_be_read_after_its_input_cache_is_retired(self):
        directory,_,archive=self.completed('replay')
        self.policy.update(maintain_successful_ci=False,tasks={'python':'python'},
                           policy_sha256='b'*64,python_sha256='c'*64,host_uid='host:inspect-eval-01',
                           max_memory_bytes=job.MIB*128,max_seconds=60)
        request={'key':'replay','task':'python','archive_sha256':archive.stem,'revision':'a'*40,
                 'memory_bytes':job.MIB*128,'timeout_seconds':60,'input_sha256':'d'*64,
                 'policy_sha256':'b'*64,'runner_sha256':job.sha(job.__file__)}
        value=json.loads((directory/'run.json').read_text());value['request_sha256']=job.digest(request)
        (directory/'run.json').write_text(json.dumps(value));archive.unlink()
        with patch.object(job.subprocess,'Popen') as execution:
            self.assertEqual(job.run(self.policy,request)['status'],'SUCCEEDED')
            execution.assert_not_called()

    def test_native_upgrade_rejects_policy_drift_and_active_work(self):
        policy={'root':str(self.root),'enabled':True,'host_uid':'host:inspect-eval-01'}
        config=self.root/'owner.json';config.write_text(json.dumps(policy));original=config.read_bytes()
        payload={'policy':policy,'files':{},'release':'fixture','expected_policy_sha256':'0'*64}
        refused=subprocess.run([sys.executable,'-c',INSTALL],input=json.dumps(payload),capture_output=True,text=True)
        self.assertNotEqual(refused.returncode,0);self.assertIn('policy changed',refused.stderr)
        self.assertEqual(config.read_bytes(),original)
        self.completed('active',status='RUNNING')
        payload['expected_policy_sha256']=hashlib.sha256(original).hexdigest()
        refused=subprocess.run([sys.executable,'-c',INSTALL],input=json.dumps(payload),capture_output=True,text=True)
        self.assertNotEqual(refused.returncode,0);self.assertIn('Unresolved run',refused.stderr)
        self.assertEqual(config.read_bytes(),original)


if __name__=='__main__':unittest.main()
