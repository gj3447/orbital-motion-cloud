"""Opt-in, bounded live cancellation/lost-reply/replay checks on existing DW owners.

The only injected fault is discarding a real completed response at the client.
No host network, production worker, policy or unrelated process is stopped.
Run through proxmox-scratch; this file is outside unittest discovery.
"""
import argparse
import base64
import copy
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tarfile
import threading
import time
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from scripts import program_launch as launch,cluster_owner,windows_owner

MIB=1024**2
MEMORY=256*MIB
PROGRAM='owner-recovery-canary'
ALLOWED=('windows-metahumo','inspect-eval-01','windows-metahumo-wsl')
FIXTURE=ROOT/'tests/fixtures/owner_recovery_canary.py'


def require(ok,message):
    if not ok:raise ValueError(message)


def remote_python(node,code):
    args=[node['python'],'-c',"import json,sys; r=json.load(sys.stdin); exec(r['code'],{'__name__':'recovery_probe'})"]
    if node.get('wsl_distribution'):
        args=['wsl.exe','-d',node['wsl_distribution'],'-u','root','--exec',*args]
    if node['adapter']=='windows-job' or node.get('wsl_distribution'):
        ps='$a=@('+','.join("'"+x.replace("'","''")+"'" for x in args)+'); & $a[0] @($a[1..($a.Count-1)]); exit $LASTEXITCODE'
        command=[*launch.SSH,node['ssh'][0],'powershell.exe -NoProfile -NonInteractive -EncodedCommand '+base64.b64encode(ps.encode('utf-16le')).decode()]
    else:
        if node.get('sudo'):
            cluster_owner.require_eval_owner(node);args=['sudo','-n',*args]
        command=launch.remote(node,args)
    result=subprocess.run(command,input=json.dumps({'code':code}).encode(),capture_output=True,timeout=30)
    require(result.returncode==0,'Read-only owner probe failed: '+result.stderr.decode(errors='replace')[-500:])
    require(len(result.stdout)<=65536,'Probe output bound')
    return json.loads(result.stdout)


def probe(node,key):
    root=(node['state_root'].rstrip('/\\')+('\\' if node['adapter']=='windows-job' else '/runs/')+key)
    return remote_python(node,FIXTURE.read_text()+f'\nprint(json.dumps(inspect_run({root!r})))\n')


def owner_query(node,action,key=None):
    return (windows_owner.query if node['adapter']=='windows-job' else cluster_owner.query)(node,action,key)


def owner_wire(node,raw):
    command=windows_owner.command(node,'run') if node['adapter']=='windows-job' else cluster_owner.command(node,'run')
    result=subprocess.run(command,input=raw,capture_output=True,timeout=30)
    require(len(result.stdout)<=2*MIB,'Replay output bound')
    return result.returncode,json.loads(result.stdout)


def cli(catalog,action,key):
    result=subprocess.run([sys.executable,'-B',str(ROOT/'cli.py'),'launch','--catalog',str(catalog),action,key],
                          capture_output=True,text=True,timeout=45)
    value=json.loads(result.stdout)
    # launch uses exit 2 for pending/failed workload states as well as errors.
    # A cancellation acknowledgement is not yet terminal; reconcile of an
    # intentionally cancelled job legitimately reports FAILED with exit 2.
    require(result.returncode in (0,2) and value.get('status')!='REJECTED',
            'Launch '+action+' failed: '+result.stdout[-1000:]+result.stderr[-500:])
    return value


def fixture_revision(state):
    repo=state/'fixture-source';repo.mkdir()
    (repo/'acceptance-worker.py').write_bytes(FIXTURE.read_bytes())
    def git(*args):
        r=subprocess.run(['git','-C',str(repo),*args],capture_output=True,text=True,timeout=15)
        require(r.returncode==0,r.stderr);return r.stdout.strip()
    git('init','--quiet');git('add','--','acceptance-worker.py')
    git('-c','user.name=OMC recovery fixture','-c','user.email=fixture@localhost','commit','--quiet','-m','Bounded recovery fixture')
    return git('rev-parse','HEAD')


