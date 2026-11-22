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
            for bad in ('relative/tmp','/var/lib/../tmp','/'):
                with self.subTest(root=bad),self.assertRaisesRegex(ValueError,'Temporary root'):job.config(self.policy(tmp,tmp_root=bad))


if __name__=='__main__':
    unittest.main()
