"""Explicit audit assertions, outside default test_*.py discovery.

Run: python3 -B -m unittest tests.adversarial_hardcoding -v
These assert desired contracts and intentionally fail while findings remain open.
No production catalogs, network endpoints, real owners or existing jobs are mutated.
"""
import contextlib
import copy
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import types
import unittest
from unittest.mock import patch

from scripts import program_launch as launch, fleet_nodes as fleet, resource_selection as selection
from scripts import cluster_owner
from tests.test_program_launch import catalog, probe, planning
from tests.test_resource_selection import policy, contexts, sample, OFFERS


def success(argv, cwd, source, directory, timeout, limit):
    (directory/'stdout').write_bytes(b'audit-only')
    (directory/'stderr').write_bytes(b'')
    return {'returncode':0,'transport_error':None}


def cluster_catalog(uid='host:mac-operator',suffix='a'):
    node={'uid':uid,'adapter':'cluster-job','authority':'Dimension Walker','source_ref':'fixture:owner',
          'ssh':['worker-'+suffix],'python':'/worker/'+suffix+'/python','runner':'/worker/'+suffix+'/owner.py',
          'config':'/worker/'+suffix+'/policy.json','state_root':'/worker/'+suffix+'/state',
          'python_sha256':'a'*64,'runner_sha256':'b'*64,'policy_sha256':'c'*64,
          'reserve_bytes':2*launch.GIB,'max_job_bytes':4*launch.GIB}
    program={'kind':'batch','memory_bytes':launch.GIB,'timeout_seconds':30,'max_output_bytes':1024,
             'max_disk_bytes':1024,'stdin':'none','source_ref':'fixture:program',
             'profiles':{'worker':{'argv':['/worker/'+suffix+'/python'],'cwd':'/worker/'+suffix,
                                   'executable_sha256':'a'*64}}}
    return launch.validate({'schema':'omc-program-catalog/1','authority':'OWNER_LOCAL_CONFIGURATION',
      'nodes':{'worker':node},'programs':{'check':program},'source_refs':['fixture:source']})


def cluster_record(c):
    n=c['nodes']['worker']
    return {'schema':'omc-program-run/1','run_id':'same-id','node':'worker','execution_owner':'cluster-job',
      'status':'UNKNOWN','request':{'program':'check','catalog_sha256':launch.digest(c),
        'program_sha256':launch.digest(c['programs']['check']),'input_sha256':'f'*64,
        'input_present':True,'memory':launch.GIB,'on':'worker','prefer':'auto'},
      'plan':{'candidates':[{'node':'worker','host_uid':n['uid'],'observation':{'owner_identity':{
        'host_uid':n['uid'],'policy_sha256':n['policy_sha256'],
        'runner_sha256':n['runner_sha256'],'python_sha256':n['python_sha256']}}}]}}


def cluster_reply(n,action='status',key=None,**kwargs):
    identity={k:n[k] for k in ['policy_sha256','runner_sha256','python_sha256']}
    identity['host_uid']=n['uid']
    identity['guarded_cancel_version']=1
    return {**identity,'current_owner':identity,'key':key,'input_sha256':'f'*64,'request_sha256':'e'*64,
    'status':'CANCELLED' if action=='cancel' else 'RUNNING'}