def input_bytes(node,seconds,revision,*,schema='omc-recovery-input/1'):
    if node['adapter']=='windows-job':
        test=('import unittest\nfrom pathlib import Path\nfrom canary import perform\n'
              'class Canary(unittest.TestCase):\n def test_once(self):\n'
              f'  perform(Path.cwd().parent,{seconds})\n')
        return json.dumps({'schema':'omc-python-test-bundle/1','files':{'canary.py':FIXTURE.read_text(),
            'test_canary.py':test},'tests':['test_canary']}).encode()
    metadata={'schema':schema,'repository':'gj3447/orbital_motion_cloud',
              'revision':revision,'acceptanceWorkerSha256':hashlib.sha256(FIXTURE.read_bytes()).hexdigest(),
              'hold_seconds':seconds,'source_role':'SYNTHETIC_BOUNDED_OWNER_TEST'}
    archive=io.BytesIO()
    with tarfile.open(fileobj=archive,mode='w') as tar:
        for name,data in [('acceptance-worker.py',FIXTURE.read_bytes()),('cluster-input.json',json.dumps(metadata).encode())]:
            item=tarfile.TarInfo(name);item.size=len(data);item.mode=0o644;tar.addfile(item,io.BytesIO(data))
    raw=archive.getvalue()
    staged=cluster_owner.stage(node,lambda stream:stream.write(raw),timeout=45)
    return json.dumps({'archive_sha256':staged['sha256'],'revision':revision}).encode()


def catalog_for(original,alias):
    c=copy.deepcopy(original);node=c['nodes'][alias]
    require(node['authority']=='Dimension Walker','Personal owner only')
    source='python-unittest-bundle' if node['adapter']=='windows-job' else 'hoh-ci-acceptance'
    program=copy.deepcopy(c['programs'][source])
    program.update(memory_bytes=MEMORY,timeout_seconds=120,max_output_bytes=65536,max_disk_bytes=MIB,
                   source_ref='tests/live_owner_recovery.py')
    program['profiles']={alias:program['profiles'][alias]}
    c['programs']={PROGRAM:program}
    return launch.validate(c)


