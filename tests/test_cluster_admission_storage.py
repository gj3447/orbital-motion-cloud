import json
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

    def test_legacy_owner_keeps_its_admission_and_exposes_unknown_request_accounting(self):
        node = {**self.node(), 'launch_disk_bytes': GIB}
        owner = self.owner(100)
        with patch.object(cluster_owner, 'query', return_value=owner), \
                patch.object(cluster_owner.time, 'time', return_value=100):
            preview = cluster_owner.observation(node)['retained_storage']
            self.assertEqual(preview['status'], 'NEEDS_OWNER_MEASUREMENT')
            self.assertIsNone(preview['requested_disk_bytes'])
            owner['admission_blockers'] = ['Retained owner storage budget']
            with self.assertRaisesRegex(ValueError, 'Retained owner storage budget') as blocked:
                cluster_owner.observation(node)
            self.assertEqual(blocked.exception.diagnostic['retained_storage']['status'], 'BLOCKED')

    def test_retained_storage_preflight_reports_fit_without_reservation(self):
        value = self.owner(100)
        value.update(disk_request_version=1, max_run_bytes=8*GIB, disk_capacity_bytes=8*GIB,
                     retained_bytes=3*GIB, retained_limit_bytes=10*GIB, reserved_disk_bytes=2*GIB,
                     retained_observation_age_seconds=2)
        node = {**self.node(), 'disk_request_version': 1, 'max_run_bytes': 8*GIB,
                'launch_disk_bytes': 4*GIB}
        with patch.object(cluster_owner, 'query', return_value=value), \
                patch.object(cluster_owner.time, 'time', return_value=100):
            observation = cluster_owner.observation(node)
        retained = observation['retained_storage']
        self.assertEqual(retained['status'], 'FITS')
        self.assertEqual(retained['available_bytes'], 5*GIB)
        self.assertEqual(retained['requested_disk_bytes'], 4*GIB)
        self.assertEqual(observation['reservation'], False)

    def test_retained_storage_known_shortfall_is_authoritative_but_stale_is_not(self):
        value = self.owner(100)
        value.update(disk_request_version=1, max_run_bytes=8*GIB, disk_capacity_bytes=8*GIB,
                     retained_bytes=5*GIB, retained_limit_bytes=10*GIB, reserved_disk_bytes=2*GIB,
                     retained_observation_age_seconds=2)
        node = {**self.node(), 'disk_request_version': 1, 'max_run_bytes': 8*GIB,
                'launch_disk_bytes': 4*GIB}
        with patch.object(cluster_owner, 'query', return_value=value), \
                patch.object(cluster_owner.time, 'time', return_value=100):
            with self.assertRaisesRegex(ValueError, 'Retained owner storage budget') as blocked:
                cluster_owner.observation(node)
        self.assertEqual(blocked.exception.diagnostic['retained_storage']['status'], 'BLOCKED')
        self.assertEqual(blocked.exception.diagnostic['retained_storage']['available_bytes'], 3*GIB)

        stale = {**value, 'retained_bytes': None, 'retained_observation_age_seconds': 301}
        with patch.object(cluster_owner, 'query', return_value=stale), \
                patch.object(cluster_owner.time, 'time', return_value=100):
            observation = cluster_owner.observation(node)
        self.assertEqual(observation['retained_storage']['status'], 'NEEDS_OWNER_MEASUREMENT')
        self.assertNotIn('available_bytes', observation['retained_storage'])
        malformed = {**value, 'retained_bytes': b'bad', 'retained_observation_age_seconds': float('nan')}
        with patch.object(cluster_owner, 'query', return_value=malformed), \
                patch.object(cluster_owner.time, 'time', return_value=100):
            observation = cluster_owner.observation(node)
        self.assertEqual(observation['retained_storage']['status'], 'NEEDS_OWNER_MEASUREMENT')
        json.dumps(observation, allow_nan=False)

    def test_launch_plan_keeps_retained_shortfall_as_owner_diagnostic(self):
        value = self.owner(time.time())
        value.update(disk_request_version=1, max_run_bytes=8*GIB, disk_capacity_bytes=8*GIB,
                     retained_bytes=5*GIB, retained_limit_bytes=10*GIB, reserved_disk_bytes=2*GIB,
                     retained_observation_age_seconds=2)
        node = {**self.node(), 'adapter': 'cluster-job', 'authority': 'Dimension Walker',
                'max_job_bytes': 4*GIB, 'reserve_bytes': 4*GIB, 'disk_request_version': 1,
                'max_run_bytes': 8*GIB}
        program = {'kind': 'batch', 'memory_bytes': 2*GIB, 'max_disk_bytes': 4*GIB,
                   'profiles': {'eval': {'argv': ['/usr/bin/python3', '/owner.py', '--task', 'check'],
                                         'cwd': '/state', 'executable_sha256': 'd'*64}}}
        with patch.object(cluster_owner, 'query', return_value=value):
            plan = launch.plan({'nodes': {'eval': node}, 'programs': {'check': program}}, 'check',
                               probe=cluster_owner.observation, pinner=lambda *_: 'd'*64)
        row = plan['candidates'][0]
        self.assertEqual(plan['status'], 'WAITING')
        self.assertEqual(row['reason'], 'Retained owner storage budget')
        self.assertEqual(row['owner_admission']['retained_storage']['status'], 'BLOCKED')

    def test_launch_plan_exposes_fitting_retained_preflight_on_candidate(self):
        value = self.owner(time.time())
        value.update(disk_request_version=1, max_run_bytes=8*GIB, disk_capacity_bytes=8*GIB,
                     retained_bytes=2*GIB, retained_limit_bytes=10*GIB, reserved_disk_bytes=2*GIB,
                     retained_observation_age_seconds=2)
        node = {**self.node(), 'adapter': 'cluster-job', 'authority': 'Dimension Walker',
                'max_job_bytes': 4*GIB, 'reserve_bytes': 4*GIB, 'disk_request_version': 1,
                'max_run_bytes': 8*GIB}
        program = {'kind': 'batch', 'memory_bytes': 2*GIB, 'max_disk_bytes': 4*GIB,
                   'profiles': {'eval': {'argv': ['/usr/bin/python3', '/owner.py', '--task', 'check'],
                                         'cwd': '/state', 'executable_sha256': 'd'*64}}}
        with patch.object(cluster_owner, 'query', return_value=value):
            plan = launch.plan({'nodes': {'eval': node}, 'programs': {'check': program}}, 'check',
                               probe=cluster_owner.observation, pinner=lambda *_: 'd'*64)
        retained = plan['candidates'][0]['observation']['retained_storage']
        self.assertEqual(plan['selected'], 'eval')
        self.assertEqual(retained['status'], 'FITS')
        self.assertEqual(retained['requested_disk_bytes'], 4*GIB)

    def test_preflight_uses_native_effective_disk_cap(self):
        value = self.owner(100)
        value.update(disk_request_version=1, max_run_bytes=8*GIB, disk_capacity_bytes=8*GIB,
                     retained_bytes=0, retained_limit_bytes=10*GIB, reserved_disk_bytes=2*GIB,
                     retained_observation_age_seconds=2)
        node = {**self.node(), 'disk_request_version': 1, 'max_run_bytes': 8*GIB,
                'launch_disk_bytes': 12*GIB}
        with patch.object(cluster_owner.time, 'time', return_value=100):
            retained = cluster_owner.retained_storage_preflight(value, node)
        self.assertEqual(retained['status'], 'FITS')
        self.assertEqual(retained['requested_disk_bytes'], 8*GIB)


if __name__=='__main__':unittest.main()
