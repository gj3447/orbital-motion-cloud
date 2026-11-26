import copy
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts import mobility_compare as m

A=m.PINNED_ARCHIVE


class LedgerTests(unittest.TestCase):
    def wsl_calibration_fixture(self):
        route = m.WSL_ROUTE
        order = m.WSL_CALIBRATION['order']
        catalog = {
            'authority': 'OWNER_LOCAL_CONFIGURATION',
            'programs': {m.PROGRAM: {'timeout_seconds': 1200, 'max_disk_bytes': 2**31}},
            'nodes': {
                route: {
                    'uid': 'host:windows-metahumo-wsl',
                    'physical_host_uid': 'host:windows-metahumo',
                    'authority': 'Dimension Walker',
                    'adapter': 'cluster-job',
                    'runner_sha256': '1' * 64,
                    'policy_sha256': '2' * 64,
                    'python_sha256': '3' * 64,
                    'disk_request_version': 1,
                    'max_run_bytes': 2**31,
                },
            },
        }
        catalog['nodes']['inspect-eval-01'] = {
            **catalog['nodes'][route],
            'uid': 'host:inspect-eval-01',
            'physical_host_uid': 'host:proxmox',
        }
        metadata = {
            'baseCommit': 'c' * 40,
            'candidateDigest': 'a' * 64,
            'files': {'browser-runtime/package-lock.json': 'b' * 64},
        }
        input_sha = m.launch.digest({'archive_sha256': A, 'revision': metadata['baseCommit']})
        bounded = m.validation_catalog(catalog)
        profile = {
            'host_uid': bounded['nodes'][route]['uid'],
            'policy_sha256': '2' * 64,
            'runner_sha256': '1' * 64,
            'python_sha256': '3' * 64,
            'program_sha256': m.launch.digest(bounded['programs'][m.PROGRAM]),
            'execution_binding_sha256': m.launch.execution_binding(bounded, m.PROGRAM, route),
            'memory_bytes': m.MEMORY_BYTES,
            'disk_bytes': 1024**3,
            'timeout_seconds': 1200,
            'input_sha256': input_sha,
            'revision': metadata['baseCommit'],
            'runtime_lock_sha256': 'b' * 64,
        }
        runs, attempts, proofs = [], [], {}
        for offset, (key, total) in enumerate(zip(order, (100, 106))):
            item = self.rec(key, route, total)
            item.update(
                schema='omc-d05-attempt/1',
                archiveSha256=A,
                candidateDigest=metadata['candidateDigest'],
                physicalHost=catalog['nodes'][route]['physical_host_uid'],
                nativeElapsedSeconds=1.0,
                startedAtEpoch=1000 + offset * 300,
            )
            runs.append(item)
            attempts.append({'runId': key, 'node': route, 'archiveSha256': A})
            proofs[key] = {
                'status': 'HISTORICAL_VERIFIED',
                'run_id': key,
                'host_uid': catalog['nodes'][route]['uid'],
                'archive_sha256': A,
                'candidate_digest': metadata['candidateDigest'],
                'native_elapsed_seconds': 1.0,
                'execution_profile': dict(profile),
            }
        ledger = {'budget': dict(m.WSL_BUDGET), 'attempts': attempts}
        def plan(current, program, memory, on=None):
            return {'status': 'READY', 'program': program, 'selected': on}
        loaded = []
        def load(path):
            path = Path(path)
            loaded.append(path.name)
            if path.name == m.ROUNDS['3']['ledger']:
                return ledger
            key = path.stem
            return next(run for run in runs if run['runId'] == key)
        return catalog, metadata, ledger, runs, proofs, plan, load, loaded

    def test_wsl_calibration_requires_two_ordered_samples_and_excludes_holdout(self):
        catalog, metadata, ledger, runs, proofs, plan, load, loaded = self.wsl_calibration_fixture()
        holdout = self.rec('prospective-holdout', m.WSL_ROUTE, 999)
        runs.append(holdout)
        original = m.verified_runs
        def verified(records, *args, **kwargs):
            return original(records, *args, **kwargs, auditor=lambda run, artifacts: proofs[run.name])
        with patch.object(m, 'hoh_package', return_value=(metadata, None)), \
                patch.object(m.launch, 'load', side_effect=load), \
                patch.object(m.launch, 'plan', side_effect=plan), \
                patch.object(m, 'verified_runs', side_effect=verified):
            result = m.plan_from_wsl_calibration(catalog)
        timing = result['timing_feedback']['routes'][m.WSL_ROUTE]
        self.assertEqual(result['selection']['decision'], 'FIXED_ROUTE_CALIBRATED')
        self.assertEqual(timing['source_runs'], m.WSL_CALIBRATION['order'])
        self.assertEqual(timing['forecast_seconds']['total'], 103)
        self.assertEqual(timing['retrospective']['actual_minus_predicted_seconds']['total'], 6)
        self.assertNotIn(holdout['runId'], result['selection']['source_runs'])
        self.assertNotIn(holdout['runId'], timing['source_runs'])
        self.assertNotIn(holdout['runId'] + '.json', loaded)

    def test_wsl_calibration_rejects_wrong_route_or_order(self):
        catalog, metadata, ledger, runs, proofs, plan, load, _ = self.wsl_calibration_fixture()
        original = m.verified_runs
        def invoke():
            return original(runs, ledger, catalog, m.WSL_CALIBRATION, m.WSL_BUDGET,
                            fixed_route=m.WSL_ROUTE, package=lambda: (metadata, None),
                            auditor=lambda run, artifacts: proofs[run.name])
        runs[1]['node'] = 'inspect-eval-01'
        runs[1]['physicalHost'] = 'host:proxmox'
        ledger['attempts'][1]['node'] = 'inspect-eval-01'
        proofs[runs[1]['runId']]['host_uid'] = 'host:inspect-eval-01'
        proofs[runs[1]['runId']]['execution_profile']['host_uid'] = 'host:inspect-eval-01'
        with self.assertRaisesRegex(ValueError, 'route'):
            invoke()
        catalog, metadata, ledger, runs, proofs, plan, load, _ = self.wsl_calibration_fixture()
        ledger['attempts'].reverse()
        with self.assertRaisesRegex(ValueError, 'ledger identity'):
            invoke()

    def test_wsl_calibration_holds_when_current_profile_changes(self):
        catalog, metadata, ledger, runs, proofs, plan, load, _ = self.wsl_calibration_fixture()
        catalog['nodes'][m.WSL_ROUTE]['policy_sha256'] = '4' * 64
        original = m.verified_runs
        def verified(records, *args, **kwargs):
            return original(records, *args, **kwargs, auditor=lambda run, artifacts: proofs[run.name])
        with patch.object(m, 'hoh_package', return_value=(metadata, None)), \
                patch.object(m.launch, 'load', side_effect=load), \
                patch.object(m.launch, 'plan', side_effect=plan), \
                patch.object(m, 'verified_runs', side_effect=verified):
            result = m.plan_from_wsl_calibration(catalog)
        timing = result['timing_feedback']['routes'][m.WSL_ROUTE]
        self.assertEqual(result['selection']['decision'], 'HOLD_UNCALIBRATED')
        self.assertFalse(result['selection']['measurement_applicable'])
        self.assertIsNone(timing['forecast_seconds'])
        self.assertIn('policy_sha256', timing['changed_fields'])

    def test_single_route_budget_is_separate_and_shrinks_only_job_disk(self):
        self.assertEqual(len(m.WSL_CALIBRATION['order']), m.WSL_BUDGET['maxAttempts'])
        self.assertTrue(set(m.WSL_CALIBRATION['order']).isdisjoint(m.THRESHOLD2['order']))
        original = {'programs': {m.PROGRAM: {'max_disk_bytes': 2 * 1024**3}}}
        bounded = m.validation_catalog(original)
        self.assertEqual(bounded['programs'][m.PROGRAM]['max_disk_bytes'],1024**3)
        self.assertEqual(original['programs'][m.PROGRAM]['max_disk_bytes'],2 * 1024**3)
        self.assertEqual(m.validation_catalog(bounded),bounded)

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
        return {'runId':key,'node':node,'status':'SUCCEEDED','taskState':state,
                'coordinatorSeconds':{'stage':0,'execute':total,'collect':0,'total':total}}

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

    def measured_round(self, candidate_totals=(120, 124)):
        wsl, vm = m.THRESHOLD2['baseline'], m.THRESHOLD2['candidate']
        nodes = [wsl, vm, vm, wsl]
        order = m.THRESHOLD2['order']
        catalog = {
            'authority': 'OWNER_LOCAL_CONFIGURATION',
            'programs': {m.PROGRAM: {'timeout_seconds': 1200, 'max_disk_bytes': 2**31}},
            'nodes': {
                node: {'uid': 'node:'+node, 'physical_host_uid': 'host:'+node,
                       'authority': 'Dimension Walker', 'adapter': 'cluster-job',
                       'runner_sha256': '1'*64, 'policy_sha256': '2'*64, 'python_sha256': '3'*64,
                       'disk_request_version': 1, 'max_run_bytes': 2**31}
                for node in (wsl, vm)
            },
        }
        meta = {'baseCommit':'c'*40, 'candidateDigest':'a'*64, 'files':{'browser-runtime/package-lock.json':'b'*64}}
        input_digest = m.launch.digest({'revision':meta['baseCommit'], 'archive_sha256':A})
        runs, attempts, proofs = [], [], {}
        for index, (key, node, seconds) in enumerate(zip(order,nodes,(100,*candidate_totals,106))):
            item = self.rec(key,node,seconds)
            item.update(schema='omc-d05-attempt/1',archiveSha256=A,candidateDigest=meta['candidateDigest'],
                        physicalHost='host:'+node,nativeElapsedSeconds=1.0,startedAtEpoch=1000 + 300*index)
            runs.append(item)
            attempts.append({'runId':key,'node':node,'archiveSha256':A})
            profile = {k:catalog['nodes'][node][k] for k in ('policy_sha256','runner_sha256','python_sha256')}
            profile.update(host_uid='node:'+node, input_sha256=input_digest, revision=meta['baseCommit'],
                           runtime_lock_sha256='b'*64, disk_bytes=2**31, timeout_seconds=1200,
                           memory_bytes=m.MEMORY_BYTES, program_sha256=m.launch.digest(catalog['programs'][m.PROGRAM]),
                           execution_binding_sha256=m.launch.execution_binding(catalog,m.PROGRAM,node))
            proofs[key] = {'status':'HISTORICAL_VERIFIED', 'run_id':key, 'host_uid':'node:'+node,
                           'archive_sha256':A,'candidate_digest':meta['candidateDigest'],
                           'native_elapsed_seconds':1.0, 'execution_profile':profile}
        ledger = {'budget':dict(m.BUDGET2), 'attempts':attempts}
        def check(planner=None):
            if planner is None:
                planner = lambda catalog,program,memory,on: {'status':'READY','program':program,'selected':on}
            return m.next_plan(runs,ledger,catalog,m.THRESHOLD2,m.BUDGET2,planner,
                               package=lambda:(meta,None), auditor=lambda run,artifacts:proofs[run.name])
        return check,catalog,runs,proofs

    def test_next_plan_consumes_settled_comparison_and_backtests_without_future_data(self):
        check,_,_,_ = self.measured_round()
        result = check()
        wsl = m.THRESHOLD2['baseline']
        self.assertEqual(result['selection']['source_runs'],m.THRESHOLD2['order'])
        self.assertEqual((result['selection']['decision'],result['plan']['selected']),('HOLD_BASELINE',wsl))
        timing = result['timing_feedback']['routes'][wsl]
        self.assertEqual(timing['status'],'MATCHED')
        self.assertEqual(timing['retrospective']['predicted_seconds']['total'],100)
        self.assertEqual(timing['retrospective']['actual_minus_predicted_seconds']['total'],6)
        self.assertEqual(timing['forecast_seconds']['total'],103)
        phases = timing['phase_attestations']
        self.assertEqual(len(phases), 2)
        self.assertTrue(all(item['verification']['status'] == 'ATTESTED_IN_OWNER_EXECUTION' for item in phases))
        self.assertEqual(phases[0]['coordinator_seconds']['total'], 100)

    def test_next_plan_adopts_only_a_passing_compatible_challenger(self):
        check,catalog,_,_ = self.measured_round((80,80))
        vm = m.THRESHOLD2['candidate']
        self.assertEqual(check()['plan']['selected'],vm)
        catalog['nodes'][vm]['runner_sha256'] = '4'*64
        result = check()
        self.assertEqual(result['selection']['historical_decision'],'ADOPT_CANDIDATE')
        self.assertEqual(result['selection']['decision'],'HOLD_UNCALIBRATED')
        self.assertEqual(result['plan']['selected'],m.THRESHOLD2['baseline'])
        self.assertIsNone(result['timing_feedback']['routes'][vm]['forecast_seconds'])
        self.assertIn('runner_sha256',result['timing_feedback']['routes'][vm]['changed_fields'])

    def test_no_timing_transfer_for_missing_mixed_or_nonsequential_history(self):
        vm = m.THRESHOLD2['candidate']
        for case,reason in [('legacy','PROFILE_UNAVAILABLE'),('mixed','MIXED_HISTORICAL_PROFILES'),
                            ('overlap','HISTORICAL_RUNS_OVERLAP'),('unstamped','HISTORICAL_TIME_UNAVAILABLE')]:
            check,_,runs,proofs = self.measured_round()
            with self.subTest(case=case):
                if case=='legacy': del proofs[runs[1]['runId']]['execution_profile']
                if case=='mixed': proofs[runs[2]['runId']]['execution_profile']['browser_sha256'] = 'other'
                if case=='overlap': runs[2]['startedAtEpoch'] = runs[1]['startedAtEpoch'] + 1
                if case=='unstamped': del runs[2]['startedAtEpoch']
                route = check()['timing_feedback']['routes'][vm]
                self.assertEqual(route['status'],reason)
                self.assertIsNone(route['retrospective'])
                self.assertIsNone(route['forecast_seconds'])

    def test_route_timing_preserves_audit_gap_as_unavailable(self):
        check,_,runs,proofs = self.measured_round()
        original = m.verified_runs
        def without_attestation(records, *args, **kwargs):
            kwargs.pop('auditor', None)
            result = original(records, *args, **kwargs, auditor=lambda run, artifacts: proofs[run.name])
            return [{**row, 'phase_attestation': None} for row in result]
        with patch.object(m, 'verified_runs', side_effect=without_attestation):
            route = check()['timing_feedback']['routes'][m.THRESHOLD2['baseline']]
        self.assertEqual(route['status'], 'PHASE_ATTESTATION_UNAVAILABLE')
        self.assertIsNone(route['forecast_seconds'])

    def test_next_plan_rejects_changed_archive_candidate_host_or_duration(self):
        for field,value,error in [('archiveSha256','0'*64,'identity'),('candidateDigest','b'*64,'identity'),
                                  ('physicalHost','host:other','physical host'),
                                  ('nativeElapsedSeconds',float('nan'),'positive-duration'),
                                  ('coordinatorSeconds',{'stage':0,'execute':100,'collect':0,'total':10},'total differs')]:
            check,_,runs,_ = self.measured_round()
            runs[0][field] = value
            with self.subTest(field=field), self.assertRaisesRegex(ValueError,error):
                check()

    def test_next_plan_rejects_incomplete_round_one(self):
        with self.assertRaisesRegex(ValueError,'fixed order'):
            m.next_plan([],{'budget':dict(m.BUDGET),'attempts':[]},{'nodes':{}},m.THRESHOLD,m.BUDGET,
                        package=lambda:({'candidateDigest':'a'*64},None),auditor=lambda *args:{})

if __name__=='__main__':
    unittest.main()
