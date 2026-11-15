"""Explicit native Linux SSH-disconnect/client-restart canary; no host reboot."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import threading
import time
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from scripts import program_launch as launch,cluster_owner
from tests import live_owner_recovery as shared


def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--state',type=Path,required=True)
    ap.add_argument('--apply',action='store_true');args=ap.parse_args()
    if not args.apply:
        print(json.dumps({'node':'inspect-eval-01','effect':'KILL_ONLY_OWN_SSH_CLIENT_WITH_PIDFD',
                          'remote_memory_bytes':shared.MEMORY,'remote_seconds':120,'host_reboot':False}));return
    state=args.state.resolve();shared.require(not state.exists(),'Inspect the prior campaign before another attempt')
    state.mkdir(parents=True,mode=0o700)
    catalog=shared.catalog_for(launch.validate(launch.load(launch.DEFAULT)),'inspect-eval-01')
    node=catalog['nodes']['inspect-eval-01']
    for attempt in range(3):
        plan=launch.plan(catalog,shared.PROGRAM,memory=shared.MEMORY,on='inspect-eval-01')
        if plan['status']=='READY':break
        if attempt==2 or {row.get('reason') for row in plan['candidates']}!={'OWNER_BUSY'}:break
        print(json.dumps({'status':'WAITING_FOR_OWNER','attempt':attempt+1}),flush=True);time.sleep(30)
    shared.require(plan['status']=='READY','Native owner is not ready: '+str(plan['candidates']))
    revision=shared.fixture_revision(state)
    data=shared.input_bytes(node,65,revision);(state/'input').write_bytes(data)
    launch.atomic(state/'catalog.json',catalog)
    key='omc-transport-'+state.name;launch.token(key)
    expected_command=cluster_owner.command(node,'run')
    original_popen=subprocess.Popen;original_transport=launch.execute
    captured={};requests=[];errors=[];ready=threading.Event()
    def popen(argv,*a,**kw):
        proc=original_popen(argv,*a,**kw)
        if argv==expected_command:
            shared.require(not ready.is_set(),'Unexpected second native dispatch')
            captured.update(pid=proc.pid,pidfd=os.pidfd_open(proc.pid));ready.set()
        return proc
    def transport(*a):
        requests.append(a[2].read_bytes());return original_transport(*a)
    def disconnect():
        try:
            shared.require(ready.wait(45),'SSH client did not start')
            time.sleep(30)
            before=shared.probe(node,key)
            shared.require(before.get('started') and len(before['live_canary_processes'])==2,
                           'Native parent and child must be running at disconnection')
            value=cluster_owner.query(node,'show',key)
            shared.require(value['status']=='RUNNING','Native job is no longer running')
            captured['before']=before;captured['native_before']={k:value.get(k) for k in
                ('key','request_sha256','input_sha256','supervisor_pid','unit','unit_identity','status')}
            signal.pidfd_send_signal(captured['pidfd'],signal.SIGKILL)
            captured['fault']='OWN_SSH_CLIENT_KILLED';captured['fault_at_epoch']=time.time()
        except Exception as error:errors.append(str(error))
    thread=threading.Thread(target=disconnect);thread.start()
    try:
        with patch.object(subprocess,'Popen',side_effect=popen),patch.object(launch,'execute',side_effect=transport):
            first=launch.run(catalog,shared.PROGRAM,state/'runs',key,state/'input',memory=shared.MEMORY,on='inspect-eval-01')
            thread.join(60);shared.require(not thread.is_alive() and not errors,str(errors))
        shared.require(first['status']=='UNKNOWN' and captured.get('fault')=='OWN_SSH_CLIENT_KILLED',
                       'A killed live transport must remain uncertain')
        # A separate Python/CLI process consumes persisted state, as after a
        # dispatcher restart. It must return the old intent without resubmission.
        argv=[sys.executable,'-B',str(ROOT/'cli.py'),'launch','--catalog',str(state/'catalog.json'),
              'run',shared.PROGRAM,'--on','inspect-eval-01','--memory','256M','--input',str(state/'input'),'--id',key]
        retry=subprocess.run(argv,capture_output=True,text=True,timeout=30);replayed=json.loads(retry.stdout)
        shared.require(replayed.get('replayed') and replayed['status']=='UNKNOWN','New dispatcher replay changed the intent')
        for attempt in range(3):
            if attempt:time.sleep(30)
            result=shared.cli(state/'catalog.json','reconcile',key)
            if result['status'] in ('SUCCEEDED','FAILED'):break
        shared.require(result['status']=='SUCCEEDED','Disconnected native job did not reconcile: '+str(result.get('status')))
        receipt=result['owner_receipt'];after=shared.probe(node,key)
        shared.require(receipt['status']=='SUCCEEDED' and receipt.get('termination',{}).get('confirmed'),
                       'Native success/termination not confirmed')
        shared.require(not after['live_canary_processes'] and not after['cgroup_procs'],'Native processes remain')
        shared.require(after['marker']==captured['before']['marker'],'Invocation changed after reconnect')
        shared.require(after['complete']['sha256']==hashlib.sha256(b'OMC bounded owner recovery canary v1\n').hexdigest(),
                       'Recovered result differs')
        code,native_replay=shared.owner_wire(node,requests[0])
        shared.require(code==0 and native_replay['request_sha256']==receipt['request_sha256'],'Native replay identity changed')
        final=shared.probe(node,key);shared.require(final['marker']==after['marker'] and not final['live_canary_processes'],'Native replay restarted the fixture')
        evidence={'status':'PASS','scope':'LIVE_SSH_CONNECTION_LOSS_AND_NEW_DISPATCHER_PROCESS',
                  'run_id':key,'first_status':first['status'],'recovered_status':result['status'],
                  'initial_dispatches':len(requests),'fault':{k:v for k,v in captured.items() if k!='pidfd'},'cleanup':final,
                  'owner_runner_sha256':node['runner_sha256'],'fixture_revision':revision,'host_reboot':False}
        launch.atomic(state/'result.json',evidence)
        print(json.dumps({k:evidence[k] for k in ('status','scope','run_id','first_status','recovered_status','initial_dispatches')}))
    except Exception as error:
        launch.atomic(state/'failure.json',{'error':str(error),'fault':{k:v for k,v in captured.items() if k!='pidfd'}})
        record=state/'runs'/key/'run.json'
        if record.exists():
            try:shared.cli(state/'catalog.json','cancel',key)
            except Exception:pass
        raise
    finally:
        if 'pidfd' in captured:os.close(captured['pidfd'])


if __name__=='__main__':main()
