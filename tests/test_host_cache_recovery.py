import copy
import errno
import importlib.util
import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

spec=importlib.util.spec_from_file_location('host_budget',Path(__file__).parents[1]/'scripts/proxmox_memory_budget.py')
m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)


class HostCacheRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.root=Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path=self.root/'state.json';self.policy={'fixture':'pinned'}
        self.observation={'boot_id':'boot','inode':1,'limits':{'memory.max':str(40*m.GIB)},
                          'current_bytes':32*m.GIB,'file_bytes':16*m.GIB,'clean_cold_bytes':12*m.GIB,
                          'protected_bytes':21*m.GIB,'swap_bytes':m.GIB,'swap_out_pages':10,
                          'refault_pages':100,'memory_psi':{'some':0,'full':0},'io_psi':{'some':0,'full':0},
                          'events':{'low':0,'oom':0,'oom_kill':0,'oom_group_kill':0}}
        self.calls=[]

    def writer(self,amount,before):
        state=json.loads(self.path.read_text())
        self.assertEqual(state['status'],'APPLYING')
        self.assertEqual(state['intent']['bytes'],amount)
        self.calls.append(amount)
        self.observation['current_bytes']-=amount
        self.observation['file_bytes']-=amount
        return 'REQUESTED'

    def step(self,**changes):
        args=dict(apply=True,at=1000,observer=lambda:copy.deepcopy(self.observation),writer=self.writer)
        args.update(changes)
        return m.cache_step(self.policy,self.path,64*m.MIB,**args)

    def test_plan_has_no_kernel_effect_and_does_not_spend_budget(self):
        result=self.step(apply=False)
        self.assertEqual(result['status'],'PLANNED');self.assertEqual(result['actions'],0)
        self.assertEqual(self.calls,[])

    def test_status_observes_stopped_state_without_rearming_or_writing(self):
        self.step();self.observation['swap_out_pages']+=1
        self.step(at=1030);raw=self.path.read_bytes()
        current=copy.deepcopy(self.observation);current['current_bytes']-=m.GIB
        view=m.cache_status(self.policy,self.path,observer=lambda:current,at=2000)
        self.assertEqual(view['recovery_state']['status'],'STOPPED_GUARD')
        self.assertEqual(view['observation']['current_bytes'],current['current_bytes'])
        self.assertEqual(self.path.read_bytes(),raw)
        self.assertFalse(view['kernel_effect']);self.assertFalse(view['state_changed'])
        self.assertEqual(len(self.calls),1)

    def test_status_does_not_initialize_missing_state_or_accept_racing_state(self):
        view=m.cache_status(self.policy,self.path,observer=lambda:self.observation)
        self.assertIsNone(view['recovery_state']);self.assertFalse(self.path.exists())
        self.step(apply=False)
        def concurrent_change():
            self.path.write_text('{}');return self.observation
        with self.assertRaisesRegex(ValueError,'changed during inspection'):
            m.cache_status(self.policy,self.path,observer=concurrent_change)

    def stopped_swap(self):
        self.step();self.observation['swap_out_pages']+=1
        self.assertEqual(self.step(at=1030)['reason'],'Post-request guard: Swap increased')
        return hashlib.sha256(self.path.read_bytes()).hexdigest()

    def review(self,sha,**kw):
        args=dict(apply=True,observer=lambda:copy.deepcopy(self.observation),
                  sleeper=Mock(),clock=Mock(side_effect=[0,30]))
        args.update(kw)
        return m.review_cache_stop(self.policy,self.path,sha,'owner fixed-input recovery review',**args)

    def test_stable_swap_review_preserves_budget_and_history_without_kernel_effect(self):
        sha=self.stopped_swap();raw=self.path.read_bytes()
        preview=self.review(sha,apply=False)
        self.assertEqual(preview['status'],'REVIEW_ELIGIBLE');self.assertEqual(self.path.read_bytes(),raw)
        result=self.review(sha);state=json.loads(self.path.read_text())
        self.assertEqual(result['status'],'REVIEWED');self.assertEqual(state['actions'],1)
        self.assertEqual(state['requested_bytes'],64*m.MIB);self.assertEqual(len(self.calls),1)
        self.assertEqual(state['reviews'][0]['previous_state_sha256'],sha)
        self.assertEqual(state['reviews'][0]['previous_stop']['status'],'STOPPED_GUARD')
        self.assertEqual(self.step(at=2000)['actions'],2)

    def test_review_rejects_changed_events_ambiguity_budget_or_digest(self):
        for mutate in [lambda s:s.update(status='APPLYING'),lambda s:s.update(intent={'pending':True}),
                       lambda s:s.update(actions=8),lambda s:s.update(reason='Post-request guard: Protection or OOM event')]:
            self.path.unlink(missing_ok=True);self.calls=[];sha=self.stopped_swap()
            state=json.loads(self.path.read_text());mutate(state);self.path.write_text(json.dumps(state))
            sha=hashlib.sha256(self.path.read_bytes()).hexdigest();raw=self.path.read_bytes()
            with self.assertRaises(ValueError):self.review(sha)
            self.assertEqual(self.path.read_bytes(),raw)
        self.path.unlink();sha=self.stopped_swap();raw=self.path.read_bytes()
        self.observation['events']['oom']+=1
        with self.assertRaisesRegex(ValueError,'Protection/OOM'):self.review(sha)
        self.assertEqual(self.path.read_bytes(),raw)
        with self.assertRaisesRegex(ValueError,'changed before review'):self.review('0'*64)

    def test_review_refuses_nonstable_pair_without_mutating_latch(self):
        sha=self.stopped_swap();raw=self.path.read_bytes()
        a=copy.deepcopy(self.observation);b=copy.deepcopy(a);b['swap_out_pages']+=1
        with self.assertRaisesRegex(ValueError,'stabilize'):
            self.review(sha,observer=Mock(side_effect=[a,b]))
        with self.assertRaisesRegex(ValueError,'30-second pair'):
            self.review(sha,clock=Mock(side_effect=[0,29]))
        self.assertEqual(self.path.read_bytes(),raw)

    def test_delayed_psi_review_requires_a_new_stable_low_pressure_window(self):
        self.step();self.observation['io_psi']['some']=2
        self.assertEqual(self.step(at=1030)['reason'],'Post-request guard: PSI pressure')
        sha=hashlib.sha256(self.path.read_bytes()).hexdigest();raw=self.path.read_bytes()
        with self.assertRaisesRegex(ValueError,'pressure'):
            self.review(sha)
        self.assertEqual(self.path.read_bytes(),raw)
        self.observation['io_psi']['some']=0
        result=self.review(sha)
        self.assertEqual(result['status'],'REVIEWED')
        self.assertEqual(result['actions'],1);self.assertEqual(result['requested_bytes'],64*m.MIB)
        self.assertEqual(len(self.calls),1)

    def test_acknowledged_effect_is_accounted_and_next_call_reuses_budget(self):
        first=self.step();self.assertEqual(first['status'],'OBSERVED')
        self.assertEqual(first['requested_bytes'],64*m.MIB)
        second=self.step(at=1030)
        self.assertEqual(second['actions'],2);self.assertEqual(second['requested_bytes'],128*m.MIB)
        self.assertEqual(second['outcome']['causality'],'NOT_ESTABLISHED_CONCURRENT_ACCOUNTING')

    def test_preexisting_uncertain_intent_is_never_replayed(self):
        self.path.write_text(json.dumps({'schema':'omc-host-cache-recovery/1','status':'APPLYING','actions':1,'requested_bytes':64*m.MIB,'intent':{'bytes':64*m.MIB}}))
        result=self.step();self.assertEqual(result['status'],'STOPPED_UNCERTAIN');self.assertTrue(result['intent'])
        self.assertEqual(self.calls,[])

    def test_lost_response_preserves_intent_and_latches(self):
        writer=Mock(side_effect=OSError('response lost'))
        result=self.step(writer=writer)
        self.assertEqual(result['status'],'STOPPED_UNCERTAIN');self.assertIn('intent',result)
        self.step(at=1030,writer=writer);writer.assert_called_once()

    def test_pressure_and_protected_floor_prevent_writes(self):
        for change in ({'memory_psi':{'some':.2}}, {'io_psi':{'some':2}},
                       {'clean_cold_bytes':0}, {'protected_bytes':32*m.GIB}):
            with self.subTest(change=change):
                self.path.unlink(missing_ok=True)
                original=copy.deepcopy(self.observation);self.observation.update(change)
                self.assertEqual(self.step()['status'],'STOPPED_GUARD');self.assertEqual(self.calls,[])
                self.observation=original

    def test_post_request_swap_oom_refault_and_limit_changes_stop_further_effects(self):
        cases=[lambda o:o.update(swap_out_pages=11),lambda o:o.update(swap_bytes=2*m.GIB),
               lambda o:o['events'].update(oom_kill=1),lambda o:o['events'].update(low=1),
               lambda o:o.update(refault_pages=20000),lambda o:o['limits'].update(**{'memory.max':'max'})]
        for change in cases:
            with self.subTest(change=change):
                self.path.unlink(missing_ok=True);original=copy.deepcopy(self.observation)
                def writer(amount,before):
                    result=self.writer(amount,before);change(self.observation);return result
                result=self.step(writer=writer);self.assertEqual(result['status'],'STOPPED_GUARD')
                self.assertTrue(result['outcome']['violations'])
                self.observation=original

    def test_delayed_guard_is_checked_before_next_effect(self):
        self.step();self.observation['events']['oom']=1
        self.assertEqual(self.step(at=1030)['status'],'STOPPED_GUARD');self.assertEqual(len(self.calls),1)

    def test_policy_or_identity_change_is_not_rebound(self):
        self.step(apply=False);self.observation['inode']=2
        self.assertEqual(self.step()['status'],'STOPPED_GUARD');self.assertEqual(self.calls,[])

    def test_cooldown_and_durable_action_budget(self):
        self.step();self.assertEqual(self.step(at=1001)['status'],'STOPPED_GUARD');self.assertEqual(len(self.calls),1)
        self.path.unlink();self.calls=[]
        for n in range(8):self.assertEqual(self.step(at=1000+n*30)['status'],'OBSERVED')
        self.assertEqual(self.step(at=1300)['status'],'BUDGET_REACHED');self.assertEqual(len(self.calls),8)

    def test_three_ineffective_requests_stop(self):
        writer=Mock(return_value='PARTIAL_EAGAIN')
        for at in (1000,1030,1060):result=self.step(at=at,writer=writer)
        self.assertEqual(result['status'],'STOPPED_NO_PROGRESS');self.step(at=1090,writer=writer)
        self.assertEqual(writer.call_count,3)

    def test_payload_is_file_only_and_does_not_change_memory_limits(self):
        (self.root/'memory.current').write_text(str(4*m.GIB))
        (self.root/'memory.max').write_text(str(8*m.GIB))
        (self.root/'memory.reclaim').touch()
        before={'inode':self.root.stat().st_ino,'protected_bytes':3*m.GIB}
        self.assertEqual(m.reclaim_cache(self.root,m.MIB,before),'REQUESTED')
        self.assertEqual((self.root/'memory.reclaim').read_text(),f'{m.MIB} swappiness=0')
        self.assertEqual((self.root/'memory.max').read_text(),str(8*m.GIB))
        with patch.object(m.os,'write',side_effect=OSError(errno.EAGAIN,'partial')):
            self.assertEqual(m.reclaim_cache(self.root,m.MIB,before),'PARTIAL_EAGAIN')

    def test_invalid_request_or_counter_is_rejected(self):
        for amount in (True,0,-1,257*m.MIB):
            with self.subTest(amount=amount),self.assertRaises(ValueError):
                m.cache_step(self.policy,self.path,amount)
        self.path.write_text(json.dumps({'schema':'omc-host-cache-recovery/1','status':'READY','actions':-1,'requested_bytes':0}))
        with self.assertRaises(ValueError):self.step()
