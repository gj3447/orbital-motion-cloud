import contextlib
import datetime as dt
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from scripts.ailab_import import atomic,read
from scripts.ailab_runtime import automation_health,MAX_SUCCESS_AGE,supervise
from deploy.run_ailab_sync import readiness


def timestamp(value):return dt.datetime.fromtimestamp(value,dt.timezone.utc).isoformat()


class AutomationAdversarialTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.root=Path(self.temp.name)
        self.config={'store':str(self.root/'bulk'),'automation_control':str(self.root/'admission.json')}
        self.at=200000
        self.success={'status':'COLLECTION_READY','finished_at':timestamp(self.at-60),'consecutive_failures':0}

    def tearDown(self):self.temp.cleanup()

    def health(self,cycle=None,admission=None):
        return automation_health(self.config,cycle=self.success if cycle is None else cycle,
                                 admission={} if admission is None else admission,at=self.at)

    def test_old_pass_does_not_certify_current_automation(self):
        cycle={**self.success,'finished_at':timestamp(self.at-MAX_SUCCESS_AGE-1)}
        self.assertFalse(self.health(cycle)['healthy'])
        self.assertEqual(self.health(cycle)['status'],'STALE')
        self.assertTrue(self.health()['healthy'])

    def test_future_success_is_not_fresh(self):
        self.assertEqual(self.health({**self.success,'finished_at':timestamp(self.at+60)})['status'],'INVALID_SUCCESS_TIME')

    def test_failed_native_final_accounting_overrides_child_success(self):
        admission={'status':'FAILED','started_at':timestamp(self.at-100),'finished_at':timestamp(self.at-10),
                   'admitted':True,'reason':'final byte budget exceeded'}
        result=self.health(admission=admission)
        self.assertFalse(result['healthy']);self.assertEqual(result['status'],'EXECUTION_FAILED')

    def test_older_failure_does_not_override_later_success(self):
        admission={'status':'FAILED','started_at':timestamp(self.at-200),'finished_at':timestamp(self.at-100)}
        self.assertTrue(self.health(admission=admission)['healthy'])

    def test_dead_supervisor_is_not_running(self):
        admission={'status':'WAITING','started_at':timestamp(self.at-10),'process':{'pid':123,'start_ticks':'old','boot_id':'old'}}
        with patch('scripts.ailab_runtime.process_identity',return_value=None):
            self.assertEqual(self.health(admission=admission)['status'],'INTERRUPTED')

    def test_pre_admission_quota_refusal_counts_and_pauses_without_bulk_writes(self):
        event={'schema':'storage-job-receipt/v1','id':'fixture','exit_code':125,'reason':'Project managed-storage cap reached','child_pid':None}
        cmd=[sys.executable,'-c','import sys;print('+repr(json.dumps(event))+');sys.exit(125)']
        with contextlib.redirect_stdout(io.StringIO()):
            for attempt in range(3):self.assertEqual(supervise(cmd,self.config),125)
        control=read(self.config['automation_control'])
        self.assertEqual(control['consecutive_failures'],3);self.assertFalse(control['admitted'])
        self.assertFalse((self.root/'bulk').exists())
        self.assertEqual(readiness(self.config,self.success)['status'],'PAUSED_AFTER_THREE_ADMISSION_FAILURES')
        self.assertTrue(readiness(self.config,self.success,resume=True)['ready'])

    def test_resource_wait_timeout_keeps_native_reason(self):
        event={'schema':'storage-admission-wait/v1','status':'WAITING','reason':'memory-reserve','request_id':'fixture'}
        cmd=[sys.executable,'-c','import sys;print('+repr(json.dumps(event))+');print("storage-guard: refused: Admission wait timed out; no command was started");sys.exit(125)']
        with contextlib.redirect_stdout(io.StringIO()):supervise(cmd,self.config)
        control=read(self.config['automation_control'])
        self.assertEqual(control['request_id'],'fixture');self.assertIn('no command was started',control['reason'])
        self.assertEqual(control['status'],'FAILED')

    def test_success_resets_outer_failure_counter(self):
        atomic(Path(self.config['automation_control']),{'status':'FAILED','consecutive_failures':2,'reason':'quota'})
        cmd=[sys.executable,'-c','print("proxmox-scratch: tier=bulk budget=1024 artifacts=fixture")']
        with contextlib.redirect_stdout(io.StringIO()):self.assertEqual(supervise(cmd,self.config),0)
        result=read(self.config['automation_control'])
        self.assertEqual(result['status'],'SUCCEEDED');self.assertEqual(result['consecutive_failures'],0)
        self.assertTrue(result['admitted'])

    def test_missing_runner_is_visible_and_counted(self):
        with contextlib.redirect_stdout(io.StringIO()):self.assertEqual(supervise([str(self.root/'absent')],self.config),130)
        self.assertEqual(read(self.config['automation_control'])['consecutive_failures'],1)
        self.assertEqual(read(self.config['automation_control'])['status'],'INTERRUPTED')

    def test_pause_condition_does_not_rewrite_control_receipt(self):
        p=Path(self.config['automation_control']);atomic(p,{'consecutive_failures':3,'reason':'quota'})
        before=p.read_bytes();self.assertFalse(readiness(self.config,{})['ready']);self.assertEqual(p.read_bytes(),before)

    def test_crashed_supervisor_counts_toward_readonly_pause(self):
        p=Path(self.config['automation_control'])
        atomic(p,{'status':'RUNNING','consecutive_failures':2,'process':{'pid':123,'start_ticks':'old','boot_id':'old'}})
        before=p.read_bytes()
        with patch('scripts.ailab_runtime.process_identity',return_value=None):
            self.assertEqual(readiness(self.config,{})['status'],'PAUSED_AFTER_THREE_ADMISSION_FAILURES')
        self.assertEqual(p.read_bytes(),before)

    def test_stage_growth_budgets_do_not_double_spend_admitted_budget(self):
        from deploy.run_ailab_sync import phase_budgets,GIB
        for total in (4*GIB,12*GIB,16*GIB,40*GIB,64*GIB):
            stages=phase_budgets(total)
            self.assertTrue(all(value>=0 for value in stages.values()))
            self.assertLessEqual(sum(stages.values()),total)
        current=122108465152;cap=128*GIB
        self.assertGreater(current+16*GIB,cap)
        self.assertLessEqual(current+12*GIB,cap)

    def test_existing_live_supervisor_cannot_be_duplicated_even_by_resume(self):
        identity={'pid':123,'start_ticks':'same','boot_id':'same'}
        atomic(Path(self.config['automation_control']),{'status':'WAITING','process':identity})
        with patch('deploy.run_ailab_sync.process_identity',return_value=identity):
            self.assertEqual(readiness(self.config,{},resume=True)['status'],'COLLECTION_ALREADY_RUNNING')

    def test_retained_data_changes_reduce_advisory_growth_without_raising_quota(self):
        from deploy.run_ailab_sync import fit_refresh_budget,GIB
        result=fit_refresh_budget(12*GIB,119*GIB,128*GIB)
        self.assertEqual(result['planned_bytes'],8*GIB)
        self.assertTrue(result['fits_observed_headroom'])
        exhausted=fit_refresh_budget(12*GIB,125*GIB,128*GIB)
        self.assertFalse(exhausted['fits_observed_headroom'])
        self.assertEqual(exhausted['project_cap_bytes'],128*GIB)

    def test_refresh_fits_existing_four_gib_phase_contract(self):
        from deploy.run_ailab_sync import fit_refresh_budget,phase_budgets,GIB
        result=fit_refresh_budget(12*GIB,123*GIB,128*GIB)
        self.assertEqual(result['planned_bytes'],4*GIB)
        self.assertTrue(result['fits_observed_headroom'])
        self.assertLessEqual(sum(phase_budgets(result['planned_bytes']).values()),result['planned_bytes'])
        self.assertEqual(result['project_cap_bytes'],128*GIB)
        exhausted=fit_refresh_budget(12*GIB,125*GIB,128*GIB)
        self.assertEqual(exhausted['planned_bytes'],4*GIB)
        self.assertFalse(exhausted['fits_observed_headroom'])

    def test_small_refresh_preserves_room_for_registered_database_and_worktree_sizes(self):
        from deploy.run_ailab_sync import phase_budgets,GIB
        for total in (4*GIB,5*GIB,7*GIB):
            with self.subTest(total=total):
                stages=phase_budgets(total)
                self.assertGreaterEqual(stages['databases'],795718339)
                self.assertGreaterEqual(stages['worktrees'],1628098560)
                self.assertEqual(sum(stages.values()),total)
                self.assertTrue(all(n>0 for n in stages.values()))

    def test_refresh_uses_only_its_current_native_project_cap(self):
        from deploy.run_ailab_sync import observed_project_cap,fit_refresh_budget,GIB
        policy={'owner':'fixture','project_cap_bytes':128*GIB}
        observation={'schema':'storage-jobs/v1','owner':'fixture','observed_epoch':1000,
                     'default_project_cap_bytes':128*GIB,'project_storage_caps':{'a'*20:192*GIB}}
        cap=observed_project_cap(policy,'a'*20,observation,at=1001)
        self.assertEqual(cap,192*GIB)
        self.assertEqual(fit_refresh_budget(12*GIB,126*GIB,cap)['planned_bytes'],12*GIB)
        self.assertEqual(observed_project_cap(policy,'b'*20,observation,at=1001),128*GIB)
        observation.pop('project_storage_caps');observation.pop('default_project_cap_bytes')
        self.assertEqual(observed_project_cap(policy,'a'*20,observation,at=1001),128*GIB)

    def test_refresh_rejects_foreign_stale_and_malformed_native_policy(self):
        from deploy.run_ailab_sync import observed_project_cap,GIB
        policy={'owner':'fixture','project_cap_bytes':128*GIB}
        original={'schema':'storage-jobs/v1','owner':'fixture','observed_epoch':1000}
        for change in ({'owner':'foreign'},{'observed_epoch':1},{'observed_epoch':1002},
                       {'observed_epoch':float('nan')},{'observed_epoch':True},
                       {'project_storage_caps':[]},{'project_storage_caps':{'a'*20:True}},
                       {'default_project_cap_bytes':0}):
            with self.subTest(change=change),self.assertRaises(ValueError):
                observed_project_cap(policy,'a'*20,{**original,**change},at=1001)

    def test_child_success_waits_for_native_final_accounting(self):
        identity={'pid':123,'start_ticks':'same','boot_id':'same'}
        admission={'status':'RUNNING','started_at':timestamp(self.at-100),'process':identity}
        with patch('scripts.ailab_runtime.process_identity',return_value=identity):
            result=self.health(admission=admission)
        self.assertFalse(result['healthy']);self.assertEqual(result['status'],'FINALIZING');self.assertTrue(result['admission_live'])

    def test_dead_supervisor_after_child_success_is_not_fresh(self):
        admission={'status':'RUNNING','started_at':timestamp(self.at-100),'process':{'pid':123,'start_ticks':'old','boot_id':'old'}}
        with patch('scripts.ailab_runtime.process_identity',return_value=None):
            result=self.health(admission=admission)
        self.assertFalse(result['healthy']);self.assertEqual(result['status'],'INTERRUPTED')
