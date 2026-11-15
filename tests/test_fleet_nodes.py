import copy
import time
import unittest

from scripts import fleet_nodes as f
from scripts import windows_job as w
from scripts import program_launch as l
from tests.test_program_launch import catalog, probe


class FleetNodesTests(unittest.TestCase):
    def test_discovery_preserves_owners_and_only_adds_connect_only(self):
        c=catalog(); original=copy.deepcopy(c)
        hosts=[{'uid':'host:jetson-table','scope':'company','cli_probe':
                {'kind':'ssh-hop','alias':'delltower','target_alias':'jetson-table'}}]
        company={'hosts':[{'id':'ontable'},{'id':'air-vision'}]}
        out,added=f.discover(c,hosts,company)
        self.assertEqual(c,original)
        self.assertEqual(added,['jetson-table','ailab-air-vision'])
        self.assertEqual(out['nodes']['jetson-table']['adapter'],'connect-only')
        self.assertEqual(out['nodes']['ailab-air-vision']['uid'],'ailab:host:air-vision')
        self.assertEqual(out['nodes']['delltower'],c['nodes']['delltower'])
        self.assertEqual(out['programs'],c['programs'])

    def test_alias_collision_never_merges_different_uid(self):
        with self.assertRaisesRegex(ValueError,'collision'):
            f.discover(catalog(),[{'uid':'host:delltower','scope':'company'}],{'hosts':[]})

    def test_expired_or_future_observations_never_ready(self):
        row={'observed_at_epoch':100,'ttl_seconds':30,'adapter':'windows-job',
             'programs':['hash'],'observation_status':'OBSERVED'}
        self.assertEqual(f.summary(row,120)['dispatch_state'],'PROFILE_CONNECTED_REQUIRES_LIVE_ADMISSION')
        for now in (99,131):
            self.assertEqual(f.summary(row,now)['dispatch_state'],'OBSERVATION_UNAVAILABLE')

    def test_company_disable_and_no_owner_stay_visible_with_idle_gpu(self):
        row={'observed_at_epoch':100,'ttl_seconds':30,'adapter':'connect-only','programs':[],
             'observation_status':'OBSERVED','owner_policy':{'max_jobs':0},'gpu':{'utilization':0}}
        value=f.summary(row,110)
        self.assertEqual(value['dispatch_state'],'OWNER_EXECUTOR_NOT_CONNECTED')
        self.assertEqual(value['owner_compute_dispatch'],'DISABLED_BY_OWNER_POLICY')

    def test_personal_worker_auto_selection_and_busy_fallback(self):
        c=catalog(); node=copy.deepcopy(c['nodes']['dev-01'])
        node.update(uid='host:windows-metahumo',adapter='windows-job')
        c['nodes']['windows-metahumo']=node
        c['programs']['hash']['profiles']['windows-metahumo']=copy.deepcopy(c['programs']['hash']['profiles']['dev-01'])
        c['programs']['hash']['profiles']['windows-metahumo']['argv']=['C:\\python.exe','D:\\owner.py','--worker','sha256-stdin']
        pinner=lambda *a:'a'*64
        self.assertEqual(l.plan(c,'hash',probe=probe,pinner=pinner)['selected'],'windows-metahumo')
        def busy(n):
            if n['adapter']=='windows-job': raise ValueError('OWNER_BUSY')
            return probe(n)
        self.assertEqual(l.plan(c,'hash',probe=busy,pinner=pinner)['selected'],'dev-01')

    def test_windows_test_bundle_cannot_escape_work_directory(self):
        import json
        for name in ('../secret.py','C:/secret.py','/secret.py','a\\evil.py','a/../../evil.py'):
            with self.assertRaises(ValueError):
                w.bundle_files(json.dumps({'schema':'omc-python-test-bundle/1','files':{name:'pass'},'tests':['test_ok']}))
        valid={'schema':'omc-python-test-bundle/1','files':{'test_ok.py':'pass'},'tests':['test_ok']}
        self.assertEqual(w.bundle_files(json.dumps(valid)),valid)


if __name__=='__main__': unittest.main()
