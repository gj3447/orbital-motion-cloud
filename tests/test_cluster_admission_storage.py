from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import sys
import tempfile
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch
from scripts import cluster_job as job,cluster_owner,program_launch as launch

GIB=1024**3


class ClusterStorageAdmissionTests(unittest.TestCase):
    def test_guarded_submit_rechecks_the_ledger_inside_the_owner_lock(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            (root / 'runs').mkdir()
            config = {'root': str(root), 'policy_sha256': 'a' * 64, 'tasks': {'check': 'fixture'},
                      'max_memory_bytes': GIB, 'max_seconds': 60}
            request = {'key': 'guarded', 'task': 'check', 'policy_sha256': config['policy_sha256'],
                       'runner_sha256': job.sha(job.__file__), 'input_sha256': 'c' * 64,
                       'archive_sha256': 'd' * 64, 'revision': 'e' * 40, 'timeout_seconds': 1,
                       'memory_bytes': GIB, 'rollout_scope_sha256': 'f' * 64}
            with patch.object(job, 'require_storage'), patch.object(job, 'maybe_maintain'), \
                    patch.object(job, 'rollout_scope', side_effect=['f' * 64, '0' * 64]):
                with self.assertRaisesRegex(ValueError, 'ledger or admission limits changed'):
                    job.run(config, request)
            self.assertFalse((root / 'runs' / 'guarded').exists())

    def test_rollout_scope_separates_storage_placement_and_binding_on_one_ledger(self):
        config = {'root': '/owner', 'storage_binding': {'schema': 'omc-storage-binding/1', 'volumes': {}}}
        ledger = 'a' * 64
        scope = job.rollout_scope(config, ledger)
        for delta in ({'work_root': '/other/work'}, {'cache_root': '/other/cache'}, {'backing_path': '/other/backing'},
                      {'tmp_root': '/other/tmp'}, {'storage_binding': None}):
            with self.subTest(delta=delta):
                self.assertNotEqual(job.rollout_scope({**config, **delta}, ledger), scope)

    def test_launch_cli_refresh_is_read_back_from_the_native_status(self):
        # Run the native CLI in a temporary owner directory. Only the SSH hop is local.
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            (root / 'runs').mkdir()
            (root / 'payload').write_bytes(b'x' * 4096)
            runner, python = Path(job.__file__).resolve(), Path(sys.executable).resolve()
            policy = {'schema': 'omc-cluster-owner/1', 'enabled': True, 'authority': 'Dimension Walker',
                      'host_uid': 'host:inspect-eval-01', 'root': str(root), 'python': str(python),
                      'python_sha256': job.sha(python), 'max_memory_bytes': GIB, 'reserve_bytes': 2*GIB,
                      'cpu_cores': 1, 'max_seconds': 60, 'max_parallel': 1, 'max_run_bytes': GIB,
                      'max_retained_bytes': 4*GIB, 'disk_reserve_bytes': 0, 'aggregate_memory_bytes': GIB}
            config = root / 'owner.json'
            config.write_text(json.dumps(policy))
            configured = job.config(config)
            self.assertEqual(job.status(configured)['ledger_scope_sha256'], job.ledger_scope(configured))
            node = {'uid': policy['host_uid'], 'adapter': 'cluster-job', 'authority': policy['authority'],
                    'runner': str(runner), 'python': str(python), 'config': str(config),
                    'state_root': str(root), 'policy_sha256': job.sha(config), 'runner_sha256': job.sha(runner),
                    'python_sha256': policy['python_sha256'], 'source_ref': 'test:owner', 'ssh': ['fixture'],
                    'reserve_bytes': 2*GIB, 'max_job_bytes': GIB, 'disk_request_version': 1, 'max_run_bytes': GIB}
            catalog = root / 'catalog.json'
            catalog.write_text(json.dumps({'schema': 'omc-program-catalog/1', 'authority': 'OWNER_LOCAL_CONFIGURATION',
                                          'nodes': {'fixture': node}, 'programs': {}, 'source_refs': ['test:owner']}))
            output = io.StringIO()
            with patch.object(launch, 'remote', side_effect=lambda _, argv: argv):
                with redirect_stdout(output):
                    code = launch.main(['--catalog', str(catalog), 'refresh-retained', '--node', 'fixture'])
                result = json.loads(output.getvalue())
                self.assertEqual(code, 0, result)
                self.assertEqual(result['source'], 'OWNER_SCAN')
                observed = cluster_owner.query(node)
                preflight = cluster_owner.retained_storage_preflight(observed, node)
            self.assertEqual(preflight['status'], 'FITS')
            self.assertEqual(preflight['retained_bytes'], result['retained_bytes'])
            self.assertGreaterEqual(preflight['retained_bytes'], 4096)
            self.assertEqual(list((root / 'runs').iterdir()), [])

    def test_ledger_scope_rejects_same_path_after_native_ledger_replacement(self):
        with tempfile.TemporaryDirectory() as folder:
            parent = Path(folder).resolve()
            root = parent / 'owner'
            root.mkdir(); (root / 'runs').mkdir()
            policy = {'root': str(root), 'host_uid': 'host:inspect-eval-01',
                      'max_parallel': 1, 'aggregate_memory_bytes': 4*GIB,
                      'reserve_bytes': 2*GIB, 'max_retained_bytes': 8*GIB,
                      'disk_reserve_bytes': GIB, 'max_run_bytes': 2*GIB}
            original = job.ledger_scope(policy)
            moved = parent / 'owner-retired'
            root.rename(moved)
            root.mkdir(); (root / 'runs').mkdir()
            replacement = job.ledger_scope(policy)
            self.assertNotEqual(original, replacement)

    def test_ledger_scope_changes_when_shared_admission_cap_changes(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            (root / 'runs').mkdir()
            policy = {'root': str(root), 'host_uid': 'host:inspect-eval-01',
                      'max_parallel': 1, 'aggregate_memory_bytes': 4*GIB,
                      'reserve_bytes': 2*GIB, 'max_retained_bytes': 8*GIB,
                      'disk_reserve_bytes': GIB, 'max_run_bytes': 2*GIB}
            original = job.ledger_scope(policy)
            policy['aggregate_memory_bytes'] = 8*GIB
            self.assertNotEqual(original, job.ledger_scope(policy))

    def test_status_keeps_legacy_owner_without_a_runs_namespace_compatible(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            policy = {'root': str(root), 'work_root': str(root), 'host_uid': 'host:inspect-eval-01',
                      'policy_sha256': 'a'*64, 'python_sha256': 'b'*64,
                      'max_memory_bytes': 128*1024**2, 'aggregate_memory_bytes': 128*1024**2,
                      'reserve_bytes': 0, 'max_seconds': 30, 'max_parallel': 1, 'cpu_cores': 1,
                      'max_run_bytes': 16*1024**2, 'max_retained_bytes': 64*1024**2,
                      'disk_reserve_bytes': 0}
            value = job.status(policy)
            self.assertNotIn('ledger_scope_schema', value)
            self.assertNotIn('ledger_scope_sha256', value)

    def test_refresh_negotiates_before_sending_a_guarded_measurement(self):
        node, observed = self.node(), self.owner(100)
        for version in (None, True, 2):
            with self.subTest(version=version), patch.object(cluster_owner, 'query', return_value={
                    **observed, 'retained_refresh_version': version}) as query:
                self.assertEqual(cluster_owner.refresh_retained(node)['reason'], 'OWNER_REFRESH_UNSUPPORTED')
                query.assert_called_once_with(node)
        result = {'schema': 'omc-retained-refresh/1', 'status': 'REFRESHED', 'source': 'OWNER_SCAN',
                  'retained_bytes': 512}
        with patch.object(cluster_owner, 'query', side_effect=[{**observed, 'retained_refresh_version': 1}, result]) as query:
            self.assertEqual(cluster_owner.refresh_retained(node), result)
            expected = {key: observed[key] for key in ('host_uid', 'policy_sha256', 'runner_sha256', 'python_sha256')}
            query.assert_called_with(node, 'refresh-retained', guard=expected)

    def test_plan_points_stale_sample_to_the_registered_refresh_capability(self):
        owner = {**self.owner(100), 'retained_refresh_version': 1, 'disk_request_version': 1,
                 'max_run_bytes': GIB, 'retained_bytes': None}
        with patch.object(cluster_owner.time, 'time', return_value=100):
            preview = cluster_owner.retained_storage_preflight(owner, {'max_run_bytes': GIB})
        self.assertEqual(preview['status'], 'NEEDS_OWNER_MEASUREMENT')
        self.assertEqual(preview['next_action'], 'REFRESH_RETAINED')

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
        self.assertEqual(plan['admission_preview'], {
            'status': 'PREVIEW_FITS', 'scope': 'OWNER_RETAINED_STORAGE',
            'next_action': 'OWNER_ADMISSION_RECHECK'})

    def test_launch_plan_keeps_route_ready_but_labels_unknown_retained_admission(self):
        value = self.owner(time.time())
        value.update(disk_request_version=1, max_run_bytes=8*GIB, disk_capacity_bytes=8*GIB,
                     retained_bytes=None, retained_observation_age_seconds=301)
        node = {**self.node(), 'adapter': 'cluster-job', 'authority': 'Dimension Walker',
                'max_job_bytes': 4*GIB, 'reserve_bytes': 4*GIB, 'disk_request_version': 1,
                'max_run_bytes': 8*GIB}
        program = {'kind': 'batch', 'memory_bytes': 2*GIB, 'max_disk_bytes': 4*GIB,
                   'profiles': {'eval': {'argv': ['/usr/bin/python3', '/owner.py', '--task', 'check'],
                                         'cwd': '/state', 'executable_sha256': 'd'*64}}}
        with patch.object(cluster_owner, 'query', return_value=value):
            plan = launch.plan({'nodes': {'eval': node}, 'programs': {'check': program}}, 'check',
                               probe=cluster_owner.observation, pinner=lambda *_: 'd'*64)
        self.assertEqual((plan['status'], plan['selected'], plan['reservation_created']),
                         ('READY', 'eval', False))
        self.assertEqual(plan['admission_preview'], {
            'status': 'RECHECK_REQUIRED', 'scope': 'OWNER_RETAINED_STORAGE',
            'reason': 'NEEDS_OWNER_MEASUREMENT', 'next_action': 'OWNER_ADMISSION_RECHECK'})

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
