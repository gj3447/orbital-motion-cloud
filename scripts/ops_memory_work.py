"""Durable request coordination for the existing native memory owners.

This is a component of ops.loop, not a resource ledger. The stable systemd unit
fences launch/recovery; ORCA_SETTING alone admits, limits and releases data jobs.
Completed receipts are read from its documented private receipt directory.
"""
from contextlib import contextmanager
import fcntl
import hashlib
import json
import math
import os
from pathlib import Path
import re
import stat
import subprocess
import time
import uuid

from . import ops, memory_tier as tier, memory_artifact as artifact

from .resource_state import location as resource_state

ROOT=ops.ROOT
MIB=1024**2
SOURCES=('cli.py','scripts/resource_state.py','scripts/ops.py','scripts/ops_memory_work.py','scripts/memory_tier.py','scripts/memory_artifact.py',
         'scripts/memory_consumer.py')
TERMINAL={'SUCCEEDED','FAILED'}
LIMIT=2*MIB


def source_pins():
    return {name:hashlib.sha256((ROOT/name).read_bytes()).hexdigest() for name in SOURCES}


LOADED_SOURCE_PINS=source_pins()


def native_registry():
    config=Path('/etc/storage-guard/dev.json');s=config.stat()
    tier.require(s.st_uid==0 and not s.st_mode&0o022,'Native owner config changed')
    c=json.loads(tier.read_regular(config,65536));root=tier.direct(c['state_dir']);s=root.stat()
    tier.require(s.st_uid==os.getuid() and not s.st_mode&0o022,'Native registry ownership changed')
    return {'path':str(root),'device':s.st_dev,'inode':s.st_ino,'uid':s.st_uid}


def private_json(path,limit=LIMIT):
    path=tier.direct(path)
    s=path.stat(follow_symlinks=False)
    tier.require(stat.S_ISREG(s.st_mode) and s.st_nlink==1 and s.st_uid==os.getuid() and not s.st_mode&0o022,
                 'Workflow/receipt ownership differs')
    return json.loads(tier.read_regular(path,limit))


def policy(config):
    p=config.get('memory_work',{})
    tier.require(isinstance(p,dict) and p.get('enabled') is True,'Memory work is not enabled')
    tier.require(set(p)=={'enabled','state_root','state_identity','allowed_tools','max_requests','wait_seconds','timeout_seconds'},'Memory work policy fields')
    root=Path(p['state_root']).absolute()
    tier.require(root.resolve()==root and root.is_relative_to(resource_state(ROOT)/'ops') and root.name=='memory-work',
                 'Memory workflow state must remain in its registered local namespace')
    s=root.stat()
    tier.require([s.st_dev,s.st_ino]==p['state_identity'] and s.st_uid==os.getuid() and not s.st_mode&0o077,
                 'Registered workflow state directory changed')
    tier.require((root/'state.json').is_file(),'Registered workflow state is missing; do not reset requests or feedback')
    tier.require(isinstance(p['allowed_tools'],list) and 0<len(p['allowed_tools'])<=16 and
                 all(t in ops.TOOLS for t in p['allowed_tools']), 'Registered tools required')
    tier.require(type(p['max_requests']) is int and 1<=p['max_requests']<=64 and
                 type(p['wait_seconds']) is int and 0<=p['wait_seconds']<=3600 and
                 type(p['timeout_seconds']) is int and 60<=p['timeout_seconds']<=900,'Workflow execution bounds')
    return p,root


@contextmanager
def locked(root):
    s=root.stat();tier.require(s.st_uid==os.getuid() and not s.st_mode&0o077,'Private workflow directory required')
    fd=os.open(root/'.lock',os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW,0o600)
    try:
        fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
        yield
    finally:os.close(fd)


def state(root,initial=False):
    p=root/'state.json'
    tier.require(p.exists() or initial,'Workflow state disappeared; refusing reset')
    v=private_json(p) if p.exists() else {'schema':'omc-memory-work/1','requests':{},
        'feedback':{'revision':1,'block_bytes':MIB,'candidate':None,'cooldown_until':0,'history':[]}}
    tier.require(v.get('schema')=='omc-memory-work/1' and isinstance(v.get('requests'),dict),'Workflow state schema')
    return v


def save(root,value):
    raw=artifact.canonical(value)
    tier.require(len(raw)<=LIMIT,'Workflow state capacity exhausted')
    tier.atomic(root/'state.json',raw+b'\n')


