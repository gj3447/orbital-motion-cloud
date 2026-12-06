import hashlib
import io
import tarfile
import threading
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from deploy import configure_ops_stack
from scripts import cluster_job, cluster_owner, launch_pool, ops, pool_recovery, program_launch
from tests.test_program_launch import catalog, probe

GIB = 1024**3


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.binding = dict(pool_uuid='physical-a',observation=str(self.root/'sample.json'),
                            ledger_directory=str(self.root/'pool'),data_ceiling_percent=80,
                            metadata_ceiling_percent=90,max_age_seconds=120)
        self.at = time.time()-1
        self.sample(85)
        launch_pool.initialize(self.binding)
        self.policy = dict(node='native',target_percent=75,max_rounds=3)
        owner_root = self.root/'owner'
        for sub in ('runs','packages','workspace'):
            (owner_root/sub).mkdir(parents=True)
        python = str(Path(sys.executable).resolve())
        self.owner = dict(schema='omc-cluster-owner/1',enabled=True,authority='Dimension Walker',
                          host_uid='host:macbook', root=str(owner_root),work_root=str(owner_root/'workspace'),
                          python=python,python_sha256=cluster_job.sha(python),cpu_cores=1,
                          max_parallel=1,max_seconds=60,max_memory_bytes=GIB,aggregate_memory_bytes=GIB,
                          disk_reserve_bytes=0,max_run_bytes=GIB,max_retained_bytes=8*GIB,
                          reserve_bytes=2*GIB,maintain_successful_ci=True,physical_pool_uuid='physical-a')
        self.config_path = self.root/'owner.json'
        self.config_path.write_text(json.dumps(self.owner))
        self.node = dict(uid='host:macbook',adapter='cluster-job',authority='Dimension Walker',ssh=['fixture'],
                         python=python,runner=str(Path(cluster_job.__file__).resolve()),state_root=str(owner_root),
                         config=str(self.config_path),python_sha256=self.owner['python_sha256'],
                         policy_sha256=cluster_job.sha(self.config_path),runner_sha256=cluster_job.sha(cluster_job.__file__),
                         source_ref='test:owner',reserve_bytes=2*GIB,max_job_bytes=GIB,physical_pool=self.binding)
        self.catalog = catalog()
        self.catalog['nodes']['native'] = self.node
        self.calls = []
        self.hits = []
        self.owner_result = 'CLEANED'
        self.pins = {k:self.node['uid'] if k=='host_uid' else self.node[k] for k in pool_recovery.PINS}

    def sample(self, percent, **fields):
        value=dict(schema='storage-pool-observation/v1',pool_uuid='physical-a',size_bytes=100*GIB,
                   epoch=self.at,data_percent=percent,metadata_percent=1)
        program_launch.atomic(Path(self.binding['observation']),{**value,**fields})

    def query(self,node,action,**args):
        self.calls.append(action)
        if action == 'status':
            return {**self.pins,'active':0,'available_bytes':8*GIB,'limits':{'reserve_bytes':2*GIB},
                    'storage_recovery_version':1,'physical_pool_uuid':'physical-a','observed_at_epoch':time.time()}
        if action == 'recover-storage':
            self.hits.append(args['key'])
        return {**self.pins,'status':self.owner_result,'operation':args['key'],'pool_uuid':'physical-a','logical_bytes':4096}

    def step(self,apply=True,query=None):
        return pool_recovery.step(self.catalog,'physical-a',self.policy,apply=apply,query=query or self.query)

    def newer(self, percent, **fields):
        self.at=time.time()
        self.sample(percent,**fields)

    def test_dry_and_commitment_only_pressure_have_no_effect(self):
        path = launch_pool.ledger(self.binding)
        before = path.read_bytes()
        self.assertEqual(self.step(False)['status'],'REQUEST_RECOVERY')
        self.assertEqual(path.read_bytes(),before)
        self.newer(79)
        self.assertEqual(self.step()['status'],'NORMAL')
        self.assertFalse(self.calls)
        self.newer(95,metadata_percent=92)
        self.assertEqual(self.step()['status'],'INSPECT_METADATA')
        self.assertFalse(self.calls)
        self.newer(70)
        launch_pool.admit(self.binding,9*GIB,lambda _:None)
        self.newer(74)
        self.assertEqual(launch_pool.preview(self.binding,0)['reason'],'POOL_DISK_HEADROOM')
        self.assertEqual(self.step()['status'],'NORMAL')

    def test_partial_progress_continues_to_lower_target_then_rearms(self):
        self.assertEqual(self.step()['status'],'AWAITING_SAMPLE')
        self.assertEqual(self.step()['status'],'AWAITING_SAMPLE')
        self.newer(78)
        self.assertEqual(self.step()['status'],'AWAITING_SAMPLE')
        self.assertEqual(len(self.hits),2)
        self.newer(73)
        self.assertEqual(self.step()['status'],'TARGET_REACHED')
        self.newer(86)
        self.assertEqual(self.step()['rounds'],1)
        self.assertEqual(len(set(self.hits)),3)

    def test_no_candidate_no_progress_and_budget_do_not_spin(self):
        self.policy['max_rounds']=1
        self.step()
        self.newer(83)
        self.assertEqual(self.step()['status'],'BUDGET_REACHED')
        self.assertEqual(len(self.hits),1)
        self.newer(70)
        self.step()
        self.newer(90)
        self.step()
        self.newer(90)
        self.assertEqual(self.step()['status'],'NO_PROGRESS')
        self.assertEqual(self.step()['status'],'NO_PROGRESS')
        self.newer(70)
        self.step()
        self.newer(90)
        self.owner_result='NO_CANDIDATE'
        self.assertEqual(self.step()['status'],'NO_CANDIDATE')
        self.assertEqual(self.step()['status'],'NO_CANDIDATE')
        self.assertEqual(len(self.hits),3)

    def test_lost_reply_is_reconciled_without_resubmission(self):
        def lost(node,action,**args):
            reply=self.query(node,action,**args)
            if action=='recover-storage':
                raise subprocess.TimeoutExpired('owner',1)
            return reply
        with self.assertRaises(subprocess.TimeoutExpired):
            self.step(query=lost)
        self.owner_result='UNKNOWN'
        self.assertEqual(self.step()['status'],'OWNER_REVIEW')
        self.owner_result='CLEANED'
        self.assertEqual(self.step()['status'],'AWAITING_SAMPLE')
        self.assertEqual(len(self.hits),1)
        self.assertEqual(self.calls[-2:],['storage-recovery-result']*2)

    def test_standalone_installer_uses_the_selected_policy_and_passive_readiness(self):
        policy=self.root/'custom-ops.json'
        policy.write_text(json.dumps({'routing':{'enabled':False,'servers':[]},
                                     'pool_recoveries':{'physical-a':self.policy}}))
        with patch.object(Path,'home',return_value=self.root), patch.object(subprocess,'run') as commands:
            installed=configure_ops_stack.configure_work_controller(configuration=policy)
        self.assertEqual(installed['status'],'CONFIGURED')
        commands.assert_called_once()
        unit=(self.root/'.config/systemd/user/omc-ops-controller.service').read_text()
        self.assertIn('"controller-ready"',unit)
        self.assertIn(str(policy),unit)
        self.assertIn(str(self.root/'controller.json'),unit)
        self.assertNotIn('"work-ready"',unit)

    def test_concurrent_supervisors_do_not_duplicate_or_block_pool_observation(self):
        entered = threading.Event()
        proceed = threading.Event()
        def slow(node,action,**args):
            if action == 'recover-storage':
                entered.set()
                if not proceed.wait(3):
                    self.fail('test owner timeout')
            return self.query(node,action,**args)
        with ThreadPoolExecutor(max_workers=1) as executor:
            first = executor.submit(self.step,True,slow)
            try:
                self.assertTrue(entered.wait(2))
                self.assertEqual(self.step()['status'],'RECOVERY_BUSY')
                self.assertEqual(launch_pool.preview(self.binding,0)['reason'],'POOL_DISK_HEADROOM')
            finally:
                proceed.set()
            self.assertEqual(first.result(timeout=2)['status'],'AWAITING_SAMPLE')
        self.assertEqual(len(self.hits),1)

    def test_changed_identity_and_stale_samples_block_cleanup(self):
        self.sample(90,epoch=self.at-130)
        with self.assertRaisesRegex(ValueError,'stale'):
            self.step()
        self.newer(90)
        self.pins['policy_sha256']='c'*64
        with self.assertRaisesRegex(ValueError,'binding|capability'):
            self.step()
        self.assertFalse(self.hits)

    def make_workspace(self,key,status):
        root=Path(self.owner['root'])
        record=root/'runs'/key
        work=root/'workspace'/key
        record.mkdir()
        (work/'source').mkdir(parents=True)
        content=b'bounded fixture'
        package = io.BytesIO()
        with tarfile.open(fileobj=package,mode='w') as archive:
            entry = tarfile.TarInfo('generated')
            entry.size = len(content)
            archive.addfile(entry,io.BytesIO(content))
        digest=hashlib.sha256(package.getvalue()).hexdigest()
        (root/'packages'/(digest+'.tar')).write_bytes(package.getvalue())
        (work/'source'/'generated').write_bytes(content)
        row=dict(key=key,task='python',status=status,revision='a'*40,archive_sha256=digest,finished_at_epoch=self.at)
        (record/'run.json').write_text(json.dumps(row))
        (record/'task-result.json').write_text(json.dumps(dict(schema='hoh-cluster-shard/1',
                state='success',repository='gj3447/HOH',group='python',revision='a'*40,archiveSha256=digest,
                steps=[dict(status='passed',exitCode=0)])))
        for name in ('request.json','stdout','stderr'):
            (record/name).write_text('retained evidence')
        return work

    def test_supervisor_to_native_cli_cleans_one_and_preserves_receipts(self):
        self.supervisor_recovery(memory_unavailable=False)

    def test_posix_writer_must_prove_registered_tmp_mount_on_each_new_plan(self):
        self.newer(65)
        self.catalog['programs']['hash']['profiles']['native'] = {
            'argv':[self.node['python'], self.node['runner'], '--task', 'python'],
            'cwd':self.node['state_root'], 'executable_sha256':'a'*64, 'require_writer_mount':True}
        program_launch.validate(self.catalog)
        observation = {**probe(self.node), 'physical_pool_uuid':'physical-a','owner_default_disk_bytes':128*1024**2}
        def plan():
            return program_launch.plan(self.catalog,'hash',on='native',probe=lambda n:observation,pinner=lambda *a:'a'*64)
        self.assertEqual(plan()['candidates'][0]['reason'],'WRITER_MOUNT_NOT_VERIFIED')
        observation['writer_mount_verified'] = True
        self.assertEqual(plan()['status'],'READY')
        observation['physical_pool_uuid'] = 'other'
        self.assertEqual(plan()['status'],'WAITING')

    def test_damaged_memory_ledger_allows_independently_guarded_disk_recovery(self):
        self.supervisor_recovery(memory_unavailable=True)

    def supervisor_recovery(self, memory_unavailable):
        if cluster_job.memory_available() < self.owner['reserve_bytes']+128*cluster_job.MIB:
            self.skipTest('Native recovery memory floor')
        first = self.make_workspace('a','SUCCEEDED')
        second = self.make_workspace('b','SUCCEEDED')
        failed = self.make_workspace('c','FAILED')
        cpath=self.root/'catalog.json'
        cpath.write_text(json.dumps(self.catalog))
        config = {'routing':{'enabled':False,'servers':[]},'launch_catalog':str(cpath),
                  'pool_recoveries':{'physical-a':self.policy}}
        state = {}
        self.assertEqual(ops.controller_ready(config)['status'],'CONFIGURED')
        if memory_unavailable:
            config['memory_loop'] = {'enabled':True}
            self.enterContext(patch('scripts.ops_memory_loop.step',
                return_value={'status':'UNAVAILABLE','decision':{'action':'HOLD'}}))
        def local(node,action,*args):
            return [node['python'],'-B',node['runner'],'--config',node['config'],action,*args]
        with patch.object(cluster_owner,'command',side_effect=local), \
                patch.object(ops,'inspect',return_value={'observed_at_epoch':time.time(),'endpoints':{}}):
            if memory_unavailable:
                held = ops.loop_step(config,state,self.root/'routing',apply=True)
                self.assertEqual(held['pool_recovery']['status'],'HOLD_MEMORY_GUARD_REQUIRED')
                config['pool_recoveries']['physical-a']['max_memory_full_avg10'] = 100
                preview = ops.loop_step(config,state,self.root/'routing',apply=False)
                self.assertEqual(preview['pool_recovery']['status'],'REQUEST_RECOVERY')
                self.assertTrue((first/'source').is_dir())
            state = ops.loop_step(config,state,self.root/'routing',apply=True)
            if memory_unavailable:
                self.assertEqual(state['memory_feedback']['status'],'UNAVAILABLE')
            self.assertEqual(state['pool_recovery']['status'],'AWAITING_SAMPLE',state['pool_recovery'])
            self.assertFalse((first/'source').exists())
            self.assertTrue((second/'source').is_dir())
            self.assertTrue((failed/'source').is_dir())
            root = Path(self.owner['root'])
            self.assertTrue((root/'runs/a/stdout').is_file())
            self.assertTrue(list((root/'packages').glob('*.tar')))
            self.assertEqual(launch_pool.status(self.catalog)['pools']['physical-a']['recovery']['logical_bytes'],15)
            self.assertEqual(ops.loop_step(config,state,self.root/'routing',apply=True)['pool_recovery']['status'],
                             'AWAITING_SAMPLE')
            self.newer(74)
            self.assertEqual(ops.loop_step(config,state,self.root/'routing',apply=True)['pool_recovery']['status'],
                             'TARGET_REACHED')

    def test_new_success_changes_native_inventory_without_repeating_empty_cleanup(self):
        native = cluster_job.config(self.config_path)
        guard={**self.pins,'pool_uuid':'physical-a','max_memory_full_avg10':None,'expires':time.time()+60}
        with patch.object(cluster_job,'memory_available',return_value=8*GIB):
            self.assertEqual(cluster_job.storage_recovery(native,'a'*32,guard)['status'],'NO_CANDIDATE')
        self.assertFalse(cluster_job.storage_recovery(native,'a'*32)['candidate_set_changed'])
        work = self.make_workspace('additional','SUCCEEDED')
        self.assertTrue(cluster_job.storage_recovery(native,'a'*32)['candidate_set_changed'])
        self.assertTrue((work/'source').exists())
        self.owner_result = 'NO_CANDIDATE'
        self.step()
        with patch('time.time',return_value=time.time()+301):
            self.newer(86)
            def changed(node,action,**kw):
                return {**self.query(node,action,**kw),'candidate_set_changed':True}
            self.assertEqual(self.step(query=changed)['status'],'NEW_CANDIDATE')
            self.assertEqual(len(self.hits),1)
            self.owner_result = 'CLEANED'
            self.assertEqual(self.step()['rounds'],2)

    def test_personal_repository_needs_owner_enrollment_and_matching_archived_metadata(self):
        work = self.make_workspace('personal','SUCCEEDED')
        owner_root = Path(self.owner['root'])
        row_file = owner_root/'runs/personal/run.json'
        row = json.loads(row_file.read_bytes())
        data = json.dumps({'repository':'example/product','revision':row['revision']}).encode()
        buffer = io.BytesIO()
        with tarfile.open(fileobj=buffer,mode='w') as archive:
            entry = tarfile.TarInfo('cluster-input.json')
            entry.size = len(data)
            archive.addfile(entry,io.BytesIO(data))
        digest = hashlib.sha256(buffer.getvalue()).hexdigest()
        (owner_root/'packages'/(digest+'.tar')).write_bytes(buffer.getvalue())
        row['archive_sha256']=digest
        row_file.write_text(json.dumps(row))
        row_file.with_name('request.json').write_text(json.dumps(row))
        result_file = row_file.with_name('task-result.json')
        result = json.loads(result_file.read_bytes())
        result.update(schema='omc-ci-result/1',repository='example/product',archiveSha256=digest)
        result_file.write_text(json.dumps(result))
        native = cluster_job.config(self.config_path)
        guard={**self.pins,'pool_uuid':'physical-a','max_memory_full_avg10':None,'expires':time.time()+60}
        with patch.object(cluster_job,'memory_available',return_value=8*GIB):
            self.assertEqual(cluster_job.storage_recovery(native,'a'*32,guard)['status'],'NO_CANDIDATE')
            self.owner['storage_recovery_projects'] = ['example/product','example/other']
            self.config_path.write_text(json.dumps(self.owner))
            native = cluster_job.config(self.config_path)
            guard['policy_sha256'] = native['policy_sha256']
            result['repository']='example/other'
            result_file.write_text(json.dumps(result))
            with self.assertRaisesRegex(ValueError,'metadata differs'):
                cluster_job.storage_recovery(native,'b'*32,guard)
            self.assertTrue((work/'source').exists())
            result['repository']='example/product'
            result_file.write_text(json.dumps(result))
            self.assertEqual(cluster_job.storage_recovery(native,'c'*32,guard)['status'],'CLEANED')
        self.assertFalse((work/'source').exists())

    def test_auto_placement_compares_the_tightest_budget_and_preserves_explicit_choice(self):
        c=catalog()
        del c['nodes']['dev-01']
        del c['programs']['hash']['profiles']['dev-01']
        for alias in ('dtd','delltower'):
            n = {**self.node,'uid':'host:'+alias}
            del n['physical_pool']
            n.update(max_job_bytes=8*GIB, reserve_bytes=2*GIB)
            c['nodes'][alias] = n
            c['programs']['hash']['profiles'][alias].update(
                argv=[n['python'],n['runner'],'--task','python'],cwd=n['state_root'])
        program_launch.validate(c)
        def capacity(n):
            tight=n['uid']==c['nodes']['dtd']['uid']
            return {**probe(n),'available_bytes':(40 if tight else 20)*GIB,'owner_room_bytes':8*GIB,
                    'workspace_disk':{'requested_bytes':GIB,'available_bytes':2*GIB if tight else 16*GIB,
                                      'reserve_bytes':GIB}}
        kwargs={'probe':capacity,'pinner':lambda *_:'a'*64}
        result=program_launch.plan(c,'hash',**kwargs)
        self.assertEqual(result['selected'],'delltower')
        self.assertEqual(next(r for r in result['candidates'] if r['node']=='dtd')['request_pressure']
                         ['limiting_resource'],'workspace')
        self.assertEqual(program_launch.plan(c,'hash',on='dtd',**kwargs)['selected'],'dtd')

    def test_deferred_does_not_spend_budget_again_on_same_sample(self):
        self.owner_result='DEFERRED'
        self.assertEqual(self.step()['status'],'DEFERRED')
        self.assertEqual(self.step()['rounds'],1)
        self.assertEqual(len(self.hits),1)
        self.newer(86)
        self.assertEqual(self.step()['rounds'],2)
        with patch.object(cluster_job,'memory_available',return_value=8*GIB), \
                patch.object(Path,'read_text',return_value='full avg10=8.00 avg60=1.00 avg300=0 total=100'):
            self.assertFalse(cluster_job.recovery_memory_ready(self.owner,5))
        with patch.object(cluster_job,'memory_available',return_value=8*GIB), \
                patch.object(Path,'read_text',side_effect=FileNotFoundError):
            self.assertFalse(cluster_job.recovery_memory_ready(self.owner,5))

    def test_memory_pressure_or_ambiguous_owner_state_preserves_workspace(self):
        work=self.make_workspace('a','SUCCEEDED')
        native = cluster_job.config(self.config_path)
        guard={**self.pins,'pool_uuid':'physical-a','max_memory_full_avg10':None,'expires':time.time()+60}
        with patch.object(cluster_job,'memory_available',return_value=GIB):
            self.assertEqual(cluster_job.storage_recovery(native,'a'*32,guard)['status'],'DEFERRED')
        self.assertTrue((work/'source').is_dir())
        row=self.make_workspace('b','UNKNOWN')
        with patch.object(cluster_job,'memory_available',return_value=8*GIB):
            self.assertEqual(cluster_job.storage_recovery(native,'b'*32,guard)['status'],'DEFERRED')
        self.assertTrue((row/'source').is_dir())
