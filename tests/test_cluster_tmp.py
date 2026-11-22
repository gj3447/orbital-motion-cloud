import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest

from scripts import cluster_job as job


class TemporaryRootTests(unittest.TestCase):
    def test_tmpdir_moves_only_when_the_owner_names_a_root(self):
        p={'root':'/var/lib/owner','work_root':'/var/lib/owner/workspace/runs'}
        self.assertEqual(job.temporary_directory(p,'run-1'),Path('/var/lib/owner/workspace/runs/run-1/tmp'))
        self.assertEqual(job.temporary_directory(dict(p,tmp_root='/var/lib/omc-hoh-fasttmp'),'run-1'),Path('/var/lib/omc-hoh-fasttmp/run-1'))

    def policy(self, tmp, **extra):
        python=Path(sys.executable).resolve()
        p={'schema':'omc-cluster-owner/1','enabled':True,'authority':'Dimension Walker','host_uid':'host:inspect-eval-01',
           'root':str(tmp),'python':str(python),'python_sha256':hashlib.sha256(python.read_bytes()).hexdigest(),
           'max_memory_bytes':1024**3,'reserve_bytes':4*1024**3,'cpu_cores':2,'max_seconds':60,'max_parallel':1,**extra}
        path=Path(tmp)/'owner.json';path.write_text(json.dumps(p));return path

    def test_policy_accepts_an_absolute_root_and_refuses_others(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(job.config(self.policy(tmp,tmp_root='/var/lib/omc-hoh-fasttmp'))['tmp_root'],'/var/lib/omc-hoh-fasttmp')
            self.assertNotIn('tmp_root',job.config(self.policy(tmp)))
            for bad in ('relative/tmp','/var/lib/../tmp','/','/tmp'):
                with self.subTest(root=bad),self.assertRaisesRegex(ValueError,'Temporary root'):job.config(self.policy(tmp,tmp_root=bad))


    def test_private_tmp_is_only_accepted_for_the_dgx_unit(self):
        p={'host_uid':'host:dgx','tmp_root':'/tmp'}
        self.assertEqual(job.temporary_directory(p,'run-1'),Path('/tmp/run-1'))

    def test_task_workers_are_scoped_and_pinned(self):
        with tempfile.TemporaryDirectory() as tmp:
            tasks={'python':'python','chu-check':'chu-check'}
            good={'chu-check':{'path':'/var/lib/owner/runtime/chu/chu_ci_worker.py','sha256':'a'*64}}
            self.assertEqual(job.config(self.policy(tmp,tasks=tasks,task_workers=good))['task_workers'],good)
            for bad,error in [({'backend':good['chu-check']},'scope'),({'chu-check':{'path':'relative.py','sha256':'a'*64}},'binding'),
                              ({'chu-check':{'path':'/x.py','sha256':'short'}},'binding'),({'chu-check':{'path':'/x.py','sha256':'a'*64,'extra':1}},'binding')]:
                with self.subTest(error=error),self.assertRaisesRegex(ValueError,'Task worker '+error):
                    job.config(self.policy(tmp,tasks=tasks,task_workers=bad))

    def test_dgx_scope_names_the_approved_projects(self):
        self.assertEqual(job.DGX_CI_PROJECTS,('gj3447/HOH','gj3447/HOH-Engine','gj3447/CHU','gj3447/CHU_OS'))
        scope={'projects':list(job.DGX_CI_PROJECTS),'purpose':'FIXED_COMMIT_CI_ONLY','decision_ref':'urn:x'}
        job.validate_source_scope('METAHUMO','host:dgx',scope)
        # The earlier HOH-only decision stays valid; anything else is refused.
        job.validate_source_scope('METAHUMO','host:dgx',dict(scope,projects=['gj3447/HOH','gj3447/HOH-Engine']))
        for projects in (['gj3447/HOH','gj3447/CHU'],['gj3447/HOH','gj3447/HOH-Engine','gj3447/CHU','gj3447/CHU_OS','gj3447/OTHER']):
            with self.subTest(projects=projects),self.assertRaisesRegex(ValueError,'approved CI projects'):
                job.validate_source_scope('METAHUMO','host:dgx',dict(scope,projects=projects))

if __name__=='__main__':
    unittest.main()
