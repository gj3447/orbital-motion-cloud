import copy
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

from scripts import cluster_job, cluster_owner, launch_pool, program_launch as launch, windows_job, windows_owner
from tests.test_program_launch import catalog, probe


def plan(c, name='hash', memory=None, on=None, prefer='auto'):
    return launch.plan(c, name, memory, on, prefer, probe=probe, pinner=lambda *_: 'a'*64)


class PoolAdmissionTests(unittest.TestCase):
    def test_backup_wait_never_reuses_prior_reclaimed_bytes_or_a_continue_action(self):
        policy=self.root/'journal.json'
        policy.write_text(json.dumps({'schema':'omc-journal-archive/1','pool_uuid':'fixture-pool'}))
        policy.chmod(0o600)
        launch_pool.register_journal_owner(self.binding,policy,True)
        for phase,expected in [('WAIT_FOR_BACKUP','WAIT_FOR_BACKUP'),('SOURCE_UNAVAILABLE','INSPECT_SECONDARY_OWNER')]:
            last={'status':phase,'confirmed_retired_bytes_this_tick':0}
            if phase=='WAIT_FOR_BACKUP':last['backup_waits']={'307':{'status':phase}}
            (self.root/'state.json').write_text(json.dumps({'last':last,'last_effect':{'source_allocated_bytes_retired':1024}}))
            self.sample(data_percent=90)
            with patch.object(launch_pool,'archive_observation',return_value={'status':'NO_ELIGIBLE_DATA'}):
                c=copy.deepcopy(self.catalog)
                c['nodes']['pve']={'observed_pool':self.binding,'archive_watch_policy':'watch'}
                pool=launch_pool.status(c)['pools']['fixture-pool']
            self.assertEqual(pool['next_action'],expected)
            self.assertEqual(pool['secondary_journal_owner']['last_round_source_bytes'],0)
            self.assertEqual(pool['secondary_journal_owner']['last_effect_source_bytes'],1024)

    def test_pending_transfer_and_backup_wait_are_scoped_to_their_guests(self):
        policy=self.root/'journal.json'
        policy.write_text(json.dumps({'schema':'omc-journal-archive/1','pool_uuid':'fixture-pool'}))
        policy.chmod(0o600)
        launch_pool.register_journal_owner(self.binding,policy,True)
        self.sample(data_percent=90)
        c=copy.deepcopy(self.catalog)
        c['nodes']['pve']={'observed_pool':self.binding,'archive_watch_policy':'watch'}
        waits={'307':{'status':'WAIT_FOR_BACKUP'}}
        for guest,last_status,action in (
            (100,'WAIT_FOR_BACKUP','RECONCILE_SAME_SECONDARY_ARCHIVE_OPERATION'),
            (307,'WAIT_FOR_BACKUP','WAIT_FOR_BACKUP'),
            (100,'WAITING_HOST_HEADROOM','WAIT_FOR_HOST_IO_OR_MEMORY_HEADROOM'),
            (100,'SOURCE_UNAVAILABLE','RECONCILE_SAME_SECONDARY_ARCHIVE_OPERATION'),
            (307,'SOURCE_UNAVAILABLE','INSPECT_SECONDARY_OWNER'),
        ):
            with self.subTest(guest=guest,last_status=last_status):
                last={'status':last_status,'backup_waits':waits} if last_status!='SOURCE_UNAVAILABLE' else {
                    'status':last_status,'unavailable_sources':{'307':'missing'}}
                state={'intent':{'guest':guest,'file':{'kind':'hoh-release-input'}},'last':last}
                (self.root/'state.json').write_text(json.dumps(state))
                with patch.object(launch_pool,'archive_observation',return_value={'status':'NO_ELIGIBLE_DATA'}):
                    pool=launch_pool.status(c)['pools']['fixture-pool']
                self.assertEqual(pool['next_action'],action)
                owner=pool['secondary_journal_owner']
                self.assertEqual((owner['pending_guest'],owner['pending_kind']),(guest,'hoh-release-input'))
                if 'backup_waits' in last:self.assertEqual(owner['backup_waits'],waits)
                state['last']['finished_at']=10
                state['intent']['selected_at']=11
                (self.root/'state.json').write_text(json.dumps(state))
                self.assertEqual(launch_pool.journal_owner(self.binding,policy)[1]['status'],'INTENT_PENDING')

    def test_secondary_owner_is_observation_only_and_bound_to_the_registered_policy(self):
        policy=self.root/'journal-policy.json'
        policy.write_text(json.dumps({'schema':'omc-journal-archive/1','pool_uuid':'fixture-pool'}))
        policy.chmod(0o600)
        registered=launch_pool.register_journal_owner(self.binding,policy,True)
        self.assertEqual(registered['owner']['status'],'AWAITING_FIRST_SAMPLE')
        (self.root/'state.json').write_text(json.dumps({'intent':{'guest':307},'held_files':{}}))
        view=launch_pool.status(self.catalog)['pools']['fixture-pool']
        self.assertEqual(view['secondary_journal_owner']['status'],'INTENT_PENDING')
        self.assertEqual(view['available_growth_bytes'],launch_pool.preview(self.binding,0)['available_growth_bytes'])
        policy.write_text(json.dumps({'schema':'omc-journal-archive/1','pool_uuid':'somewhere-else'}))
        self.assertEqual(launch_pool.status(self.catalog)['pools']['fixture-pool']['secondary_journal_owner']['status'],'UNAVAILABLE')

    def test_background_burst_is_charged_once_under_the_shared_reservation_lock(self):
        self.sample(data_percent=75)
        before = launch_pool.preview(self.binding, 0)
        policy={'unmanaged_bytes':2*launch.GIB,'window_seconds':60,'response_seconds':90,'source':'fixture-unmanaged-writer'}
        launch_pool.set_background(self.binding,policy,False)
        self.assertEqual(launch_pool.preview(self.binding,0),before)
        launch_pool.set_background(self.binding,policy,True)
        left=before['available_growth_bytes']-3*launch.GIB
        self.assertGreater(left,0)
        calls=[]
        self.assertIsNone(launch_pool.admit(self.binding,left,calls.append)['reason'])
        self.assertEqual(launch_pool.admit(self.binding,1,calls.append)['reason'],'POOL_DISK_HEADROOM')
        state=launch_pool.preview(self.binding,0)
        self.assertEqual((state['committed_bytes'],state['background_reserve_bytes'],state['reclaim_to_ceiling_bytes']),
                         (left,3*launch.GIB,0))
        with self.assertRaises(ValueError):
            launch_pool.set_background(self.binding,{**policy,'response_seconds':30},True)
        self.at+=0.1
        self.sample(data_percent=95,metadata_percent=95)
        self.assertEqual(launch_pool.status(self.catalog)['pools']['fixture-pool']['next_action'],'INSPECT_POOL_METADATA')

    def test_archive_snapshot_gap_never_becomes_free_space(self):
        now=time.time()
        self.sample(data_percent=90)
        policy=self.root/'watch.json'
        policy.write_text(json.dumps({'schema':'hoh/storage-watch@1','pool_uuid':'fixture-pool',
                                      'pool_observation':self.binding['observation']}))
        self.catalog['nodes']['owner']={'adapter':'connect-only','observed_pool':self.binding,'archive_watch_policy':str(policy)}
        state={'status':'COMPLETE','observed_at_epoch':now-30,'started_at_epoch':now-29,'finished_at_epoch':now-15,
               'effective_pool_thresholds':{'pool_uuid':'fixture-pool'},'input_fingerprint':{'candidate_allocated_bytes':5*launch.GIB},
               'last_result':{'id':'f'*32,'phase':'COMPLETE','source_allocated_bytes_retired':2*launch.GIB}}
        def report():
            (self.root/'watch-state.json').write_text(json.dumps(state))
            return launch_pool.status(self.catalog)['pools']['fixture-pool']
        row=report()
        owner=row['archive_owners']['owner']
        self.assertEqual(owner['remaining_snapshot_allocated_bytes'],3*launch.GIB)
        self.assertEqual(owner['gap_if_snapshot_fully_reclaimed_bytes'],row['reclaim_to_ceiling_bytes']-3*launch.GIB)
        self.assertEqual((row['available_growth_bytes'],row['next_action']), (0, owner['capacity_action']))
        state.update(status='RUNNING',operation_id='a'*32)
        self.assertNotIn('capacity_action',report()['archive_owners']['owner'])
        state.update(status='NO_ELIGIBLE_DATA',operation_id=None)
        self.assertEqual(report()['next_action'],'NO_ELIGIBLE_ARCHIVE_DATA_FIND_ADDITIONAL_CAPACITY')
        state.update(status='COMPLETE',finished_at_epoch=now)
        self.assertNotIn('gap_if_snapshot_fully_reclaimed_bytes',report()['archive_owners']['owner'])
        state['observed_at_epoch']=now-3600
        self.assertEqual(report()['archive_owners']['owner']['status'],'STALE')

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.binding = dict(pool_uuid='fixture-pool', observation=str(self.root/'sample'),
                            ledger_directory=str(self.root/'claims'), data_ceiling_percent=80,
                            metadata_ceiling_percent=90, max_age_seconds=60)
        self.at = time.time() - 1
        self.sample()
        launch_pool.initialize(self.binding)
        self.catalog = catalog()
        program = self.catalog['programs']['hash']
        program['max_disk_bytes'] = 6*launch.GIB
        for i, name in enumerate(('tenant-one','tenant-two','other-disk')):
            node = copy.deepcopy(self.catalog['nodes']['dev-01'])
            node['uid'] = 'host:tenant-' + str(i)
            if name != 'other-disk':
                node['physical_pool'] = self.binding
            self.catalog['nodes'][name] = node
            program['profiles'][name] = dict(program['profiles']['dev-01'])
        for name in ['dev-01','dtd','delltower']:
            del program['profiles'][name]
            del self.catalog['nodes'][name]
        launch.validate(self.catalog)

    def sample(self, **changes):
        value = dict(schema='storage-pool-observation/v1', pool_uuid='fixture-pool',
                     epoch=self.at, size_bytes=100*launch.GIB, data_percent=70,
                     metadata_percent=5)
        launch.atomic(Path(self.binding['observation']), {**value, **changes})

    def test_full_shared_pool_selects_independent_destination(self):
        self.sample(data_percent=79)
        result = plan(self.catalog, prefer='tenant-one')
        self.assertEqual(result['selected'], 'other-disk')
        for row in result['candidates']:
            if row['node'] == 'other-disk':
                continue
            self.assertEqual(row['reason'], 'POOL_DISK_HEADROOM')
        self.assertEqual(launch_pool.read_claims(self.binding)['claims'], {})
        self.sample(data_percent=86)
        health = launch_pool.status(self.catalog)
        self.assertEqual(health['status'], 'DEGRADED')
        self.assertGreater(health['pools']['fixture-pool']['reclaim_to_ceiling_bytes'], 5*launch.GIB)

    def test_rebalancer_joins_live_budget_without_resetting_sample_or_making_claims(self):
        import subprocess
        import sys
        root = Path(__file__).resolve().parents[1]
        observations = {'observer': {'host_uid': 'observer', 'cpu': {'available_millicores': 900}}}
        inputs = {'catalog': self.catalog, 'registry': {'disk_pools': {'fixture-pool': 'observer'}},
                  'observations': observations}
        cli = [sys.executable, '-B', str(root/'cli.py'), 'rebalance', 'observe-disks']
        for key, value in inputs.items():
            path = self.root/key
            launch.atomic(path, value)
            cli.extend(['--'+key, str(path)])
        target = self.root/'joined.json'
        subprocess.run([*cli, '--out', str(target)], capture_output=True, check=True)
        joined = json.loads(target.read_bytes())['observer']
        sample = joined['disk_pools']['fixture-pool']
        self.assertEqual(sample['observed_at_epoch'], self.at)
        self.assertEqual(sample['available_growth_bytes'], launch_pool.preview(self.binding, 0)['available_growth_bytes'])
        self.assertEqual(joined['cpu'], observations['observer']['cpu'])
        self.assertEqual(json.loads((self.root/'observations').read_bytes()), observations)
        self.assertEqual(launch_pool.read_claims(self.binding)['claims'], {})
        self.sample(metadata_percent=95)
        collision = subprocess.run([*cli, '--out', str(target)], capture_output=True)
        self.assertNotEqual(collision.returncode, 0)
        self.assertEqual(json.loads(target.read_bytes())['observer']['disk_pools']['fixture-pool'], sample)
        target = self.root/'pressured.json'
        subprocess.run([*cli, '--out', str(target)], capture_output=True, check=True)
        self.assertEqual(json.loads(target.read_bytes())['observer']['disk_pools']['fixture-pool']['available_growth_bytes'], 0)

    def test_two_catalogs_compete_at_dispatch_even_if_both_plans_were_ready(self):
        barrier = threading.Barrier(2)
        dispatched = []
        def simultaneous(*args):
            decision = plan(*args)
            self.assertEqual(decision['status'], 'READY')
            barrier.wait(timeout=5)
            return decision
        def execute(*args):
            dispatched.append(True)
            return {'transport_error':'connection lost','returncode':None}
        def submit(alias):
            separate_catalog = copy.deepcopy(self.catalog)
            return launch.run(separate_catalog, 'hash', self.root/alias/'runs', 'same-key',
                              on=alias, planner=simultaneous, executor=execute)
        with ThreadPoolExecutor(max_workers=2) as workers:
            results = list(workers.map(submit, ('tenant-one','tenant-two')))
        self.assertEqual(sorted(r['status'] for r in results), ['UNKNOWN','WAITING'])
        self.assertEqual(dispatched, [True])
        self.assertEqual(launch_pool.preview(self.binding, 6*launch.GIB)['committed_bytes'], 6*launch.GIB)
        self.assertEqual(plan(self.catalog)['selected'], 'other-disk')

    def test_settlement_waits_for_a_new_sample_and_never_expires_unknown(self):
        claims = []
        launch_pool.admit(self.binding, 6*launch.GIB, claims.append)
        run = {'physical_pool_claim':claims[0],'status':'UNKNOWN'}
        launch_pool.finish(self.binding, run)
        self.assertEqual(launch_pool.preview(self.binding, 6*launch.GIB)['reason'], 'POOL_DISK_HEADROOM')
        run['status'] = 'SUCCEEDED'
        launch_pool.finish(self.binding, run)
        self.assertEqual(launch_pool.preview(self.binding, 6*launch.GIB)['reason'], 'POOL_DISK_HEADROOM')
        self.sample(epoch=time.time(), data_percent=73)
        self.assertIsNone(launch_pool.preview(self.binding, 6*launch.GIB)['reason'])
        launch_pool.admit(self.binding, 6*launch.GIB, claims.append)
        self.sample()
        with self.assertRaisesRegex(ValueError, 'regressed'):
            launch_pool.preview(self.binding, 1)

    def test_rollback_or_corruption_cannot_restore_a_spent_budget(self):
        self.sample(epoch=time.time()-61)
        self.assertEqual(plan(self.catalog,on='tenant-one')['status'], 'WAITING')
        self.sample(pool_uuid='wrong')
        self.assertEqual(plan(self.catalog,on='tenant-one')['status'], 'WAITING')
        self.sample(metadata_percent=90)
        self.assertEqual(plan(self.catalog,on='tenant-one')['candidates'][0]['reason'], 'POOL_METADATA_PRESSURE')
        launch_pool.ledger(self.binding).write_bytes(bytes(20))
        self.assertEqual(launch_pool.status(self.catalog)['status'], 'DEGRADED')
        with self.assertRaises(ValueError):
            launch_pool.initialize(self.binding)

    def test_stage_checks_owner_pool_before_sending_any_input(self):
        node = self.catalog['nodes']['other-disk']
        status = {'physical_pool_uuid':'fixture-pool','stage_accepts_expected_bytes':True}
        with patch.object(cluster_owner,'query',return_value=status), patch.object(cluster_owner.subprocess,'Popen') as child:
            with self.assertRaisesRegex(ValueError,'PHYSICAL_POOL_BINDING_REQUIRED'):
                cluster_owner.stage(node,lambda out:out.write(b'input'))
            child.assert_not_called()

    def test_alias_may_not_split_accounting(self):
        self.catalog['nodes']['tenant-two']['physical_pool'] = dict(self.binding, ledger_directory=str(self.root/'other'))
        with self.assertRaisesRegex(ValueError,'same capacity contract'):
            launch.validate(self.catalog)

    def test_interrupted_upload_reuses_its_own_growth_commitment(self):
        with self.assertRaisesRegex(ValueError,'interrupted'):
            with launch_pool.stage_capacity(self.binding, 6*launch.GIB, 'a'*64):
                raise ValueError('interrupted')
        with self.assertRaisesRegex(ValueError, 'POOL_DISK_HEADROOM'):
            with launch_pool.stage_capacity(self.binding, 6*launch.GIB, 'b'*64):
                self.fail('second archive should have waited')
        with launch_pool.stage_capacity(self.binding, 6*launch.GIB, 'a'*64):
            pass
        self.assertEqual(launch_pool.preview(self.binding,1)['awaiting_new_sample'],1)
        self.sample(epoch=time.time())
        self.assertEqual(launch_pool.preview(self.binding,1)['committed_bytes'],0)

    def test_success_replay_does_not_reserve_or_launch_twice(self):
        def execute(argv,cwd,source,directory,timeout,limit):
            (directory/'stdout').write_bytes(b'ok')
            (directory/'stderr').write_bytes(b'')
            return {'transport_error':None,'returncode':0}
        executor = Mock(side_effect=execute)
        for _ in range(2):
            result = launch.run(self.catalog, 'hash', self.root/'runs','stable',on='tenant-one',
                                planner=plan, executor=executor)
            self.assertEqual(result['status'], 'SUCCEEDED')
        executor.assert_called_once()
        entry, = launch_pool.read_claims(self.binding)['claims'].values()
        self.assertGreater(entry['finished_at'], self.at)

    def test_read_only_df_guard_subtracts_growth_before_comparing_reserve(self):
        reader = Mock(return_value=b'Filesystem 1024-blocks Used Available Capacity Mounted on\n'
                                   b'/dev/a 10000 9400 600 94% /mount point\n')
        with self.assertRaisesRegex(ValueError, 'WORKSPACE_DISK_HEADROOM'):
            launch.workspace_headroom({}, '/mount point', 101*1024, reader)
        view = launch.workspace_headroom({}, '/mount point', 100*1024, reader)
        self.assertEqual(view['reserve_bytes'],500*1024)

    def test_windows_reserves_fixed_growth_on_the_actual_volume(self):
        now = time.time()
        snapshot = dict(schema='omc-windows-status/1', observed_at_epoch=now, busy=False,
                        disk_free_bytes=3*launch.GIB, resources={'available_bytes':16*launch.GIB,'cpu_percent':0},
                        limits={'reserve_bytes':2*launch.GIB,'max_memory_bytes':launch.GIB},
                        system_disk={'free_bytes':2*launch.GIB,'reserve_bytes':2*launch.GIB},
                        tasks=[], host_uid='host:fixture', policy_sha256='a', runner_sha256='b', python_sha256='c')
        with patch.object(windows_owner, 'query', return_value=snapshot):
            with self.assertRaisesRegex(ValueError, 'SYSTEM_DISK_RESERVE'):
                windows_owner.observation({})
            snapshot['system_disk']['workspace_on_system_volume'] = False
            windows_owner.observation({})
            snapshot['disk_free_bytes'] = 2*launch.GIB + windows_job.WORKSPACE_GROWTH_BYTES - 1
            with self.assertRaisesRegex(ValueError,'Windows disk reserve'):
                windows_owner.observation({})

    def test_cluster_cache_and_temporary_volume_are_charged(self):
        policy = dict(root='/owner', work_root='/work', cache_root='/cache', tmp_root='/tmp/ci',
                      disk_reserve_bytes=launch.GIB, max_run_bytes=launch.GIB,
                      max_retained_bytes=8*launch.GIB)
        with patch.object(cluster_job,'cached_retained_sample',return_value=None), \
                patch.object(cluster_job.shutil,'disk_usage',side_effect=lambda p:
                    Mock(free=launch.GIB if p in ('/cache','/tmp/ci') else 8*launch.GIB)):
            view = cluster_job.disk_admission(policy)
        self.assertEqual(view['disk_capacity_bytes'], 0)
        self.assertEqual(view['admission_blockers'], ['cache_root disk reserve','tmp_root disk reserve'])

    def test_worker_slice_and_promised_ram_bound_the_next_admission(self):
        hierarchy = self.root/'cgroup'
        group = hierarchy/'omc.slice/omc-ci.slice'
        group.mkdir(parents=True)
        (group.parent/'memory.high').write_text(str(8*launch.GIB))
        (group.parent/'memory.current').write_text(str(6*launch.GIB))
        (group/'memory.max').write_text('max')
        self.assertEqual(cluster_job.worker_memory_available(40*launch.GIB, hierarchy), 2*launch.GIB)
        policy = dict(max_parallel=2, aggregate_memory_bytes=12*launch.GIB, reserve_bytes=launch.GIB,
                      cpu_cores=1, max_seconds=60, max_run_bytes=launch.GIB, max_memory_bytes=8*launch.GIB)
        with patch.object(cluster_job,'active',return_value=[{'memory_bytes':4*launch.GIB}]), \
                patch.object(cluster_job,'memory_available',return_value=6*launch.GIB), \
                patch.object(cluster_job,'identity',return_value={}), \
                patch.object(cluster_job,'ledger_scope',side_effect=ValueError), \
                patch.object(cluster_job,'disk_admission',return_value={}):
            self.assertEqual(cluster_job.status(policy)['room_bytes'], launch.GIB)

    def test_owner_reported_pool_and_memory_are_both_required(self):
        owner = self.catalog['nodes']['other-disk']
        info = {**probe(owner), 'physical_pool_uuid':'fixture-pool'}
        program = self.catalog['programs']['hash']
        self.assertEqual(launch.eligibility(owner, program, info, launch.GIB, time.time()),
                         'PHYSICAL_POOL_BINDING_REQUIRED')
        owner = self.catalog['nodes']['tenant-one']
        info['available_bytes'] = launch.GIB
        self.assertEqual(launch.eligibility(owner, program, info, launch.GIB, time.time()), 'MEMORY_RESERVE')
