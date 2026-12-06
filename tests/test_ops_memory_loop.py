import copy
import os
import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch

from scripts import ops
from scripts import ops_memory_loop as m


class MemoryFeedbackTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name);self.state=self.root/'state.json'
        self.enterContext(patch.object(ops,'ROOT',self.root))
        self.policy={'enabled':True,'targets':['fixture'],'max_actions':4,'max_total_reclaim_bytes':256*m.MIB,
                     'cooldown_seconds':30,'min_effect_bytes':4096,'max_memory_psi_percent':1.,'max_io_psi_percent':1.,'max_refault_ratio':.25}
        self.target={'cgroup':'/sys/fs/cgroup/fixture','boot_id':'fixture-boot','inode':1,'allow_reclaim':True,
                     'max_reclaim_bytes':64*m.MIB,'protected_bytes':128*m.MIB}
        self.cfg={'schema':'omc-ops-config/1','routing':{'enabled':False,'servers':[]},'memory_loop':self.policy,'memory_targets':{'fixture':self.target}}
        self.guard={'owner':'gj3447/ORCA_SETTING/storage','observed_epoch':1000.,'resource_headroom':{'available_memory_bytes':512*m.MIB,'limits':{'min_available_memory_bytes':1024*m.MIB},'blockers':['memory-reserve']},'leases':[]}
        self.obs={'observed_at_epoch':1000.,'current_bytes':512*m.MIB,'file_bytes':384*m.MIB,'clean_cold_estimate_bytes':256*m.MIB,'refault_pages':0,
                  'memory_psi':{'some':{'avg10':0},'full':{'avg10':0}},'io_psi':{'some':{'avg10':0},'full':{'avg10':0}},
                  'events':{'oom':0,'oom_kill':0},'writable':True,'boot_id':'fixture-boot','inode':1}
        self.calls=[]
    def tearDown(self):self.tmp.cleanup()
    def actuator(self,config,name,amount):
        self.calls.append((name,amount));self.obs['file_bytes']-=amount;self.obs['current_bytes']-=amount;self.obs['clean_cold_estimate_bytes']-=amount
        return {'schema':'omc-memory-reclaim/1','status':'REQUESTED','requested_bytes':amount}
    def run_step(self,at=1000,apply=True,actuator=None,observer=None,guard_reader=None,deadline=None):
        self.obs['observed_at_epoch']=at
        self.guard['observed_epoch']=at
        return m.step(self.cfg,self.state,apply=apply,at=at,actuator=actuator or self.actuator,
                      observer=observer or (lambda target:copy.deepcopy(self.obs)),guard_reader=guard_reader or (lambda:copy.deepcopy(self.guard)),deadline=deadline)
    def test_healthy_headroom_never_reclaims(self):
        self.guard['resource_headroom'].update(available_memory_bytes=2*1024*m.MIB,blockers=[])
        result=self.run_step();self.assertEqual(result['decision']['reason'],'ADMISSION_MEMORY_HEALTHY');self.assertFalse(self.calls)
    def test_dry_run_does_not_charge_or_write_kernel(self):
        result=self.run_step(apply=False);self.assertEqual(result['decision']['action'],'RECLAIM');self.assertEqual(result['actions'],0);self.assertFalse(self.calls)
    def test_feedback_records_actual_change_and_next_use_cooldown(self):
        first=self.run_step();self.assertEqual(first['outcome']['file_decrease_bytes'],64*m.MIB)
        self.assertEqual(first['outcome']['causality'],'NOT_ESTABLISHED_CONCURRENT_ACCOUNTING')
        again=self.run_step(at=1010);self.assertEqual(again['decision']['reason'],'COOLDOWN');self.assertEqual(len(self.calls),1)
        self.assertIsNone(again['history'][-1]['outcome'])
    def test_pressure_reduces_quantum_and_high_pressure_holds(self):
        self.obs['memory_psi']['some']['avg10']=.5
        self.assertEqual(self.run_step()['last_request_bytes'],32*m.MIB)
        self.obs['memory_psi']['some']['avg10']=2
        self.assertEqual(self.run_step(at=1040)['decision']['action'],'HOLD')
    def test_other_resource_pressure_is_not_treated_as_memory(self):
        self.guard['resource_headroom']['blockers'].append('load-reserve')
        self.assertEqual(self.run_step()['decision']['reason'],'OTHER_RESOURCE_PRESSURE');self.assertFalse(self.calls)
    def test_stale_target_fails_before_effect(self):
        self.obs['observed_at_epoch']=1
        result=self.run_step(observer=lambda target:{**self.obs,'observed_at_epoch':1})
        self.assertEqual(result['status'],'STOPPED_GUARD');self.assertFalse(self.calls)
    def test_no_access_is_not_an_eligible_target_and_stops(self):
        self.obs['writable']=False
        for at in (1000,1030,1060):result=self.run_step(at=at)
        self.assertEqual(result['status'],'STOPPED_NO_PROGRESS');self.assertFalse(self.calls)
    def test_three_ineffective_requests_stop(self):
        def unchanged(config,name,amount):self.calls.append((name,amount));return {'schema':'omc-memory-reclaim/1','status':'PARTIAL_EAGAIN'}
        for at in (1000,1030,1060):result=self.run_step(at=at,actuator=unchanged)
        self.assertEqual(result['status'],'STOPPED_NO_PROGRESS');self.assertEqual(len(self.calls),3)
        self.run_step(at=1100);self.assertEqual(len(self.calls),3)
    def test_lost_effect_response_latches_intent_and_does_not_retry(self):
        def lost(*args):self.calls.append(args);raise OSError('response lost')
        first=self.run_step(actuator=lost);self.assertEqual(first['status'],'STOPPED_UNCERTAIN');self.assertIn('intent',first)
        self.run_step(at=1040);self.assertEqual(len(self.calls),1)
    def test_restart_with_applying_intent_never_repeats(self):
        result=self.run_step(apply=False);result['status']='APPLYING';result['intent']={'bytes':64*m.MIB};m.memory_checkpoint.write(self.cfg,self.state,result)
        self.assertEqual(self.run_step()['status'],'STOPPED_UNCERTAIN');self.assertFalse(self.calls)
    def test_oom_or_protected_floor_breach_stops(self):
        def bad(*args):self.obs['events']['oom_kill']=1;return {'schema':'omc-memory-reclaim/1','status':'REQUESTED'}
        result=self.run_step(actuator=bad);self.assertEqual(result['status'],'STOPPED_GUARD');self.assertIn('OOM event',result['outcome']['violations'])
    def test_post_action_refault_guard(self):
        self.run_step();self.obs['refault_pages']=10000
        self.assertEqual(self.run_step(at=1030)['status'],'STOPPED_GUARD');self.assertEqual(len(self.calls),1)
    def test_policy_change_invalidates_previous_plan(self):
        self.run_step(apply=False);self.policy['max_actions']=3
        self.assertEqual(self.run_step()['status'],'STOPPED_POLICY_CHANGE');self.assertFalse(self.calls)
    def test_session_budget_is_durable_across_invocations(self):
        self.policy['max_actions']=1
        self.run_step();self.assertEqual(self.run_step(at=1040)['status'],'BUDGET_REACHED');self.assertEqual(len(self.calls),1)
    def test_admission_recovery_before_effect_cancels_old_plan(self):
        healthy=copy.deepcopy(self.guard);healthy['resource_headroom'].update(available_memory_bytes=2*1024*m.MIB,blockers=[])
        sequence=iter([self.guard,healthy]);result=self.run_step(guard_reader=lambda:next(sequence))
        self.assertEqual(result['decision']['reason'],'ADMISSION_MEMORY_HEALTHY');self.assertEqual(result['status'],'OBSERVED');self.assertFalse(self.calls)
    def test_deadline_prevents_action(self):
        self.assertEqual(self.run_step(deadline=0)['status'],'STOPPED_GUARD');self.assertFalse(self.calls)
    def test_memory_only_controller_uses_existing_ops_loop(self):
        self.assertTrue(ops.controller_ready(self.cfg)['memory_feedback'])
        snapshot={'schema':'omc-ops-inspect/1','observed_at_epoch':1000,'endpoints':{},'memory':{}}
        with patch.object(ops,'inspect',return_value=snapshot),patch('scripts.ops_memory_loop.step',return_value={'status':'OBSERVED','decision':{'action':'HOLD','reason':'ADMISSION_MEMORY_HEALTHY'}}):
            result=ops.loop_step(self.cfg,{},self.root/'routing.json',apply=True)
        self.assertEqual(result['decision']['action'],'MEMORY_HOLD')
    def test_corrupt_feedback_remains_held_while_inspection_continues(self):
        self.policy['state_path'] = str(self.state)
        self.state.write_bytes(bytes(19803))
        snapshot = {'observed_at_epoch':1000, 'endpoints':{}}
        state = {}
        with patch.object(ops, 'inspect', return_value=snapshot) as inspect, patch.object(ops, 'reclaim') as reclaim:
            for _ in range(4):
                state = ops.loop_step(self.cfg, state, self.root/'routing.json', apply=True)
                self.assertEqual(state['status'], 'DEGRADED')
                self.assertEqual(state['memory_feedback']['status'], 'UNAVAILABLE')
            self.assertEqual(inspect.call_count, 4)
            reclaim.assert_not_called()
        self.assertEqual(self.state.read_bytes(), bytes(19803))

    def test_vanished_feedback_does_not_reset_an_existing_session(self):
        self.run_step()
        self.state.unlink()
        self.assertEqual(self.run_step(at=1040)['status'], 'UNAVAILABLE')
        self.assertFalse(self.state.exists())
        self.assertEqual(len(self.calls), 1)

    def test_committed_intent_survives_corrupt_or_older_primary(self):
        for replace_with in ('zeroes', 'earlier'):
            with self.subTest(replace_with=replace_with), tempfile.TemporaryDirectory(dir=self.root) as folder:
                self.state = Path(folder)/'state.json'
                self.run_step(apply=False)
                earlier = self.state.read_bytes()
                effects = []
                def lost_reply(*args):
                    effects.append(1)
                    raise SystemExit(73)
                with self.assertRaises(SystemExit):
                    self.run_step(actuator=lost_reply)
                self.state.write_bytes(bytes(19803) if replace_with == 'zeroes' else earlier)
                resumed = self.run_step(at=1040, actuator=lost_reply)
                self.assertEqual((resumed['status'], resumed['actions'], effects), ('STOPPED_UNCERTAIN',1,[1]))

    def test_failed_replica_commit_never_charges_a_kernel_request_twice(self):
        self.run_step(apply=False)
        checkpoint=m.memory_checkpoint
        anchor=self.state.with_suffix(self.state.suffix+'.checkpoint')
        original=checkpoint.atomic
        def interrupt_cursor(path,raw):
            if path==anchor:
                raise OSError('Full checkpoint device')
            original(path,raw)
        with patch.object(checkpoint,'atomic',side_effect=interrupt_cursor):
            self.assertEqual(self.run_step()['status'],'UNAVAILABLE')
        self.assertEqual(self.calls, [])
        self.assertEqual(self.run_step()['actions'],1)
        self.assertEqual(len(self.calls),1)

    def test_valid_old_cursor_and_primary_cannot_repeat_a_submitted_effect(self):
        self.run_step(apply=False)
        anchor,mirror=m.memory_checkpoint.paths(self.cfg,self.state)
        before={p:p.read_bytes() for p in (self.state,anchor,mirror)}
        self.run_step()
        for path,raw in before.items():
            path.write_bytes(raw)
        self.assertEqual(self.run_step(at=1100)['status'],'STOPPED_UNCERTAIN')
        self.assertEqual(len(self.calls),1)

    def test_replica_recovery_requires_a_matching_digest_and_registered_filesystem(self):
        replica=self.root/'replica'; replica.mkdir(mode=0o700)
        self.policy['state_path']=str(self.state)
        self.cfg['memory_feedback_replica']={'directory':str(replica),'fsid':os.statvfs(replica).f_fsid}
        first=self.run_step()
        self.state.unlink()
        self.assertEqual(self.run_step(at=1001)['session_id'], first['session_id'])
        anchor, mirror=m.memory_checkpoint.paths(self.cfg,self.state)
        slot,_=m.memory_checkpoint.cursor(anchor)
        (m.memory_checkpoint.other_slot(mirror) if slot else mirror).write_bytes(bytes(512))
        recovered=self.run_step(at=1002)
        self.assertEqual((recovered['session_id'],recovered['actions']),(first['session_id'],1))
        slot,_=m.memory_checkpoint.cursor(anchor)
        (m.memory_checkpoint.other_slot(mirror) if slot else mirror).write_bytes(bytes(512))
        self.state.write_bytes(bytes(512))
        self.assertEqual(self.run_step(at=1050)['status'],'UNAVAILABLE')
        self.cfg['memory_feedback_replica']['fsid']+=1
        self.assertEqual(self.run_step(at=1060)['status'],'UNAVAILABLE')
        self.assertEqual(len(self.calls),1)

    def test_damaged_legacy_epoch_can_only_isolate_fresh_independent_owners(self):
        self.state.write_bytes(bytes(100)); self.state.chmod(0o600)
        self.policy['state_path']=str(self.state)
        t=self.state.stat().st_ctime
        guard=lambda:{'owner':'gj3447/ORCA_SETTING/storage','observed_epoch':t+20,
                      'resource_headroom':{'blockers':[],'available_memory_bytes':100,'limits':{'min_available_memory_bytes':20}}}
        with patch.object(m.time,'time',return_value=t+25),patch.object(m,'eligible_targets',return_value={}) as targets:
            def verify(start):
                return m.separate_owner_admission(self.cfg,self.state,guard_reader=guard,init_reader=lambda:start)
            self.assertEqual(verify(t-1)['status'],'HOLD')
            self.assertEqual(verify(t+5)['status'],'INDEPENDENT_OWNERS_READY')
            self.assertEqual(verify(t+5)['kernel_reclaim'],'HOLD_UNKNOWN_BUDGET')
            targets.return_value={'other':{}}
            self.assertEqual(verify(t+5)['status'],'HOLD')
            targets.return_value={}
            self.state.with_suffix('.json.checkpoint').touch()
            self.assertEqual(verify(t+5)['status'],'HOLD')
        self.assertEqual(self.state.read_bytes(),bytes(100))

    def test_invalid_nan_policy_rejected(self):
        self.policy['max_memory_psi_percent']=float('nan')
        with self.assertRaises(ValueError):m.validate(self.policy)

    def test_workload_progress_is_separate_from_healthy_monitoring(self):
        self.assertEqual(ops.import_progress({'ailab':{'healthy':False,'status':'EXECUTION_FAILED'}}),'BLOCKED')
        self.assertEqual(ops.import_progress({'ailab':{'healthy':False,'status':'STALE','admission_status':'RUNNING','admission_live':True}}),'IN_PROGRESS')
        self.assertEqual(ops.import_progress({'ailab':{'healthy':True,'status':'FRESH'}}),'FRESH')

    def test_expired_optional_target_is_not_rebound(self):
        self.target['expires_at_epoch']=1
        self.assertEqual(m.eligible_targets(self.cfg,self.guard),{})
        with self.assertRaisesRegex(ValueError,'authorization expired'):
            ops.reclaim(self.cfg,'fixture',1024)

    def test_no_duplicate_actuation_writer(self):
        import fcntl
        self.cfg['memory_targets']['fixture']['boot_id']=Path('/proc/sys/kernel/random/boot_id').read_text().strip()
        key=ops.digest({k:self.target.get(k) for k in ('cgroup','boot_id','inode')})
        with patch.object(ops,'ROOT',self.root):
            d=self.root/'.local/ops/reclaim-locks';d.mkdir(parents=True)
            with (d/(key+'.lock')).open('a') as lock:
                fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
                with self.assertRaises(BlockingIOError):ops.reclaim(self.cfg,'fixture',1024)

    def test_successful_run_with_data_gaps_is_not_fresh_completion(self):
        self.assertEqual(ops.import_progress({'ailab':{'healthy':True,'cycle_status':'COMPLETED_WITH_VISIBLE_GAPS'}}),'GAPS')

    def test_same_timestamp_hold_does_not_repeat_feedback(self):
        self.run_step(at=1000)
        second=self.run_step(at=1000)
        self.assertEqual(second['decision']['reason'],'COOLDOWN')
        self.assertIsNone(second['history'][-1]['operation_id'])
        self.assertIsNone(second['history'][-1]['outcome'])

    def test_managed_targets_do_not_trust_foreign_projects_or_wrong_cgroup(self):
        import os
        self.policy['targets']=[]
        self.policy['managed_projects']=[{'project_id':'a'*20,'labels':['owned'],'max_reclaim_bytes':m.MIB,'protected_bytes':0}]
        lease={'id':'1'*32,'project':'b'*20,'label':'owned','supervisor_state':'LIVE','child_pid':os.getpid()}
        self.guard['leases']=[lease]
        self.assertEqual(m.eligible_targets(self.cfg,self.guard),{})
        lease['project']='a'*20
        with self.assertRaisesRegex(ValueError,'does not belong'):
            m.eligible_targets(self.cfg,self.guard)

    def test_swap_increase_stops_additional_requests(self):
        self.obs['swap_current_bytes']=0
        def bad(*args):
            self.obs['swap_current_bytes']=4096
            return {'schema':'omc-memory-reclaim/1','status':'REQUESTED'}
        result=self.run_step(actuator=bad)
        self.assertEqual(result['status'],'STOPPED_GUARD')
        self.assertIn('Swap usage increased',result['outcome']['violations'])

    def test_memory_recovery_does_not_depend_on_monitoring_ui_health(self):
        snapshot={'observed_at_epoch':1000,'endpoints':{'grafana':{'status':'UNAVAILABLE'}},'memory':{}}
        feedback={'status':'OBSERVED','decision':{'action':'RECLAIM','reason':'NATIVE_MEMORY_ADMISSION_BLOCKED'}}
        with patch.object(ops,'inspect',return_value=snapshot),patch('scripts.ops_memory_loop.step',return_value=feedback) as act,patch.object(ops,'route_apply') as route:
            result=ops.loop_step(self.cfg,{},self.root/'routing.json',apply=True)
        act.assert_called_once();route.assert_not_called()
        self.assertEqual(result['decision']['action'],'MEMORY_RECLAIM')
        self.assertEqual(result['status'],'DEGRADED')
        self.assertEqual(result['consecutive_failures'],0)

    def test_different_state_paths_cannot_start_a_second_coordinator(self):
        import fcntl
        p=self.root/'.local/ops/memory-coordinator.lock';p.parent.mkdir(parents=True,exist_ok=True)
        with p.open('a') as mutex:
            fcntl.flock(mutex,fcntl.LOCK_EX|fcntl.LOCK_NB)
            with self.assertRaises(BlockingIOError):self.run_step()
        self.assertFalse(self.calls)

    def test_dead_admission_record_is_not_in_progress(self):
        self.assertEqual(ops.import_progress({'ailab':{'healthy':False,'status':'INTERRUPTED','admission_status':'RUNNING','admission_live':False}}),'BLOCKED')

    def pause_without_candidate(self):
        self.obs['writable']=False
        for at in (1000,1030,1060):result=self.run_step(at=at)
        self.assertEqual(result['status'],'STOPPED_NO_PROGRESS')
        self.assertEqual(result['decision']['reason'],m.NO_TARGET_STOP)
        return result

    def test_newly_eligible_cache_rearms_after_cooldown_without_immediate_effect(self):
        self.pause_without_candidate();self.obs['writable']=True
        first=self.run_step(at=1090)
        self.assertEqual(first['availability_recovery']['status'],'OBSERVING')
        again=self.run_step(at=1121)
        self.assertEqual(again['status'],'OBSERVED')
        self.assertEqual(again['availability_recoveries'],1)
        self.assertFalse(self.calls)
        self.assertEqual(self.run_step(at=1151)['actions'],1)
        self.assertEqual(len(self.calls),1)

    def test_healthy_admission_rearms_and_preserves_spent_budget(self):
        state=self.pause_without_candidate()
        state.update(actions=1,requested_bytes=16*m.MIB)
        m.memory_checkpoint.write(self.cfg,self.state,state)
        self.guard['resource_headroom'].update(available_memory_bytes=2*1024*m.MIB,blockers=[])
        self.run_step(at=1090);result=self.run_step(at=1121)
        self.assertEqual(result['status'],'OBSERVED')
        self.assertEqual((result['actions'],result['requested_bytes']),(1,16*m.MIB))
        self.assertEqual(result['history'][-1]['recovered_from']['reason'],m.NO_TARGET_STOP)
        self.assertFalse(self.calls)

    def test_dry_run_does_not_rearm_a_stopped_component(self):
        self.pause_without_candidate();self.obs['writable']=True
        self.run_step(at=1090,apply=False);result=self.run_step(at=1121,apply=False)
        self.assertEqual(result['status'],'STOPPED_NO_PROGRESS');self.assertFalse(self.calls)
        self.assertEqual(result.get('availability_recoveries',0),0)

    def test_missing_candidate_stays_stopped_but_reports_fresh_observation(self):
        self.pause_without_candidate();result=self.run_step(at=1090)
        self.assertEqual(result['status'],'STOPPED_NO_PROGRESS')
        self.assertEqual(result['availability_recovery']['status'],'WAITING')
        self.assertEqual(result['observed_at_epoch'],1090);self.assertFalse(self.calls)

    def test_recovery_stale_or_foreign_native_observation_is_rejected(self):
        self.pause_without_candidate();self.obs['writable']=True
        for extra in ({'observed_epoch':1},{'owner':'different-owner'}):
            result=self.run_step(at=1090,guard_reader=lambda:{**self.guard,**extra})
            self.assertEqual(result['status'],'STOPPED_NO_PROGRESS')
            self.assertEqual(result['availability_recovery']['status'],'BLOCKED')
        self.assertFalse(self.calls)

    def test_recovery_pressure_fluctuation_restarts_stability_window(self):
        self.pause_without_candidate();self.obs['writable']=True
        self.run_step(at=1090)
        self.obs['io_psi']['some']['avg10']=5
        self.assertEqual(self.run_step(at=1110)['availability_recovery']['status'],'WAITING')
        self.obs['io_psi']['some']['avg10']=0
        result=self.run_step(at=1121)
        self.assertEqual(result['status'],'STOPPED_NO_PROGRESS')
        self.assertEqual(result['availability_recovery']['stable_seconds'],0)

    def test_long_observation_gap_does_not_prove_stability(self):
        self.pause_without_candidate();self.obs['writable']=True
        self.run_step(at=1090);result=self.run_step(at=1200)
        self.assertEqual(result['status'],'STOPPED_NO_PROGRESS')
        self.assertEqual(result['availability_recovery']['stable_seconds'],0)

    def test_other_resource_refusal_does_not_rearm_on_free_memory(self):
        self.pause_without_candidate()
        self.guard['resource_headroom'].update(available_memory_bytes=2*1024*m.MIB,blockers=['cpu-load'])
        self.run_step(at=1090);result=self.run_step(at=1121)
        self.assertEqual(result['status'],'STOPPED_NO_PROGRESS');self.assertFalse(self.calls)

    def test_ineffective_effects_and_pending_postchecks_remain_latched(self):
        state=self.pause_without_candidate();self.obs['writable']=True
        for extra in ({'no_progress':3},{'postcheck_pending':True},{'intent':{'bytes':1}}):
            m.memory_checkpoint.write(self.cfg,self.state,{**state,**extra})
            self.run_step(at=1090);result=self.run_step(at=1121)
            self.assertEqual(result['status'],'STOPPED_NO_PROGRESS')
            self.assertNotIn('availability_recovery',result)
        self.assertFalse(self.calls)

    def test_recovery_count_and_original_action_budget_remain_bounded(self):
        state=self.pause_without_candidate();self.obs['writable']=True
        for extra in ({'availability_recoveries':m.MAX_AVAILABILITY_RECOVERIES},
                      {'actions':self.policy['max_actions']},
                      {'requested_bytes':self.policy['max_total_reclaim_bytes']}):
            m.memory_checkpoint.write(self.cfg,self.state,{**state,**extra})
            self.run_step(at=1090);result=self.run_step(at=1121)
            self.assertEqual(result['status'],'STOPPED_NO_PROGRESS')
            self.assertNotIn('availability_recovery',result)
        self.assertFalse(self.calls)

    def test_expired_enrollment_is_never_renewed_during_recovery(self):
        self.target['expires_at_epoch']=1
        self.pause_without_candidate();self.obs['writable']=True
        self.run_step(at=1090);result=self.run_step(at=1121)
        self.assertEqual(result['status'],'STOPPED_NO_PROGRESS')
        self.assertEqual(self.target['expires_at_epoch'],1);self.assertFalse(self.calls)