class AdversarialRoutingTests(unittest.TestCase):
    def test_resource_selector_import_does_not_require_unrelated_k01_fixture(self):
        root=Path(__file__).resolve().parents[1]
        control=subprocess.run([sys.executable,'-B','-c','from scripts.resource_selection import select'],
                               cwd=root,capture_output=True,text=True,timeout=20)
        self.assertEqual(control.returncode,0,control.stderr[-1500:])
        script='''from pathlib import Path
original=Path.read_bytes
def read(self,*args,**kwargs):
 if self.name=='contract.json' and self.parent.name=='k01_workload_contract':
  raise FileNotFoundError('K01 research fixture intentionally unavailable in audit')
 return original(self,*args,**kwargs)
Path.read_bytes=read
from scripts.resource_selection import select
'''
        changed=subprocess.run([sys.executable,'-B','-c',script],cwd=root,
                               capture_output=True,text=True,timeout=20)
        self.assertEqual(changed.returncode,0,changed.stderr[-1800:])

    def test_nonfinite_owner_memory_is_never_ready(self):
        """A malformed real adapter response must not pass the planner."""
        c=catalog();n=c['nodes']['dtd']
        for bad in (float('nan'),float('inf')):
            with self.subTest(value=str(bad)):
                raw={'node':'dtd','profile':'dtd-kjra','at':time.time(),'daemonAt':time.time(),
                     'level':'ok','host':{'available':bad,'memory':{'some':0}},
                     'batch':{'high':32*launch.GIB,'current':0}}
                with patch.object(launch,'query',return_value=json.dumps(raw).encode()):
                    result=launch.plan(c,'hash',on='dtd',probe=launch.observation,pinner=lambda *args:'a'*64)
                self.assertEqual(result['status'],'WAITING',result)

    def test_stale_owner_observation_is_rejected_control(self):
        def stale(n):return {**probe(n),'at':time.time()-60}
        result=launch.plan(catalog(),'hash',probe=stale,pinner=lambda *args:'a'*64)
        self.assertEqual(result['status'],'WAITING')

    def test_unrelated_catalog_entry_does_not_invalidate_waiting_intent(self):
        calls=[]
        def waiting(*args):return {'status':'WAITING','selected':None,'candidates':[]}
        def executor(*args):calls.append(1);return success(*args)
        with tempfile.TemporaryDirectory() as tmp:
            c=catalog();first=launch.run(c,'hash',tmp,'pending',planner=waiting,executor=executor)
            self.assertEqual(first['status'],'WAITING');self.assertEqual(calls,[])
            updated=copy.deepcopy(c)
            updated['programs']['unrelated-web']={'kind':'http','node':'dev-01',
                                                'url':'http://127.0.0.1:1/','source_ref':'fixture:unrelated'}
            launch.validate(updated)
            try:second=launch.run(updated,'hash',tmp,'pending',planner=planning,executor=executor)
            except ValueError as error:self.fail('Unrelated catalog entry blocked the unchanged pending request: '+str(error))
            self.assertEqual(second['status'],'SUCCEEDED');self.assertEqual(calls,[1])

    def test_relevant_program_change_still_invalidates_intent_control(self):
        def waiting(*args):return {'status':'WAITING','selected':None,'candidates':[]}
        with tempfile.TemporaryDirectory() as tmp:
            c=catalog();launch.run(c,'hash',tmp,'pending',planner=waiting)
            changed=copy.deepcopy(c);changed['programs']['hash']['profiles']['dev-01']['argv']=['/bin/false']
            with self.assertRaises(ValueError):launch.run(changed,'hash',tmp,'pending',planner=planning,executor=success)

    def test_unchanged_intent_replays_without_new_execution_control(self):
        calls=[]
        def executor(*args):calls.append(1);return success(*args)
        with tempfile.TemporaryDirectory() as tmp:
            c=catalog();launch.run(c,'hash',tmp,'same',planner=planning,executor=executor)
            result=launch.run(c,'hash',tmp,'same',planner=planning,executor=executor)
            self.assertTrue(result['replayed']);self.assertEqual(calls,[1])

    def test_run_directory_symlink_cannot_write_outside_run_root(self):
        with tempfile.TemporaryDirectory() as tmp:
            base=Path(tmp);runs=base/'runs';runs.mkdir();outside=base/'outside-run-root';outside.mkdir()
            (runs/'redirected').symlink_to(outside,target_is_directory=True)
            rejected=False
            try:launch.run(catalog(),'hash',runs,'redirected',planner=planning,executor=success)
            except (ValueError,OSError):rejected=True
            written=sorted(p.name for p in outside.iterdir())
            self.assertTrue(rejected and not written,{'rejected':rejected,'outside_writes':written})

    def test_discovery_route_does_not_depend_on_inventory_order(self):
        gateway={'uid':'host:gateway-new','scope':'company','cli_probe':{'kind':'ssh','alias':'gateway-new'}}
        worker={'uid':'host:worker-new','scope':'company','cli_probe':{'kind':'ssh-hop','alias':'gateway-new','target_alias':'worker-new'}}
        early,_=fleet.discover(catalog(),[worker,gateway],{'hosts':[]})
        late,_=fleet.discover(catalog(),[gateway,worker],{'hosts':[]})
        self.assertEqual(late['nodes']['worker-new']['ssh'],['gateway-new','worker-new'])
        self.assertEqual(early['nodes']['worker-new'],late['nodes']['worker-new'])

    def test_same_uid_conflicting_authority_is_visible(self):
        c=catalog()
        # Inventory data must not silently replace an owner grant, but disagreement must be reported.
        with self.assertRaises(ValueError):
            fleet.discover(c,[{'uid':'host:dev-01','scope':'company'}],{'hosts':[]})

    def test_new_registered_local_template_is_not_hidden_by_name_list(self):
        owner={'host_uid':'host:dev-01','templates':{'research-corpus-audit/v1':{},'approved-new-audit/v2':{}}}
        with patch.object(launch,'load',return_value=owner):tasks=fleet.broker_tasks()
        self.assertIn('research-corpus-audit/v1',tasks['host:dev-01'])
        self.assertIn('approved-new-audit/v2',tasks['host:dev-01'])

    def test_heartbeat_refresh_does_not_erase_unchanged_timing_model(self):
        p=policy();history=[sample(p,elapsed=50000)]
        before=selection.select(p,OFFERS,contexts(),history,requester='requester',cap=100,now=102)
        self.assertEqual(before['selected'],'far')
        refreshed=copy.deepcopy(p);refreshed['revision']+=1
        for row in refreshed['profiles']:row['observed_at_epoch']=110
        after=selection.select(refreshed,OFFERS,contexts(),history,requester='requester',cap=100,now=111)
        self.assertEqual(after['candidates'][0]['timing_evidence'],['run:one'],after)
        self.assertEqual(after['selected'],before['selected'])

    def test_actual_estimate_change_invalidates_old_timing_control(self):
        p=policy();history=[sample(p,elapsed=50000)]
        changed=copy.deepcopy(p);changed['profiles'][0]['costs_ms']['execute']=20000
        after=selection.select(changed,OFFERS,contexts(),history,requester='requester',cap=100,now=102)
        self.assertEqual(after['candidates'][0]['timing_evidence'],[])

    def test_unenrolled_edge_uid_is_denied_control(self):
        c=catalog();c['nodes']['unapproved-edge']={'uid':'host:unapproved-edge','adapter':'systemd-edge',
          'authority':'METAHUMO','ssh':['unapproved-edge'],'source_ref':'fixture:unapproved',
          'policy':'/unused/policy','policy_sha256':'a'*64,'reserve_bytes':4*launch.GIB,'max_job_bytes':launch.GIB}
        with self.assertRaisesRegex(ValueError,'Named edge owner scope'):launch.validate(c)

    def test_cluster_cancel_cannot_follow_rebound_alias_to_different_owner(self):
        old=cluster_catalog();new=cluster_catalog('host:macbook','b')
        new['nodes']['worker']['policy_sha256']='d'*64
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);cpath=root/'catalog.json';cpath.write_text(json.dumps(new))
            run=root/'runs'/'same-id';run.mkdir(parents=True)
            value=cluster_record(old)
            (run/'run.json').write_text(json.dumps(value))
            with patch.object(cluster_owner,'query',side_effect=cluster_reply) as query,contextlib.redirect_stdout(io.StringIO()):
                launch.main(['--catalog',str(cpath),'cancel','same-id'])
            cancellations=[call for call in query.call_args_list if call.args[1]=='cancel']
            self.assertEqual(len(cancellations),0,{'cancel_sent_to':[call.args[0]['uid'] for call in cancellations]})

    def test_cluster_cancel_same_owner_control(self):
        c=cluster_catalog()
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);cpath=root/'catalog.json';cpath.write_text(json.dumps(c))
            run=root/'runs'/'same-id';run.mkdir(parents=True)
            (run/'run.json').write_text(json.dumps(cluster_record(c)))
            with patch.object(cluster_owner,'query',side_effect=cluster_reply) as query,contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(launch.main(['--catalog',str(cpath),'cancel','same-id']),0)
            cancellations=[call for call in query.call_args_list if call.args[1]=='cancel']
            self.assertEqual(len(cancellations),1);self.assertEqual(cancellations[0].args[0]['uid'],c['nodes']['worker']['uid'])


if __name__=='__main__':unittest.main(verbosity=2)