def source_registration(tool,index):
    item=ops.installation()['tools'][tool];rows=item.get('artifacts',[])
    tier.require(type(index) is int and 0<=index<len(rows),'Artifact index')
    a=rows[index];s=tier.direct(a['path']).stat()
    tier.require(a.get('verification')=='UPSTREAM_SHA256' and 0<s.st_size<=tier.MAX_INPUT,'Verified bounded artifact required')
    tier.require(tool=='netdata' or a['path'].endswith('.tar.gz'),'UNSUPPORTED: artifact consumer format')
    return {'tool':tool,'artifact_index':index,'path':a['path'],'sha256':a['sha256'],'uri':a['url'],
            'source_uid':f'omc:tool-artifact:{tool}:{a["sha256"]}','source_identity':tier.identity(s),
            'size_bytes':s.st_size,'binary_sha256':item.get('binary_sha256',{})}


def submit(config,tool,key,index=0):
    p,root=policy(config)
    tier.require(tool in p['allowed_tools'] and re.fullmatch('[a-zA-Z0-9_.:-]{1,96}',key),'Registered tool and stable request key required')
    intent={'kind':'artifact-index','source':source_registration(tool,index)};sha=ops.digest(intent)
    with locked(root):
        v=state(root)
        found=[r for r in v['requests'].values() if r['key']==key]
        if found:
            tier.require(len(found)==1 and found[0]['intent_sha256']==sha,'Request key conflicts with changed input')
            return found[0]
        tier.require(len(v['requests'])<p['max_requests'],'Workflow request capacity exhausted')
        rid=uuid.uuid4().hex;feedback=v['feedback']
        size=intent['source']['size_bytes']
        ram_cache=max(4*MIB,((size+MIB-1)//MIB)*MIB) if size<=32*MIB else 4*MIB
        growth=max(64*MIB,((size+tier.MAX_JSON+MIB-1)//MIB)*MIB)
        spec={**intent,'request_id':rid,'source_pins':source_pins(),'ram_cache_bytes':ram_cache,
              'native_registry':native_registry(),
              'block_bytes':feedback['block_bytes'],'policy_revision':feedback['revision'],
              'feedback_digest':ops.digest(feedback),'worker_ram_bytes':128*MIB,
              'consumer_max_attempts':2,
              'growth_bytes':growth,'wait_seconds':p['wait_seconds'],'timeout_seconds':p['timeout_seconds']}
        row={'id':rid,'key':key,'intent_sha256':sha,'spec':spec,'spec_sha256':ops.digest(spec),
             'state':'QUEUED','created_epoch':time.time(),'unit':'omc-memory-work-'+rid+'.service',
             'native_id':None,'invocation_id':None,'launch_intent':False}
        v['requests'][rid]=row;save(root,v)
        return row


def label(row):return 'omc-memory-'+row['id']


class NativeStorage:
    def command(self,args,timeout=20):
        r=subprocess.run(args,capture_output=True,text=True,timeout=timeout,cwd=ROOT)
        tier.require(len(r.stdout.encode())+len(r.stderr.encode())<=4*MIB,'Native observation output bound')
        return r

    def show(self,unit):
        keys='LoadState,ActiveState,SubState,Description,InvocationID,MainPID,ExecMainPID,ExecMainCode,ExecMainStatus,Result,ControlGroup'
        r=self.command(['systemctl','--user','show',unit,'--property='+keys])
        return dict(line.split('=',1) for line in r.stdout.splitlines() if '=' in line)

    def jobs(self):
        r=self.command([str(Path.home()/'.local/bin/proxmox-scratch'),'jobs'])
        tier.require(r.returncode==0,'Native storage observations unavailable')
        v=json.loads(r.stdout)
        tier.require(v['schema']=='storage-jobs/v1' and v['owner']=='gj3447/ORCA_SETTING/storage' and
                     0<=time.time()-v['observed_epoch']<=30,'Fresh native owner observation required')
        return v

    def receipt(self,rid):
        tier.require(re.fullmatch('[a-f0-9]{32}',rid),'Exact native receipt ID required')
        root=Path(native_registry()['path'])
        path=root/'receipts'/(rid+'.json')
        return private_json(path) if path.exists() else None

    def receipt_from_journal(self,row):
        # Recovery before the worker handoff exists, e.g. native setup refusal.
        r=self.command(['journalctl','--user','-u',row['unit'],'--no-pager','--output=cat','-n','64'])
        values=[]
        for line in r.stdout.splitlines():
            try:v=json.loads(line)
            except ValueError:continue
            if isinstance(v,dict) and v.get('schema')=='storage-job-receipt/v1' and v.get('label')==label(row):values.append(v)
        ids={v['id'] for v in values}
        tier.require(len(ids)<=1,'More than one native run under one workflow attempt')
        return next(iter(ids),None)

    def launch(self,row,request_file):
        s=row['spec'];description='omc-memory-work:'+row['id']+':'+row['spec_sha256']
        args=['systemd-run','--user','--quiet','--no-block','--unit='+row['unit'],'--description='+description,
              '--property=Type=exec','--property=RemainAfterExit=yes','--property=KillMode=control-group',
              '--property=MemoryMax=268435456','--property=MemorySwapMax=0','--property=TasksMax=64',
              '--property=CPUQuota=100%','--property=NoNewPrivileges=yes','--property=UMask=0077',
              '--property=WorkingDirectory='+str(ROOT),'--property=RuntimeMaxSec='+str(s['wait_seconds']+s['timeout_seconds']+180),
              str(Path.home()/'.local/bin/proxmox-scratch'),'run',label(row),'--timeout',str(s['timeout_seconds']),
              '--wait-seconds',str(s['wait_seconds']),'--max-bytes',str(s['growth_bytes']),'--ram-bytes',str(s['worker_ram_bytes']),
              '--','/usr/bin/python3','-B',str(ROOT/'cli.py'),'ops','memory','work-child','--request',str(request_file)]
        r=self.command(args)
        tier.require(r.returncode==0,'Launch acknowledgement unavailable; inspect the same unit')


def _feedback(v,row,result,at):
    f=v['feedback'];s=row['spec'];elapsed=result['elapsed_seconds'];candidate=f['candidate']
    f['history']=(f['history']+[{'request_id':row['id'],'source_uid':result['source_uid'],
        'block_bytes':s['block_bytes'],'elapsed_seconds':elapsed,'rss_bytes':result['process_peak_rss_bytes'],
        'inventory_sha256':result['inventory']['inventory_sha256']}])[-32:]
    if candidate and candidate['source_uid']==result['source_uid'] and s['block_bytes']==4*MIB:
        correct=candidate['inventory_sha256']==result['inventory']['inventory_sha256']
        tier.require(correct,'Inventory changed between policy candidates')
        accepted=elapsed<=candidate['baseline_seconds']*0.95
        f.update(block_bytes=4*MIB if accepted else MIB,candidate=None,cooldown_until=at+600,
                 decision='KEEP_LARGER_BLOCKS' if accepted else 'ROLLBACK_NO_MEASURED_GAIN')
    elif not candidate and s['block_bytes']==MIB and result['decision']['mode']=='NAS_BLOCKS' and at>=f['cooldown_until'] and result['process_peak_rss_bytes']+12*MIB<=s['worker_ram_bytes']*0.75:
        f.update(block_bytes=4*MIB,candidate={'source_uid':result['source_uid'],'baseline_seconds':elapsed,
                 'inventory_sha256':result['inventory']['inventory_sha256'],'request_id':row['id']},
                 decision='TRY_LARGER_BLOCKS_WITHIN_UNCHANGED_RAM_LIMIT')
    elif not candidate and s['block_bytes']==4*MIB:
        baseline=[r for r in f['history'] if r['source_uid']==result['source_uid'] and r['block_bytes']==MIB]
        recent=[r for r in f['history'] if r['source_uid']==result['source_uid'] and r['block_bytes']==4*MIB][-2:]
        if (baseline and len(recent)==2 and at>=f['cooldown_until'] and
                all(r['elapsed_seconds']>baseline[-1]['elapsed_seconds']*1.10 for r in recent)):
            f.update(block_bytes=MIB,cooldown_until=at+600,decision='ROLLBACK_REPEATED_REGRESSION')
        else:f['decision']='HOLD'
    else:f['decision']='HOLD'
    f['revision']+=1


def _finish(row,receipt,handoff):
    tier.require(receipt['schema']=='storage-job-receipt/v1' and receipt['id']==row['native_id'] and
                 receipt['label']==label(row) and receipt.get('ram_limit_bytes')==row['spec']['worker_ram_bytes'] and
                 receipt.get('swap_limit_bytes')==0 and receipt['budget_bytes']==row['spec']['growth_bytes'],'Native completed receipt differs')
    if receipt['exit_code']!=0:return None
    tier.require(handoff and handoff['artifacts']==str(Path(receipt['work_dir'])/'artifacts') and
                 handoff['native_project']==receipt['project'] and handoff['boot_id']==receipt['boot_id'],
                 'Native completion differs from worker handoff')
    path=Path(handoff['artifacts'])/'memory-artifact-result.json'
    result=json.loads(tier.read_regular(tier.direct(path),LIMIT))
    s=row['spec'];source=s['source'];kernel=result.get('kernel',{})
    tier.require(result['schema']=='omc-artifact-consumption/1' and result['status']=='VERIFIED' and
                 result['managed_lease_id']==row['native_id'] and result['source_uid']==source['source_uid'] and
                 result['source_sha256']==source['sha256'] and result['source_uri']==source['uri'] and
                 result['source_bytes']==source['size_bytes'] and result['work_request_id']==row['id'] and
                 result['work_spec_sha256']==row['spec_sha256'] and result['selection_policy_revision']==s['policy_revision'] and
                 result['decision']['block_bytes']==s['block_bytes'] and result['role']=='TOOL_RELEASE_ARTIFACT' and
                 kernel['memory.max']==str(s['worker_ram_bytes']) and kernel['memory.swap.max']=='0',
                 'Consumed result lost its input/policy/native binding')
    events=dict(line.split() for line in kernel['memory.events'].splitlines())
    tier.require(events['oom']=='0' and events['oom_kill']=='0','Consumer OOM result')
    if 'consumer_max_attempts' in s:
        recovery=result.get('consumer_recovery',{});attempts=recovery.get('attempts',[])
        tier.require(recovery.get('same_native_allocation') is True and recovery.get('max_attempts')==s['consumer_max_attempts']==2 and
                     1<=len(attempts)<=2 and attempts[-1].get('exit_code')==0 and
                     [a.get('number') for a in attempts]==list(range(1,len(attempts)+1)) and
                     all(type(a.get('pid')) is int and a['pid']>0 for a in attempts) and
                     len({a['pid'] for a in attempts})==len(attempts) and
                     all(a.get('exit_code') in (75,-9,-11) for a in attempts[:-1]) and
                     recovery.get('elapsed_seconds')==result['elapsed_seconds'],'Consumer retry/elapsed proof differs')
    tier.require(type(result['elapsed_seconds']) in (int,float) and math.isfinite(result['elapsed_seconds']) and
                 result['elapsed_seconds']>0 and type(result['process_peak_rss_bytes']) is int and
                 0<result['process_peak_rss_bytes']<=s['worker_ram_bytes'] and
                 re.fullmatch('[a-f0-9]{64}',result['inventory']['inventory_sha256']) and
                 0<result['inventory']['regular_files']<=result['inventory']['members']<=artifact.MAX_MEMBERS,
                 'Invalid inventory/measurement evidence')
    if source['tool']=='netdata':
        tier.require(result['inventory']['selected_members']=={
            'bin/srv/netdata':source['binary_sha256']['netdata'],
            'bin/netdatacli':source['binary_sha256']['netdatacli']},'Archive binary bindings differ')
    if result['decision']['mode']=='NAS_BLOCKS':
        st=result['staging']
        tier.require(result['consumer_disk_read_bytes']>0 and st['restored_sha256']==source['sha256'] and
                     st['restored_bytes']==source['size_bytes'] and st['released_payload_bytes']>0,
                     'External representation was not consumed and released')
    tier.require(not (Path(receipt['work_dir'])/'tmp').exists(),'Native successful scratch cleanup incomplete')
    return result


def step(config,*,apply=False,backend=None):
    p,root=policy(config);backend=backend or NativeStorage()
    if not apply:return {'status':'OBSERVE_ONLY','execution_performed':False}
    with locked(root):
        v=state(root);pending=[r for r in v['requests'].values() if r['state'] not in TERMINAL]
        if not pending:return {'status':'IDLE','policy_revision':v['feedback']['revision'],'execution_performed':False}
        row=min(pending,key=lambda r:r['created_epoch']);directory=tier.direct(root/row['id']);directory.mkdir(mode=0o700,exist_ok=True)
        ds=directory.stat();tier.require(ds.st_uid==os.getuid() and not ds.st_mode&0o077,'Request directory ownership changed')
        tier.require(ops.digest(row['spec'])==row['spec_sha256'],'Workflow spec changed')
        tier.require(native_registry()==row['spec']['native_registry'],'Native registry was replaced; retain the same uncertain attempt')
        expected='omc-memory-work:'+row['id']+':'+row['spec_sha256'];unit=backend.show(row['unit'])
        handoff=private_json(directory/'handoff.json') if (directory/'handoff.json').exists() else None
        if handoff:
            tier.require(handoff['request_id']==row['id'] and handoff['spec_sha256']==row['spec_sha256'],'Handoff identity differs')
            tier.require(not row['native_id'] or row['native_id']==handoff['native_id'],'Handoff substituted another native run')
            tier.require(not row['invocation_id'] or row['invocation_id']==handoff['unit_invocation'],'Handoff substituted another supervisor')
            row['native_id']=handoff['native_id']
        if unit.get('LoadState')=='loaded':
            tier.require(unit.get('Description')==expected,'Existing unit belongs to another request')
            invocation=unit.get('InvocationID')
            tier.require(not row['invocation_id'] or not invocation or row['invocation_id']==invocation,'Workflow unit incarnation changed')
            if invocation:row['invocation_id']=invocation
        if not row['launch_intent']:
            tier.require(row['spec']['source']['tool'] in p['allowed_tools'],'Tool dispatch authorization was removed')
            tier.require(unit.get('LoadState')=='not-found','Unexpected existing workflow unit')
            tier.require(row['spec']['source_pins']==source_pins(),'Implementation changed before dispatch')
            tier.require(source_pins()==LOADED_SOURCE_PINS,'Controller implementation changed; restart the bounded supervisor')
            tier.require(source_registration(row['spec']['source']['tool'],row['spec']['source']['artifact_index'])==row['spec']['source'],'Source registration changed')
            request={'schema':'omc-memory-work-request/1','row':row,'state_root':str(root)}
            tier.atomic(directory/'request.json',artifact.canonical(request))
            row['launch_intent']=True;row['state']='START_INTENT';save(root,v)
            try:backend.launch(row,directory/'request.json')
            except (OSError,ValueError,subprocess.SubprocessError) as e:row['last_error']=str(e)[:500];row['state']='UNKNOWN'
            save(root,v);return {'status':row['state'],'request_id':row['id'],'execution_performed':True}
        jobs=backend.jobs();live=[x for x in jobs['leases']+jobs['waiting'] if x.get('label')==label(row)]
        tier.require(len(live)<=1,'Multiple native owners for one workflow attempt')
        if live:
            tier.require(not row['native_id'] or row['native_id']==live[0]['id'],'Native run identity changed')
            row['native_id']=live[0]['id']
            row['state']=('UNKNOWN' if live[0].get('supervisor_state')!='LIVE' else
                          'WAITING' if live[0] in jobs['waiting'] else 'RUNNING' if handoff else 'ADMITTED')
            save(root,v);return {'status':row['state'],'request_id':row['id'],'native_id':row['native_id'],'execution_performed':False}
        if not row['native_id']:row['native_id']=backend.receipt_from_journal(row)
        receipt=backend.receipt(row['native_id']) if row['native_id'] else None
        terminated=unit.get('ActiveState') in ('inactive','failed') or unit.get('SubState')=='exited'
        if unit.get('LoadState')=='not-found' and receipt:terminated=True
        if not receipt or not terminated:
            if (not receipt and terminated and not handoff and unit.get('ExecMainCode') in ('1','exited')
                    and unit.get('ExecMainStatus')=='125'):
                # The unchanged owner writes a receipt for every allocated run
                # before removing its lease. Exit 125 without either is its
                # explicit pre-allocation refusal, not a successful execution.
                row.update(state='FAILED',failure_phase='NATIVE_ADMISSION_REFUSAL',completed_epoch=time.time())
                save(root,v)
                return {'status':'FAILED','request_id':row['id'],'reason':'Native admission refused before allocation','execution_performed':False}
            row['state']='UNKNOWN';save(root,v)
            return {'status':'UNKNOWN','request_id':row['id'],'reason':'Same native attempt awaits terminal evidence','execution_performed':False}
        try:
            result=_finish(row,receipt,handoff)
            row['state']='SUCCEEDED' if result else 'FAILED'
            if result:
                row['result']=result;_feedback(v,row,result,time.time())
        except (ValueError,OSError,KeyError,TypeError) as e:
            row['state']='FAILED';row['last_error']=str(e)[:500]
        if row['state']=='FAILED' and v['feedback']['candidate'] and row['spec']['block_bytes']==4*MIB:
            v['feedback'].update(block_bytes=MIB,candidate=None,cooldown_until=time.time()+600,decision='ROLLBACK_FAILED_CANDIDATE')
            v['feedback']['revision']+=1
        row['native_receipt']=receipt;row['completed_epoch']=time.time();save(root,v)
        return {'status':row['state'],'request_id':row['id'],'native_id':row['native_id'],
                'policy_revision':v['feedback']['revision'],'execution_performed':False}


def child(request_file):
    path=tier.direct(request_file);request=private_json(path);row=request['row'];s=row['spec']
    tier.require(request['schema']=='omc-memory-work-request/1' and ops.digest(s)==row['spec_sha256'] and
                 s['source_pins']==source_pins(),'Pinned request implementation differs')
    root=tier.direct(request['state_root']);tier.require(path==root/row['id']/'request.json','Request namespace differs')
    tier.require(source_registration(s['source']['tool'],s['source']['artifact_index'])==s['source'],'Pinned source differs')
    _,artifacts,lease=tier.managed_store();unit=NativeStorage().show(row['unit'])
    tier.require(lease['label']==label(row) and unit.get('Description')=='omc-memory-work:'+row['id']+':'+row['spec_sha256'] and
                 unit.get('ActiveState')=='active' and str(lease['pid'])==unit.get('ExecMainPID'),'Native worker has no matching workflow supervisor')
    handoff={'request_id':row['id'],'spec_sha256':row['spec_sha256'],'native_id':lease['id'],
             'native_project':lease['project'],'artifacts':str(artifacts),'boot_id':lease['boot_id'],
             'unit_invocation':unit['InvocationID']}
    tier.atomic(path.parent/'handoff.json',artifact.canonical(handoff))
    from . import memory_consumer
    tier.require(s.get('consumer_max_attempts')==2,'Fixed consumer retry bound required')
    result=memory_consumer.consume_installed(ops.installation(),s['source']['tool'],s['source']['artifact_index'],
                                     ram_bytes=s['ram_cache_bytes'],block_bytes=s['block_bytes'],expected_ram_bytes=s['worker_ram_bytes'])
    result.update(work_request_id=row['id'],work_spec_sha256=row['spec_sha256'],selection_policy_revision=s['policy_revision'])
    tier.atomic(artifacts/'memory-artifact-result.json',artifact.canonical(result)+b'\n')
    return {'status':'VERIFIED','request_id':row['id'],'native_id':lease['id']}


def inspect(config,detail=True):
    _,root=policy(config)
    v=private_json(root/'state.json') if (root/'state.json').exists() else None
    if detail:return {'configured':True,'state':v,'allocation_authority':'Native owner only; this state is coordination and feedback'}
    counts={}
    for r in (v or {}).get('requests',{}).values():counts[r['state']]=counts.get(r['state'],0)+1
    return {'configured':True,'counts':counts,'policy_revision':(v or {}).get('feedback',{}).get('revision'),
            'active_requests':[r['id'] for r in (v or {}).get('requests',{}).values() if r['state'] not in TERMINAL]}


def initialize(config,tools):
    tier.require(isinstance(tools,list) and tools and all(t in ops.TOOLS for t in tools),'Registered tool selection required')
    root=resource_state(ROOT)/'ops/memory-work'
    root.mkdir(parents=True,exist_ok=True,mode=0o700)
    s=root.stat();tier.require(root.resolve()==root and s.st_uid==os.getuid() and not s.st_mode&0o077,'Private local state required')
    proposed={'enabled':True,'state_root':str(root),'state_identity':[s.st_dev,s.st_ino],
              'allowed_tools':tools,'max_requests':64,'wait_seconds':3600,'timeout_seconds':900}
    if config.get('memory_work'):
        tier.require(config['memory_work']=={**proposed,'allowed_tools':config['memory_work'].get('allowed_tools')},
                     'Existing memory work limits/identity differ; preserve its current state')
        tier.require((root/'state.json').is_file(),'Registered workflow state missing; refusing budget/history reset')
    elif not (root/'state.json').exists():
        tier.require(all(p.name=='.lock' for p in root.iterdir()),'Unregistered existing workflow records require reconciliation')
    with locked(root):
        value=state(root,initial=not config.get('memory_work'));save(root,value)
    return {**config,'memory_work':proposed}
