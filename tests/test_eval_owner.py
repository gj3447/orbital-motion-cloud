import importlib.util
from pathlib import Path
import unittest
from unittest.mock import patch

from scripts import cluster_owner

ROOT=Path(__file__).resolve().parents[1]
spec=importlib.util.spec_from_file_location('configure_eval_owner',ROOT/'deploy/configure_eval_owner.py')
installer=importlib.util.module_from_spec(spec);spec.loader.exec_module(installer)


class EvaluationOwnerTests(unittest.TestCase):
    def test_profile_preserves_vm_reserve_and_single_worker(self):
        p=installer.plan('registered-eval','/var/lib/selected-worker','hoh-ci',Path('worker.py'),'/node','/uv')
        self.assertEqual(p['host_uid'],'host:inspect-eval-01')
        self.assertEqual(p['max_parallel'],1)
        self.assertEqual(p['max_memory_bytes'],4*1024**3)
        self.assertEqual(p['reserve_bytes'],4*1024**3)
        self.assertEqual(p['disk_reserve_bytes'],20*1024**3)
        self.assertNotIn('backend',p['tasks'])

    def test_existing_secret_bearing_account_cannot_be_selected(self):
        with self.assertRaises(ValueError):
            installer.plan('eval','/var/lib/selected-worker','inspect',Path('worker.py'),'/node','/uv')

    def test_privileged_transport_is_only_for_the_enrolled_personal_vm(self):
        node={'authority':'Dimension Walker','uid':'host:inspect-eval-01','sudo':True,
              'python':'/python','runner':'/runner','config':'/config','ssh':['eval']}
        with patch('scripts.program_launch.remote',side_effect=lambda n,a:a):
            self.assertEqual(cluster_owner.command(node,'status')[:4],['sudo','-n','/python','/runner'])
            for uid in ['host:macbook','host:delltower']:
                with self.subTest(uid=uid),self.assertRaises(ValueError):
                    cluster_owner.command({**node,'uid':uid},'status')
            with self.assertRaises(ValueError):
                cluster_owner.command({**node,'authority':'METAHUMO'},'status')

    def test_other_existing_transports_are_unchanged(self):
        node={'python':'/python','runner':'/runner','config':'/config','ssh':['mac']}
        with patch('scripts.program_launch.remote',side_effect=lambda n,a:a):
            self.assertEqual(cluster_owner.command(node,'status'),['/python','/runner','--config','/config','status'])


if __name__=='__main__':unittest.main()