def run_case(original,state,alias,mode,revision):
    label={'windows-metahumo':'win','inspect-eval-01':'linux','windows-metahumo-wsl':'wsl'}[alias]
    key='omc-recovery-'+state.name+'-'+label+'-'+mode
    launch.token(key);folder=state/(alias+'-'+mode);folder.mkdir()
    c=catalog_for(original,alias);node=c['nodes'][alias];catalog=folder/'catalog.json';launch.atomic(catalog,c)
    for attempt in range(3):
        decision=launch.plan(c,PROGRAM,memory=MEMORY,on=alias)
        launch.atomic(folder/'plan.json',decision)
        if decision['status']=='READY':break
        reasons={row.get('reason') for row in decision['candidates']}
        if not reasons<={'OWNER_BUSY','WINDOWS_OWNER_BUSY'} or attempt==2:break
        print(json.dumps({'phase':'WAITING_FOR_OWNER','node':alias,'attempt':attempt+1}),flush=True)
        time.sleep(30)
    require(decision['status']=='READY','Owner not ready: '+str(decision['candidates']))
    data=input_bytes(node,90 if mode=='cancel' else 8,revision)
    source=folder/'input';source.write_bytes(data)
    run_root=folder/'runs';wire_requests=[];dropped=[];action={};failure=[];after=None
    real_transport=launch.execute
    def transport(*args):
        wire_requests.append(args[2].read_bytes())
        result=real_transport(*args)
        if mode=='drop-reply':
            reply=args[3]/'stdout';raw=reply.read_bytes()
            require(result['returncode']==0 and raw,'No completed response to discard')
            dropped.append({'bytes':len(raw),'sha256':hashlib.sha256(raw).hexdigest()})
            reply.write_bytes(b'')
        return result
    def cancel_running():
        try:
            for attempt in range(3):
                time.sleep(30)
                before=probe(node,key)
                if before.get('started'):break
            require(before.get('started'),'Canary did not start within the bounded observation window')
            require(set(before['live_canary_processes'])=={'pid','child_pid'},'Parent/child not live before cancellation')
            action['before']=before
            if node['adapter']=='cluster-job':
                raw=owner_query(node,'show',key)
                guard={k:raw[k] for k in ('host_uid','policy_sha256','runner_sha256','python_sha256','input_sha256','request_sha256')}
                guard['request_sha256']='f'*64
                rejection=subprocess.run(cluster_owner.command(node,'cancel','--key',key,'--expected',json.dumps(guard)),
                    input=b'',capture_output=True,timeout=30)
                denied=json.loads(rejection.stdout)
                require(rejection.returncode==2 and denied.get('status')=='REJECTED' and
                        denied.get('reason')=='Cancellation execution binding changed',
                        'Wrong guard did not receive the expected native refusal')
                action['wrong_guard_rejected']=denied
                unchanged=probe(node,key)
                require(not unchanged['cancel_exists'] and len(unchanged['live_canary_processes'])==2,'Incorrect guard affected the worker')
            started=time.monotonic();action['cancel_reply']=cli(catalog,'cancel',key)
            action['cancel_sent_monotonic']=started
        except Exception as error:failure.append(str(error))
    thread=threading.Thread(target=cancel_running) if mode=='cancel' else None
    if thread:thread.start()
    print(json.dumps({'phase':'RUN','node':alias,'mode':mode,'run_id':key}),flush=True)
    try:
        with patch.object(launch,'execute',side_effect=transport):
            first=launch.run(c,PROGRAM,run_root,key,source,memory=MEMORY,on=alias)
            if thread:thread.join(timeout=50);require(not thread.is_alive(),'Cancellation request did not finish')
            require(not failure,'Cancellation verification failed: '+str(failure))
            if mode=='drop-reply':
                require(len(dropped)==1 and first['status']=='UNKNOWN','Missing response was not UNKNOWN')
                again=launch.run(c,PROGRAM,run_root,key,source,memory=MEMORY,on=alias)
                require(again.get('replayed') and again['status']=='UNKNOWN' and len(wire_requests)==1,
                        'Ambiguous retry attempted another execution')
            reconciled=cli(catalog,'reconcile',key)
            expected='FAILED' if mode=='cancel' else 'SUCCEEDED'
            require(reconciled['status']==expected,'Unexpected reconciled result: '+str(reconciled.get('status')))
            receipt=reconciled['owner_receipt']
            require(receipt['status']==('CANCELLED' if mode=='cancel' else 'SUCCEEDED'),'Native result disagrees')
            require(receipt['input_sha256']==hashlib.sha256(data).hexdigest(),'Native input differs')
            require(receipt['host_uid']==node['uid'],'Native owner differs')
            if mode=='cancel':
                action['cancel_to_readback_seconds']=round(time.monotonic()-action['cancel_sent_monotonic'],3)
            after=probe(node,key)
            require(after['started'] and not after['live_canary_processes'],'Canary process still active')
            if node['adapter']=='windows-job':
                require(receipt['active_processes_after']==0 and receipt['memory_limit_bytes']==MEMORY,'Job Object cleanup/limit')
                require(receipt.get('termination_witness_scope')=='ROOT_AND_OBSERVED_JOB_MEMBERS' and
                        receipt.get('observed_processes',0)>=2 and receipt.get('accounted_total_processes',0)>=2,
                        'Native process witnesses did not cover both fixture processes')
            else:
                require(not after['cgroup_procs'],'Cgroup still has processes')
                require(after['marker']['memory_max']==str(MEMORY) and after['marker']['swap_max']=='0','Kernel limits differ')
            require(bool(after['complete'])==(mode=='drop-reply'),'Unexpected canary completion')
            if mode=='drop-reply':
                expected_sha=hashlib.sha256(b'OMC bounded owner recovery canary v1\n').hexdigest()
                require(after['complete']['sha256']==expected_sha,'Recovered output digest differs')
                require(after['complete']['nonce']==after['marker']['nonce'],'Completion belongs to another invocation')
            local_replay=launch.run(c,PROGRAM,run_root,key,source,memory=MEMORY,on=alias)
            require(local_replay.get('replayed') and len(wire_requests)==1,'Terminal replay resubmitted work')
        require(len(wire_requests)==1,'More than one initial native dispatch')
        code,native_replay=owner_wire(node,wire_requests[0])
        require(code==0 and native_replay['request_sha256']==receipt['request_sha256'] and
                native_replay['status']==receipt['status'],'Native same-ID replay differs')
        altered=json.loads(wire_requests[0])
        if node['adapter']=='windows-job':altered['input_base64']=base64.b64encode(data+b'\n').decode()
        else:altered['input_sha256']='0'*64
        code,rejected=owner_wire(node,json.dumps(altered).encode())
        require(code!=0 and rejected['status']=='REJECTED','Same ID accepted different input')
        final=probe(node,key)
        require(final['marker']==after['marker'] and final['complete']==after['complete'] and
                not final['live_canary_processes'],'Replay changed the native invocation')
        answer={'node':alias,'mode':mode,'run_id':key,'status':'PASS','first_status':first['status'],
                'reconciled_status':reconciled['status'],'native_status':receipt['status'],
                'initial_dispatches':len(wire_requests),'native_same_id_replay':'SAME_RESULT',
                'different_input':'REJECTED','cleanup':final,'dropped_reply':dropped,
                'cancellation':action,'owner_identity':{k:node[k] for k in ('uid','runner_sha256','policy_sha256','python_sha256')}}
        launch.atomic(folder/'result.json',answer)
        print(json.dumps({k:answer[k] for k in ('node','mode','run_id','status','first_status','native_status','initial_dispatches')}),flush=True)
        return answer
    except Exception as error:
        launch.atomic(folder/'failure.json',{'run_id':key,'error':str(error),'cancellation':action,
                                           'cleanup_observation':after,'dropped_reply':dropped})
        # Only this fixture's bound run is eligible for cancellation. Its native
        # 120-second deadline remains in force if a response is unavailable.
        record=run_root/key/'run.json'
        if record.exists():
            try:cli(catalog,'cancel',key)
            except Exception as cleanup_error:print('Cleanup request: '+str(cleanup_error),flush=True)
        raise


