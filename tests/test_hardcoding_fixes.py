"""Regression contracts for the adversarial audit fixes; no live owner effects."""
import copy
import hashlib
import json
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

from scripts import program_launch as launch, cluster_owner, cluster_job, fleet_nodes
from scripts import resource_selection as selection
from tests.adversarial_hardcoding import cluster_catalog, cluster_record, cluster_reply
from tests.test_program_launch import catalog, probe, planning
from tests.test_resource_selection import policy, contexts, sample, OFFERS


class SelectionCompatibilityTests(unittest.TestCase):
    def test_original_v1_golden_verifies_without_rewriting(self):
        raw=(Path(__file__).parent/'fixtures/resource-selection-v1.json').read_bytes()
        original=json.loads(raw);before=selection.digest(original)
        self.assertEqual(original['schema'],'omc-resource-selection/1')
        self.assertEqual(selection.verify_decision(original,OFFERS)['offer'],'far')
        self.assertEqual(selection.digest(original),before)
        contexts={row['offer']:row['context'] for row in original['candidates']}
        rebuilt=selection.select(original['policy'],OFFERS,contexts,original['outcomes'],
            requester=original['requester'],cap=original['cap'],now=original['evaluated_at_epoch'],decision_version=1)
        self.assertEqual(rebuilt,original)

    def test_v2_roundtrip_and_bound_history_survive_liveness_refresh(self):
        p=policy();history=[sample(p,elapsed=50000)]
        for row in p['profiles']:
            row.update(observed_at_epoch=110,ttl_seconds=200)
        result=selection.select(p,OFFERS,contexts(),history,requester='requester',cap=100,now=111)
        self.assertEqual(result['schema'],'omc-resource-selection/2')
        self.assertEqual(result['selected'],'far')
        self.assertEqual(result['candidates'][0]['timing_evidence'],['run:one'])
        self.assertEqual(selection.verify_decision(result,OFFERS)['offer'],'far')

    def test_old_hash_only_outcome_needs_original_profile_for_promotion(self):
        p=policy();original=copy.deepcopy(p['profiles'][0]);old=sample(p,elapsed=50000)
        old.pop('timing_profile');old.pop('timing_profile_digest')
        for row in p['profiles']:row['observed_at_epoch']=110
        def choose(row):return selection.select(p,OFFERS,contexts(),[row],requester='requester',cap=100,now=111)
        self.assertEqual(choose(old)['candidates'][0]['timing_evidence'],[])
        self.assertEqual(choose(selection.bind_timing_sample(old,original))['candidates'][0]['timing_evidence'],['run:one'])
        self.assertNotIn('timing_profile',old)
        with self.assertRaises(ValueError):selection.bind_timing_sample(old,p['profiles'][0])

    def test_revision_and_cost_changes_do_not_reuse_old_timing(self):
        original=policy();history=[sample(original,elapsed=50000)]
        for field in ('source','costs_ms'):
            p=copy.deepcopy(original)
            if field=='source':p['profiles'][0]['source']['revision']='2'
            else:p['profiles'][0]['costs_ms']['execute']+=1
            d=selection.select(p,OFFERS,contexts(),history,requester='requester',cap=100,now=102)
            self.assertEqual(d['candidates'][0]['timing_evidence'],[])

    def test_forged_stable_hash_and_snapshot_are_rejected(self):
        for field in ('timing_profile_digest','timing_profile'):
            p=policy();row=sample(p)
            if field=='timing_profile_digest':row[field]='f'*64
            else:row[field]['costs_ms']['execute']=0
            with self.assertRaises(ValueError):
                selection.select(p,OFFERS,contexts(),[row],requester='requester',cap=100,now=102)


