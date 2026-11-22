import copy
import unittest

from scripts import mobility_compare as m

A=m.PINNED_ARCHIVE


class LedgerTests(unittest.TestCase):
    def fresh(self):
        return {'budget':dict(m.BUDGET),'attempts':[]}

    def test_five_attempts_across_routes_then_stop(self):
        ledger=self.fresh();settled={}
        for i,node in enumerate(['windows-metahumo-wsl','inspect-eval-01','inspect-eval-01','inspect-eval-01','windows-metahumo-wsl']):
            ledger=m.reserve(ledger,'r%d'%i,node,A,settled=settled);settled['r%d'%i]=50
        with self.assertRaisesRegex(ValueError,'attempts exhausted'):m.reserve(ledger,'r5','inspect-eval-01',A,settled=settled)

    def test_first_budget_only_narrows(self):
        ledger={'budget':dict(m.FIRST_BUDGET),'attempts':[{'runId':'r0','node':'n','archiveSha256':A}]}
        self.assertEqual(m.reserve(ledger,'r1','n',A,settled={'r0':40})['budget'],m.BUDGET)
        wider={'budget':dict(m.FIRST_BUDGET,maxAttempts=9),'attempts':[]}
        with self.assertRaisesRegex(ValueError,'budget changed'):m.reserve(wider,'r1','n',A,settled={})

    def rec(self, key, node, total, state='PASS'):
        return {'runId':key,'node':node,'status':'SUCCEEDED','taskState':state,'coordinatorSeconds':{'total':total}}

    def test_decision_needs_both_pairs_and_keeps_negative_gains(self):
        wsl,ev='windows-metahumo-wsl','inspect-eval-01'
        warm=self.rec(m.THRESHOLD['warmup'],ev,900)
        fast=[self.rec('a1',wsl,100),warm,self.rec('b1',ev,80),self.rec('b2',ev,85),self.rec('a2',wsl,100)]
        self.assertEqual(m.decide(fast)['decision'],'ADOPT_CANDIDATE')
        # One pair at 5%: below the 10% floor, so the baseline is held.
        mixed=[self.rec('a1',wsl,100),warm,self.rec('b1',ev,80),self.rec('b2',ev,95),self.rec('a2',wsl,100)]
        result=m.decide(mixed);self.assertEqual(result['decision'],'HOLD_BASELINE')
        slow=m.decide([self.rec('a1',wsl,100),warm,self.rec('b1',ev,130),self.rec('b2',ev,120),self.rec('a2',wsl,100)])
        self.assertEqual([p['rawGainSeconds'] for p in slow['pairs']],[-30,-20])
        with self.assertRaisesRegex(ValueError,'pass its output'):m.decide([self.rec('a1',wsl,100),warm,self.rec('b1',ev,1,'FAIL'),self.rec('b2',ev,1),self.rec('a2',wsl,100)])
        with self.assertRaisesRegex(ValueError,'A-B-B-A'):m.decide([self.rec('a1',wsl,100),self.rec('b1',ev,80),self.rec('a2',wsl,100),self.rec('b2',ev,80)])

    def test_uncertain_attempt_blocks_the_next_instead_of_retrying(self):
        ledger=m.reserve(self.fresh(),'r0','inspect-eval-01',A,settled={})
        with self.assertRaisesRegex(ValueError,'Reconcile'):m.reserve(ledger,'r1','inspect-eval-01',A,settled={'r0':None})
        # The same run ID resumes its own reservation without spending another attempt.
        self.assertEqual(len(m.reserve(copy.deepcopy(ledger),'r0','inspect-eval-01',A,settled={})['attempts']),1)

    def test_seconds_budget_and_identity_are_enforced(self):
        ledger=self.fresh();settled={}
        # A further attempt is admitted only if its full timeout still fits the total.
        ledger=m.reserve(ledger,'r0','n',A,settled=settled);settled['r0']=700
        with self.assertRaisesRegex(ValueError,'seconds exhausted'):m.reserve(ledger,'r2','n',A,settled=settled)
        with self.assertRaisesRegex(ValueError,'input changed'):m.reserve(ledger,'r0','other',A,settled=settled)
        changed=self.fresh();changed['budget']['maxAttempts']=9
        with self.assertRaisesRegex(ValueError,'budget changed'):m.reserve(changed,'x','n',A,settled={})


    def test_round_two_uses_its_own_budget_and_order(self):
        wsl,ev='windows-metahumo-wsl','inspect-eval-01';order=m.THRESHOLD2['order']
        ledger={'budget':dict(m.BUDGET2),'attempts':[]};settled={}
        for key,node in zip(order,[wsl,ev,ev,wsl]):
            ledger=m.reserve(ledger,key,node,A,settled=settled,budget=m.BUDGET2);settled[key]=100
        with self.assertRaisesRegex(ValueError,'attempts exhausted'):m.reserve(ledger,'extra',ev,A,settled=settled,budget=m.BUDGET2)
        runs=[self.rec(k,n,100 if n==wsl else 120) for k,n in zip(order,[wsl,ev,ev,wsl])]
        self.assertEqual(m.decide(runs,m.THRESHOLD2)['decision'],'HOLD_BASELINE')
        runs[1]['runId']='other'
        with self.assertRaisesRegex(ValueError,'order differs'):m.decide(runs,m.THRESHOLD2)

if __name__=='__main__':
    unittest.main()