def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--state',type=Path,required=True)
    ap.add_argument('--nodes',nargs='+',choices=ALLOWED,default=['windows-metahumo','inspect-eval-01'])
    ap.add_argument('--modes',nargs='+',choices=['cancel','drop-reply'],default=['cancel','drop-reply'])
    ap.add_argument('--apply',action='store_true');a=ap.parse_args()
    require(len(set(a.nodes))==len(a.nodes) and len(set(a.modes))==len(a.modes),'Duplicate cases')
    if not a.apply:
        print(json.dumps({'cases':[(n,m) for n in a.nodes for m in a.modes],
                          'memory_bytes':MEMORY,'per_job_seconds':120,'scope':'TWO_PERSONAL_OWNERS; CLIENT_REPLY_LOSS'}));return 0
    require(os.environ.get('STORAGE_ARTIFACT_DIR'),'Use the managed project runner')
    state=a.state.resolve();require(not state.exists(),'Use a new bounded campaign; inspect existing evidence first')
    state.mkdir(parents=True,mode=0o700)
    c=launch.validate(launch.load(launch.DEFAULT));revision=fixture_revision(state)
    context={'fixture_revision':revision,'catalog_sha256':launch.digest(c),
             'per_job_memory_bytes':MEMORY,'per_job_timeout_seconds':120,
             'controller_source_sha256':{name:hashlib.sha256((ROOT/name).read_bytes()).hexdigest() for name in
                 ('tests/live_owner_recovery.py','tests/fixtures/owner_recovery_canary.py',
                  'scripts/program_launch.py','scripts/windows_owner.py','scripts/cluster_owner.py','scripts/owner_receipt.py')}}
    results=[]
    launch.atomic(state/'result.json',{'status':'RUNNING',**context,'cases':results})
    try:
        for alias in a.nodes:
            for mode in a.modes:
                results.append(run_case(c,state,alias,mode,revision))
                launch.atomic(state/'result.json',{'status':'RUNNING',**context,'cases':results})
    except Exception as error:
        launch.atomic(state/'result.json',{'status':'FAILED',**context,'cases':results,'error':str(error)})
        raise
    launch.atomic(state/'result.json',{'status':'PASS',**context,'cases':results})
    return 0


if __name__=='__main__':raise SystemExit(main())