class LaunchBindingTests(unittest.TestCase):
    def test_owner_and_gateway_changes_invalidate_binding(self):
        c=catalog();baseline=launch.execution_binding(c,'hash')
        for alias,field,value in [('dev-01','max_job_bytes',123),('delltower','source_ref','fixture:changed')]:
            changed=copy.deepcopy(c);changed['nodes'][alias][field]=value
            self.assertNotEqual(launch.execution_binding(changed,'hash'),baseline)
        changed=copy.deepcopy(c)
        changed['nodes']['unrelated']={'uid':'host:unrelated','adapter':'connect-only'}
        self.assertEqual(launch.execution_binding(changed,'hash'),baseline)

    def test_legacy_intent_keeps_exact_original_catalog_requirement(self):
        old={'catalog_sha256':'a'*64,'program':'hash'}
        new={**old,'binding_schema':'omc-launch-intent/2','execution_binding_sha256':'b'*64}
        self.assertTrue(launch.same_intent(old,new))
        new['catalog_sha256']='c'*64
        self.assertFalse(launch.same_intent(old,new))

    def test_renamed_alias_resolves_original_uid(self):
        c=cluster_catalog();record=cluster_record(c)
        c['nodes']['new-name']=c['nodes'].pop('worker')
        n=launch.original_node(c,record)
        with patch.object(cluster_owner,'query',side_effect=cluster_reply) as query:
            cluster_owner.cancel(n,record)
        cancellations=[call for call in query.call_args_list if call.args[1]=='cancel']
        self.assertEqual(len(cancellations),1)
        self.assertEqual(cancellations[0].kwargs['guard']['input_sha256'],record['request']['input_sha256'])

    def test_cancel_preflight_rejects_changed_input_owner_and_legacy_worker(self):
        c=cluster_catalog();n=c['nodes']['worker'];record=cluster_record(c)
        for mutation in ('input','owner','guard'):
            response=cluster_reply(n,'show','same-id')
            if mutation=='input':response['input_sha256']='0'*64
            elif mutation=='owner':response['runner_sha256']='0'*64
            else:response['current_owner'].pop('guarded_cancel_version')
            with patch.object(cluster_owner,'query',return_value=response) as query:
                with self.assertRaises(ValueError):cluster_owner.cancel(n,record)
            self.assertEqual([call.args[1] for call in query.call_args_list],['show'])

    def test_malformed_capacity_is_not_recorded_as_an_observation(self):
        for bad in (True,-1,'1000',None,float('nan'),float('inf'),1<<63):
            def malformed(n):return {**probe(n),'available_bytes':bad}
            result=launch.plan(catalog(),'hash',probe=malformed,pinner=lambda *args:'a'*64)
            self.assertEqual(result['status'],'WAITING')
            self.assertTrue(all('observation' not in row for row in result['candidates']))
            json.dumps(result,allow_nan=False)

    @unittest.skipIf(os.name=='nt','POSIX link containment is tested on its native owner')
    def test_lock_symlink_is_rejected_before_opening_target(self):
        with tempfile.TemporaryDirectory() as folder:
            base=Path(folder);target=base/'target';target.write_bytes(b'original')
            link=base/'lock';link.symlink_to(target)
            with self.assertRaises(ValueError):
                with launch.run_lock(link):self.fail('Opened redirected lock')
            self.assertEqual(target.read_bytes(),b'original')


