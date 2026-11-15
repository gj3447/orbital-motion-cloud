import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch
from scripts import cluster_job as job,cluster_owner,program_launch as launch

GIB=1024**3


class ClusterStorageAdmissionTests(unittest.TestCase):
    def owner(self, observed):
        return {'observed_at_epoch': observed, 'active': 0, 'limits': {'max_parallel': 1, 'reserve_bytes': 4*GIB},
                'available_bytes': 11*GIB, 'room_bytes': 4*GIB, 'enforcement': 'SYSTEMD_CGROUP',
                'admission_blockers': [], 'host_uid': 'host:eval', 'policy_sha256': 'b'*64,
                'runner_sha256': 'c'*64, 'python_sha256': 'd'*64}

    def node(self):
        return {'uid': 'host:eval', 'policy_sha256': 'b'*64, 'runner_sha256': 'c'*64, 'python_sha256': 'd'*64}

    def test_current_and_past_observations_keep_the_strict_ttl(self):
        for observed in (100, 99):
            with self.subTest(observed=observed), patch.object(cluster_owner, 'query', return_value=self.owner(observed)), \
                    patch.object(cluster_owner.time, 'time', return_value=100), patch.object(cluster_owner.time, 'sleep') as sleep:
                self.assertEqual(cluster_owner.observation(self.node())['at'], observed)
                sleep.assert_not_called()

    def test_small_future_observation_waits_once_then_rechecks_original_timestamp(self):
        with patch.object(cluster_owner, 'query', return_value=self.owner(100.25)), \
                patch.object(cluster_owner.time, 'time', side_effect=[100, 100.25]), \
                patch.object(cluster_owner.time, 'sleep') as sleep:
            self.assertEqual(cluster_owner.observation(self.node())['at'], 100.25)
            sleep.assert_called_once_with(.25)

    def test_future_observation_remains_rejected_if_catchup_does_not_reach_original_timestamp(self):
        with patch.object(cluster_owner, 'query', return_value=self.owner(100.25)), \
                patch.object(cluster_owner.time, 'time', side_effect=[100, 100.249]), \
                patch.object(cluster_owner.time, 'sleep') as sleep:
            with self.assertRaisesRegex(ValueError, 'Cluster observation stale'):
                cluster_owner.observation(self.node())
            sleep.assert_called_once_with(.25)

    def test_far_future_and_expired_observations_are_rejected_without_relaxing_ttl(self):
        for observed in (101.001, 69.999):
            with self.subTest(observed=observed), patch.object(cluster_owner, 'query', return_value=self.owner(observed)), \
                    patch.object(cluster_owner.time, 'time', return_value=100), patch.object(cluster_owner.time, 'sleep') as sleep:
                with self.assertRaisesRegex(ValueError, 'Cluster observation stale'):
                    cluster_owner.observation(self.node())
                sleep.assert_not_called()

    def test_root_workspace_and_backing_volume_share_the_execution_threshold(self):
        policy={'root':'/root','work_root':'/work','backing_path':'/physical','disk_reserve_bytes':8*GIB,
                'max_run_bytes':2*GIB,'max_retained_bytes':16*GIB,'policy_sha256':'a'*64}
        spaces={'/root':200*GIB,'/work':100*GIB,'/physical':9*GIB}
        with patch.object(job.shutil,'disk_usage',side_effect=lambda p:SimpleNamespace(free=spaces[str(p)])):
            value=job.disk_admission(policy)
            self.assertEqual(value['admission_blockers'],['Backing volume disk reserve'])
            self.assertEqual(value['disk_required_bytes'],10*GIB)
            spaces['/physical']=10*GIB
            self.assertEqual(job.disk_admission(policy)['admission_blockers'],[])
            spaces['/root']=spaces['/work']=0
            self.assertEqual(job.disk_admission(policy)['admission_blockers'],['DISK_RESERVE','Workspace disk reserve'])

    def test_more_free_ram_does_not_select_a_disk_blocked_node(self):
        nodes={name:{'uid':'host:'+name,'adapter':'cluster-job','authority':'Dimension Walker',
                     'max_job_bytes':4*GIB,'reserve_bytes':4*GIB} for name in ['windows','eval']}
        program={'kind':'batch','memory_bytes':2*GIB,'profiles':{name:{'argv':['/bin/tool'],'cwd':'/work',
                 'executable_sha256':'a'*64} for name in nodes}}
        def query(node):
            name=node['uid'].split(':')[1]
            return {'observed_at_epoch':time.time(),'active':0,'limits':{'max_parallel':1,'reserve_bytes':4*GIB},
                    'available_bytes':(16 if name=='windows' else 11)*GIB,'room_bytes':4*GIB,'enforcement':'SYSTEMD_CGROUP',
                    'admission_blockers':['Backing volume disk reserve'] if name=='windows' else [],
                    'host_uid':node['uid'],'policy_sha256':'b'*64,'runner_sha256':'c'*64,'python_sha256':'d'*64}
        with patch.object(cluster_owner,'query',side_effect=query):
            value=launch.plan({'nodes':nodes,'programs':{'check':program}},'check',
                              probe=cluster_owner.observation,pinner=lambda *_:'a'*64)
        self.assertEqual(value['selected'],'eval')
        windows=next(row for row in value['candidates'] if row['node']=='windows')
        self.assertFalse(windows['eligible'])
        self.assertIn('Backing volume disk reserve',windows['reason'])


if __name__=='__main__':unittest.main()
