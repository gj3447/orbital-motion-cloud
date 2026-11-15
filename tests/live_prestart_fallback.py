"""Cause a real pre-start admission race using only two owned bounded canaries."""
import argparse
import copy
import hashlib
import json
import os
from pathlib import Path
import sys
import threading
import time
from unittest.mock import patch
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from scripts import program_launch as launch,cluster_owner
from tests import live_owner_recovery as recovery


def main():
    ap=argparse.ArgumentParser(description=__doc__);ap.add_argument('--state',required=True,type=Path);ap.add_argument('--apply',action='store_true')
    ap.add_argument('--remote-only-coordinator',action='store_true',help='Only bounded metadata/SSH coordination locally; both canaries still require native remote admission')
    ap.add_argument('--inject-stale-ready',action='store_true',help='Inject a stale ready decision for the already-busy first owner; its native refusal and the alternative execution remain real')
    ap.add_argument('--nodes',nargs=2,choices=['inspect-eval-01','windows-metahumo-wsl','mac-operator','macbook'],default=['inspect-eval-01','windows-metahumo-wsl'])
    a=ap.parse_args()
    if not a.apply:print(json.dumps({'nodes':['inspect-eval-01','windows-metahumo-wsl'],'memory_per_canary':recovery.MEMORY,'max_seconds':120}));return
    recovery.require(os.environ.get('STORAGE_ARTIFACT_DIR') or a.remote_only_coordinator,'Select a managed or explicit remote-only coordinator')
    state=a.state.resolve();recovery.require(not state.exists(),'Inspect prior campaign before another attempt');state.mkdir(parents=True,mode=0o700)
    recovery.require(state.is_relative_to(ROOT/'.local/ops') and state.resolve()==state,'Private owner-local evidence directory required')
    c=copy.deepcopy(launch.validate(launch.load(launch.DEFAULT)));first,second=a.nodes
    recovery.require(first!=second,'Distinct enrolled owners required')
    program=copy.deepcopy(c['programs']['hoh-ci-acceptance']);program.update(memory_bytes=recovery.MEMORY,timeout_seconds=120,max_output_bytes=65536,max_disk_bytes=1024**2,source_ref='tests/live_prestart_fallback.py')
    program['profiles']={n:c['programs']['omc-core-contract-tests' if n in ['mac-operator','macbook'] else 'hoh-ci-acceptance']['profiles'][n] for n in (first,second)}
    c['programs']={recovery.PROGRAM:program}
    launch.validate(c);catalog=state/'catalog.json';launch.atomic(catalog,c)
    for alias in (first,second):
        recovery.require(c['nodes'][alias]['authority']=='Dimension Walker','Personal owners only')
        p=launch.plan(c,recovery.PROGRAM,memory=recovery.MEMORY,on=alias)
        launch.atomic(state/(alias+'-plan.json'),p)
        if a.inject_stale_ready and alias==first:
            recovery.require(cluster_owner.query(c['nodes'][first])['active']>0,'First owner must actually be busy')
        else:recovery.require(p['status']=='READY','Required owner is not ready')
    revision=recovery.fixture_revision(state)
    blocker=state/'blocker-input.json';blocker.write_bytes(recovery.input_bytes(c['nodes'][first],90,revision,schema='omc-core-input/1'))
    source=state/'probe-input.json';data=recovery.input_bytes(c['nodes'][first],3,revision,schema='omc-core-input/1');source.write_bytes(data)
    recovery.require(recovery.input_bytes(c['nodes'][second],3,revision,schema='omc-core-input/1')==data,'Both owners must receive identical input')
    suffix=hashlib.sha256(str(state).encode()).hexdigest()[:10]
    blocker_key='omc-fallback-'+suffix+'-hold';probe_key='omc-fallback-'+suffix+'-probe'
    results={};errors=[];dispatches=[];thread=None;real_execute=cluster_owner.execute
    def planner(current,name,memory=None,on=None,prefer='auto'):
        def observe(node):
            if a.inject_stale_ready and node['uid']==c['nodes'][first]['uid']:
                raw=cluster_owner.query(node)
                return {'at':raw['observed_at_epoch'],'ttl':30,'available_bytes':raw['available_bytes'],
                        'owner_room_bytes':raw['room_bytes'],'owner_reserve_bytes':raw['limits']['reserve_bytes'],
                        'owner_state':'TEST_STALE_READY_INJECTION','reservation':False,
                        'observed_active_jobs':raw['active'],'injected_readiness':True,
                        'owner_identity':{k:raw[k] for k in ['host_uid','policy_sha256','runner_sha256','python_sha256']}}
            return launch.observation(node)
        return launch.plan(current,name,memory,on,prefer,probe=observe)
    def hold():
        try:results['blocker']=launch.run(c,recovery.PROGRAM,state/'runs',blocker_key,blocker,memory=recovery.MEMORY,on=first)
        except Exception as e:errors.append(str(e))
    def execute(node,p,profile,key,*args):
        nonlocal thread
        if key==probe_key:
            dispatches.append(node['uid'])
            if len(dispatches)==1 and not a.inject_stale_ready:
                recovery.require(node['uid']==c['nodes'][first]['uid'],'Soft preference was not selected')
                # The probe has already passed planning. Occupy only our own
                # first owner now, before forwarding the probe's native run.
                thread=threading.Thread(target=hold);thread.start()
                deadline=time.monotonic()+90
                while time.monotonic()<deadline:
                    try:current=cluster_owner.query(c['nodes'][first],'show',blocker_key)
                    except (ValueError,FileNotFoundError):current={}
                    if current.get('status')=='RUNNING':break
                    if errors or results:raise ValueError('Blocker did not remain active: '+str(errors or results))
                    time.sleep(.5)
                else:raise ValueError('Owned blocker did not start within its setup bound')
        return real_execute(node,p,profile,key,*args)
    try:
        with patch.object(cluster_owner,'execute',side_effect=execute):
            refused=launch.run(c,recovery.PROGRAM,state/'runs',probe_key,source,memory=recovery.MEMORY,prefer=first,planner=planner)
            recovery.require(refused['status']=='WAITING' and refused.get('execution_started') is False and refused['node']==first,'Expected a real pre-admission refusal')
            recovery.require(refused.get('reason')=='OWNER_BUSY','Unexpected refusal')
            completed=launch.run(c,recovery.PROGRAM,state/'runs',probe_key,source,memory=recovery.MEMORY,prefer=first,planner=planner)
            recovery.require(completed['status']=='SUCCEEDED' and completed['node']==second,'Prepared alternative was not used')
            after=recovery.probe(c['nodes'][second],probe_key);before=recovery.probe(c['nodes'][first],probe_key)
            recovery.require(after['started'] and after['complete'] and not after['live_canary_processes'],'Alternative result not verified')
            recovery.require(after['complete']['sha256']==hashlib.sha256(b'OMC bounded owner recovery canary v1\n').hexdigest()
                and after['complete']['nonce']==after['marker']['nonce'] and after['complete']['key']==probe_key,'Alternative result identity or payload changed')
            recovery.require(not before.get('started'),'Refused owner unexpectedly executed the probe')
            replay=launch.run(c,recovery.PROGRAM,state/'runs',probe_key,source,memory=recovery.MEMORY,prefer=first,planner=planner)
            recovery.require(replay.get('replayed') and len(dispatches)==2,'Completed replay dispatched again')
            launch.atomic(state/'result.json',{'status':'PROBE_VERIFIED_CLEANUP_PENDING','first_refusal':refused,'completed':completed,'dispatches':dispatches,
                'actual_probe_executions':1,'probe_input_sha256':hashlib.sha256(data).hexdigest(),'source_revision':revision,
                'refused_owner_probe':before,'completed_owner_probe':after,'injected_stale_readiness':a.inject_stale_ready,
                'scope':'Native refusal and alternative execution are real; no unrelated workload or host network disruption'})
    finally:
        if thread:
            recovery.cli(catalog,'cancel',blocker_key);thread.join(timeout=50)
            recovery.require(not thread.is_alive() and not errors,'Owned blocker did not settle')
            settled=recovery.cli(catalog,'reconcile',blocker_key)
            cleanup=recovery.probe(c['nodes'][first],blocker_key)
            recovery.require(not cleanup['live_canary_processes'] and settled['owner_receipt']['status'] in ['CANCELLED','SUCCEEDED','FAILED'],'Blocker cleanup unconfirmed')
            launch.atomic(state/'blocker-cleanup.json',{'run':settled,'observation':cleanup})
    result=json.loads((state/'result.json').read_text());result.update(status='PASS',blocker_status=settled['owner_receipt']['status'] if thread else 'NO_BLOCKER_CREATED',
        coordinator='REMOTE_OWNER_ONLY' if a.remote_only_coordinator else 'MANAGED_LOCAL_COORDINATOR')
    launch.atomic(state/'result.json',result)
    print(json.dumps({'status':'PASS','first':first,'selected':second,'native_dispatches':2,'actual_probe_executions':1,'blocker':result['blocker_status']}))


if __name__=='__main__':main()