@unittest.skipIf(os.name=='nt','Native POSIX owner cancellation contract')
class NativeCancellationTests(unittest.TestCase):
    def fixture(self,root):
        root=root.resolve();config=root/'policy.json';config.write_bytes(b'original policy')
        p={'root':str(root),'_path':str(config),'host_uid':'host:mac-operator',
           'policy_sha256':hashlib.sha256(config.read_bytes()).hexdigest(),'python_sha256':'a'*64}
        identity=cluster_job.identity(p)
        expected={k:identity[k] for k in ('host_uid','policy_sha256','runner_sha256','python_sha256')}
        expected.update(input_sha256='d'*64,request_sha256='e'*64)
        directory=root/'runs'/'original';directory.mkdir(parents=True)
        record={**expected,'key':'original','status':'RUNNING'}
        (directory/'run.json').write_text(json.dumps(record))
        return p,expected,directory,record

    def test_exact_guard_cancels_only_original_run(self):
        with tempfile.TemporaryDirectory() as folder:
            p,guard,directory,_=self.fixture(Path(folder))
            self.assertEqual(cluster_job.cancel(p,'original',guard)['key'],'original')
            self.assertTrue((directory/'cancel').is_file())
            self.assertEqual(list((directory.parent).glob('*/cancel')),[directory/'cancel'])

    def test_changed_owner_input_or_request_never_writes_marker(self):
        for field in ('host_uid','policy_sha256','runner_sha256','python_sha256','input_sha256','request_sha256'):
            with self.subTest(field=field),tempfile.TemporaryDirectory() as folder:
                p,guard,directory,_=self.fixture(Path(folder))
                guard[field]='host:other' if field=='host_uid' else 'f'*64
                with self.assertRaises(ValueError):cluster_job.cancel(p,'original',guard)
                self.assertFalse((directory/'cancel').exists())

    def test_policy_replaced_after_read_is_rejected(self):
        with tempfile.TemporaryDirectory() as folder:
            p,guard,directory,_=self.fixture(Path(folder))
            Path(p['_path']).write_bytes(b'changed policy')
            with self.assertRaises(ValueError):cluster_job.cancel(p,'original',guard)
            self.assertFalse((directory/'cancel').exists())

    def test_terminal_run_needs_no_cancellation_marker(self):
        with tempfile.TemporaryDirectory() as folder:
            p,guard,directory,record=self.fixture(Path(folder))
            record['status']='SUCCEEDED';(directory/'run.json').write_text(json.dumps(record))
            for name in ('stdout','stderr'):(directory/name).write_text('')
            self.assertEqual(cluster_job.cancel(p,'original',guard)['status'],'SUCCEEDED')
            self.assertFalse((directory/'cancel').exists())


class InventoryBindingTests(unittest.TestCase):
    def test_reported_authority_conflict_preserves_grant_and_other_discovery(self):
        c=catalog();conflicts=[]
        hosts=[{'uid':'host:dev-01','scope':'company'},{'uid':'host:added','scope':'personal'}]
        updated,added=fleet_nodes.discover(c,hosts,{'hosts':[]},conflicts=conflicts)
        self.assertEqual(updated['nodes']['dev-01'],c['nodes']['dev-01'])
        self.assertEqual(added,['added'])
        self.assertEqual(conflicts[0]['error'],'AUTHORITY_CONFLICT')
        self.assertEqual(conflicts[0]['catalog_authority'],'Dimension Walker')
        row={'observed_at_epoch':100,'ttl_seconds':30,'adapter':'scratch','programs':['hash'],
             'observation_status':'OBSERVED','source_conflicts':conflicts}
        self.assertEqual(fleet_nodes.summary(row,110)['dispatch_state'],'SOURCE_CONFLICT')

    def test_unresolved_route_remains_visible_then_resolves(self):
        worker={'uid':'host:future-worker','scope':'company','cli_probe':
                {'kind':'ssh-hop','alias':'future-gateway','target_alias':'future-worker'}}
        gateway={'uid':'host:future-gateway','scope':'company','cli_probe':{'kind':'ssh','alias':'future-gateway'}}
        c,_=fleet_nodes.discover(catalog(),[worker],{'hosts':[]})
        self.assertEqual(c['nodes']['future-worker']['pending_ssh'],['future-gateway','future-worker'])
        self.assertNotIn('ssh',c['nodes']['future-worker'])
        c,_=fleet_nodes.discover(c,[worker,gateway],{'hosts':[]})
        self.assertEqual(c['nodes']['future-worker']['ssh'],['future-gateway','future-worker'])
        self.assertNotIn('pending_ssh',c['nodes']['future-worker'])

    def test_new_remote_template_uses_explicit_owner_binding(self):
        owner={'host_uid':'host:dev-01','templates':['new-local/v1','new-remote/v1'],
               'remote_new':{'host_uid':'host:other','templates':['new-remote/v1']}}
        with patch.object(launch,'load',return_value=owner):tasks=fleet_nodes.broker_tasks()
        self.assertEqual(tasks,{'host:dev-01':['new-local/v1'],'host:other':['new-remote/v1']})
        owner['template_bindings']={'new-remote/v1':'host:conflict'}
        with patch.object(launch,'load',return_value=owner),self.assertRaises(ValueError):fleet_nodes.broker_tasks()


if __name__=='__main__':unittest.main()
