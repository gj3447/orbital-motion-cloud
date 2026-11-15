import copy
import hashlib
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

from scripts import ops, ops_memory_loop as memory


class CompletedTargetReviewTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name);self.path=self.root/'feedback.json';self.lease='a'*32
        self.config={'memory_loop':{'enabled':True,'state_path':str(self.path),'max_actions':32,
            'max_total_reclaim_bytes':2*1024**3,'cooldown_seconds':60,'min_effect_bytes':65536,
            'max_memory_psi_percent':0.1,'max_io_psi_percent':1.0,'max_refault_ratio':0.25,
            'managed_projects':[{'project_id':'b'*20,'labels':['owned-job'],'max_reclaim_bytes':65536,'protected_bytes':1}]}}
        obs={'boot_id':'boot','inode':1,'swap_current_bytes':0,'events':{'oom':0,'oom_kill':0,'low':0},
             'refault_pages':0,'memory_psi':{'some':{'avg10':0}},'io_psi':{'some':{'avg10':0}}}
        later=copy.deepcopy(obs);later['io_psi']['some']['avg10']=9
        self.value={'schema':'omc-memory-feedback/1','status':'STOPPED_GUARD','actions':6,'requested_bytes':160000000,
            'decision':{'action':'HOLD','reason':'Post-reclaim pressure/refault/OOM guard'},'no_progress':0,
            'config_digest':ops.digest({'policy':self.config['memory_loop'],'targets':{}}),'postcheck_pending':True,
            'outcome':{'native':{'status':'REQUESTED'},'violations':[]},'last_after':obs,
            'last_workload':'managed:'+self.lease,'targets_observed':{'managed:'+self.lease:later},'history':[]}
        self.receipt={'id':self.lease,'exit_code':0,'finished_at':'2026-11-10T00:00:00Z','boot_id':'boot',
            'scope_unit':'omc-managed-'+self.lease+'.scope','project':'b'*20,'label':'owned-job'}
        self.guard={'owner':'gj3447/ORCA_SETTING/storage','observed_epoch':time.time(),'leases':[],
            'resource_headroom':{'available_memory_bytes':20,'limits':{'min_available_memory_bytes':12}}}
        self.patch=patch.object(ops,'ROOT',self.root);self.patch.start();self.addCleanup(self.patch.stop)

    def review(self,apply=False):
        self.path.write_text(json.dumps(self.value));sha=hashlib.sha256(self.path.read_bytes()).hexdigest()
        return memory.review_completed_target(self.config,self.path,sha,apply=apply,
                    guard_reader=lambda:self.guard,receipt_reader=lambda _:self.receipt)

    def test_review_preserves_counters_and_makes_no_kernel_request(self):
        with patch.object(ops,'reclaim',side_effect=AssertionError('No kernel write')):
            result=self.review(True)
        value=json.loads(self.path.read_text())
        self.assertEqual(value['status'],'OBSERVED');self.assertFalse(value['postcheck_pending'])
        self.assertEqual((value['actions'],value['requested_bytes']),(6,160000000))
        self.assertFalse(result['review']['budget_reset']);self.assertFalse(result['review']['kernel_effect'])

    def test_dry_review_does_not_change_guard(self):
        self.assertEqual(self.review()['status'],'REVIEW_ELIGIBLE')
        self.assertEqual(json.loads(self.path.read_text())['status'],'STOPPED_GUARD')

    def test_oom_swap_refault_and_uncertainty_stay_latched(self):
        original=copy.deepcopy(self.value)
        changes=[lambda s:s['targets_observed']['managed:'+self.lease]['events'].update(oom=1),
                 lambda s:s['targets_observed']['managed:'+self.lease].update(swap_current_bytes=1),
                 lambda s:s['targets_observed']['managed:'+self.lease].update(refault_pages=1),
                 lambda s:s.update(intent={'unknown':True}),lambda s:s.update(no_progress=3),
                 lambda s:s['outcome'].update(violations=['Protected floor crossed'])]
        for change in changes:
            self.value=copy.deepcopy(original);change(self.value)
            with self.subTest(change=change),self.assertRaises(ValueError):self.review(True)

    def test_receipt_mismatch_failed_job_and_live_lease_are_rejected(self):
        original=copy.deepcopy(self.receipt)
        for key,bad in [('id','c'*32),('exit_code',1),('boot_id','new'),('project','other'),('scope_unit','foreign.scope')]:
            self.receipt=copy.deepcopy(original);self.receipt[key]=bad
            with self.subTest(key=key),self.assertRaises(ValueError):self.review(True)
        self.receipt=original;self.guard['leases']=[{'id':self.lease}]
        with self.assertRaises(ValueError):self.review(True)

    def test_stale_observation_policy_change_and_spent_budget_are_rejected(self):
        self.guard['observed_epoch']-=40
        with self.assertRaises(ValueError):self.review(True)
        self.guard['observed_epoch']=time.time();self.value['actions']=32
        with self.assertRaises(ValueError):self.review(True)
        self.value['actions']=6;self.value['config_digest']='changed'
        with self.assertRaises(ValueError):self.review(True)


if __name__=='__main__':unittest.main()
