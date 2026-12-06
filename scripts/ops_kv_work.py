"""KV document work inside ops.loop; native owners retain every reservation.

OMC coordinates immutable preparation and opt-in owner jobs. It neither starts
models nor creates a capacity ledger. Lost acknowledgements reuse the exact
preparation unit and owner idempotency key.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import statistics
import subprocess
import sys
import time
import uuid

from . import ops,ops_memory_work as work,memory_tier as tier
from . import kv_document_inputs as inputs
from .rebalance_broker import owner_call,verify_shared_owner
from deploy.install_kv_tier import immutable

from .resource_state import location as resource_state

ROOT=ops.ROOT;OWNER=inputs.OWNER;review=inputs.review
import resource_kv as kv
import resource_native as native

TERMINAL={'SUCCEEDED','FAILED'}
SCHEMA='omc-kv-work/1'
FILES=('scripts/ops.py','scripts/ops_kv_work.py','scripts/ops_memory_work.py','scripts/memory_tier.py',
       'scripts/kv_document_inputs.py','scripts/kv_tier_contract.py',
       'deploy/install_kv_tier.py','deploy/retire_kv_operation.py')
OWNER_FILES=('scripts/resource_broker.py','scripts/resource_remote.py','scripts/resource_native.py',
             'scripts/resource_kv.py','scripts/resource_kv_documents.py','graph/resource-policy.json',
             '.cache/resource-broker/native-endpoints.json')


def pins():
    return {prefix+p:hashlib.sha256((root/p).read_bytes()).hexdigest()
            for root,prefix,paths in ((ROOT,'',FILES),(OWNER,'owner:',OWNER_FILES)) for p in paths}


LOADED=pins()


def policy(config):
    p=config.get('kv_work',{})
    ops.require(isinstance(p,dict) and set(p)=={'enabled','state_root','state_identity','max_requests',
                'wait_seconds','timeout_seconds'} and p['enabled'] is True,'KV work is not registered')
    root=tier.direct(p['state_root']);s=root.stat()
    ops.require(root==resource_state(ROOT)/'ops/kv-work' and s.st_uid==os.getuid() and not s.st_mode&0o077 and
                [s.st_dev,s.st_ino]==p['state_identity'],'KV state directory identity changed')
    ops.require(type(p['max_requests']) is int and 1<=p['max_requests']<=16 and
                type(p['wait_seconds']) is int and 0<=p['wait_seconds']<=3600 and
                type(p['timeout_seconds']) is int and 60<=p['timeout_seconds']<=600,'KV preparation bounds')
    return p,root


def state(root,initial=False):
    path=root/'state.json'
    ops.require(path.exists() or initial,'KV state disappeared; refusing reset')
    value=work.private_json(path) if path.exists() else {'schema':SCHEMA,'requests':{},
             'feedback':{'revision':1,'families':{},'history':[]}}
    ops.require(value.get('schema')==SCHEMA and isinstance(value.get('requests'),dict),'KV state schema')
    return value


def initialize(config):
    ops.require(config.get('memory_work',{}).get('enabled') is True,'Use the existing registered memory-work supervisor')
    verify_shared_owner(OWNER)
    owner=ops.read(OWNER/'graph/resource-policy.json');kv.policy(owner.get('remote_kv_audit'))
    ops.require('registry_directory' in owner['remote_kv_audit'] and review.TEMPLATE in owner['templates'] and
                owner.get('automatic_dispatch',{}).get('enabled') is True and
                owner['automatic_dispatch'].get('opt_in_required') is True and
                review.TEMPLATE in owner['automatic_dispatch']['templates'],'Deploy the static native KV registry first')
    root=resource_state(ROOT)/'ops/kv-work'
    if 'kv_work' in config:policy(config)
    else:root.mkdir(mode=0o700,exist_ok=False)
    with work.locked(root):
        value=state(root,initial='kv_work' not in config);work.save(root,value)
    if 'kv_work' not in config:
        st=root.stat();config['kv_work']={'enabled':True,'state_root':str(root),'state_identity':[st.st_dev,st.st_ino],
            'max_requests':16,'wait_seconds':3600,'timeout_seconds':600}
    return config


def choice(feedback,family):
    value=feedback['families'].get(family)
    if value is None:return {'modes':['baseline','disk'],'reason':'MEASURE_SAME_SOURCE_PAIR','revision':feedback['revision']}
    return {'modes':[value['mode']],'reason':value['decision'],'revision':feedback['revision']}


def submit(config,key,*,corpus=None):
    p,root=policy(config)
    ops.require(re.fullmatch('[A-Za-z0-9_.:-]{1,96}',key),'Stable KV request key required')
    corpus=inputs.excerpts() if corpus is None else corpus;review.documents(corpus['documents'])
    source=ops.digest(corpus);implementation=pins();code=native.artifact_pin(OWNER,'host:dgx')
    family=ops.digest({'documents':[{k:d[k] for k in ('uid','source_uri','sha256')} for d in corpus['documents']],
                       'artifact':code,'implementation':implementation})
    intent={'source_digest':source,'family':family,'kind':review.TEMPLATE}
    with work.locked(root):
        value=state(root);found=[r for r in value['requests'].values() if r['key']==key]
        if found:
            ops.require(len(found)==1 and found[0]['intent']==intent,'KV key refers to different source/release');return found[0]
        ops.require(len(value['requests'])<p['max_requests'],'KV request bound reached')
        rid=uuid.uuid4().hex;directory=root/rid;directory.mkdir(mode=0o700)
        tier.atomic(directory/'corpus.json',review.encoded(corpus))
        selection=choice(value['feedback'],family)
        spec={'request_id':rid,**intent,'code_sha256':code,'source_pins':implementation,'selection':selection,
              'native_registry':work.native_registry(),'worker_ram_bytes':128<<20,'growth_bytes':64<<20,
              'wait_seconds':p['wait_seconds'],'timeout_seconds':p['timeout_seconds']}
        row={'id':rid,'key':key,'intent':intent,'spec':spec,'spec_sha256':ops.digest(spec),'state':'QUEUED',
             'created_epoch':time.time(),'unit':'omc-kv-prepare-'+rid+'.service','launch_intent':False,
             'native_id':None,'invocation_id':None,'jobs':{}}
        value['requests'][rid]=row;work.save(root,value);return row


def label(row):return 'omc-kv-'+row.get('phase','prepare')+'-'+row['id']


class Backend(work.NativeStorage):
    def preparation_receipt_id(self,row):
        result=self.command(['journalctl','--user','-u',row['unit'],'--no-pager','--output=cat','-n','64'])
        ids=set()
        for line in result.stdout.splitlines():
            try:value=json.loads(line)
            except ValueError:continue
            if isinstance(value,dict) and value.get('schema')=='storage-job-receipt/v1' and value.get('label')==label(row):
                ids.add(value['id'])
        ops.require(len(ids)<=1,'Multiple native receipts under one preparation')
        return next(iter(ids),None)

    def launch(self,row,path):
        s=row['spec']
        args=['systemd-run','--user','--quiet','--no-block','--unit='+row['unit'],
              '--description=omc-kv-work:'+row['id']+':'+row['spec_sha256'],
              '--property=Type=exec','--property=RemainAfterExit=yes','--property=KillMode=control-group',
              '--property=MemoryMax=268435456','--property=MemorySwapMax=0','--property=CPUQuota=100%',
              '--property=TasksMax=64','--property=NoNewPrivileges=yes','--property=UMask=0077',
              '--property=WorkingDirectory='+str(ROOT),
              '--property=RuntimeMaxSec='+str(s['wait_seconds']+s['timeout_seconds']+180),
              str(Path.home()/'.local/bin/proxmox-scratch'),'run',label(row),'--timeout',str(s['timeout_seconds']),
              '--wait-seconds',str(s['wait_seconds']),'--max-bytes',str(s['growth_bytes']),
              '--ram-bytes',str(s['worker_ram_bytes']),'--','/usr/bin/python3','-B','-m','scripts.ops_kv_work',
              ('retire-child' if row.get('phase')=='retire' else 'prepare-child'),'--request',str(path)]
        ops.require(self.command(args).returncode==0,'Preparation ACK unavailable; inspect same unit')

    def owner(self,*args):return owner_call(OWNER,*args,timeout=25)


def prepare_child(path,*,retire=False):
    path=tier.direct(path);request=work.private_json(path);row=request['row'];s=row['spec']
    ops.require(request['schema']=='omc-kv-prepare-request/1' and ops.digest(s)==row['spec_sha256'] and
                pins()==s['source_pins'],'KV preparation source/request changed')
    ops.require((row.get('phase')=='retire')==retire,'KV operation phase differs')
    request_name='retirement-request.json' if retire else 'request.json'
    handoff_name='retirement-handoff.json' if retire else 'handoff.json'
    ops.require(path==resource_state(ROOT)/'ops/kv-work'/row['id']/request_name,'KV request path differs')
    _,artifacts,lease=tier.managed_store();unit=Backend().show(row['unit'])
    ops.require(lease['label']==label(row) and str(lease['pid'])==unit.get('ExecMainPID') and
                unit.get('Description')=='omc-kv-work:'+row['id']+':'+row['spec_sha256'] and
                unit.get('ActiveState')=='active','KV preparation has no native supervisor')
    handoff={'request_id':row['id'],'spec_sha256':row['spec_sha256'],'native_id':lease['id'],
             'project':lease['project'],'artifacts':str(artifacts),'boot_id':lease['boot_id'],
             'invocation_id':unit['InvocationID']}
    tier.atomic(path.parent/handoff_name,review.encoded(handoff))
    if retire:
        subprocess.run([sys.executable,str(ROOT/'deploy/retire_kv_operation.py'),'--operation-id',row['id'],'--apply'],
                       cwd=ROOT,check=True,timeout=s['timeout_seconds']-30)
        result=work.private_json(resource_state(ROOT)/'ops/kv-tier'/row['id']/'retirement.json')
        ops.require(result['status']=='RETIRED' and result['private_storage_released'] is True and
                    result['operation_id']==row['id'] and result['registration_sha256']==s['registration_sha256'] and
                    pins()==s['source_pins'],'Retirement proof/source differs')
        tier.atomic(artifacts/'kv-retirement-result.json',review.encoded({'schema':'omc-kv-retirement-result/1',
            'request_id':row['id'],'spec_sha256':row['spec_sha256'],'native_id':lease['id'],'retirement':result}))
        return {'status':'RETIRED','native_id':lease['id'],'request_id':row['id']}
    subprocess.run([sys.executable,str(ROOT/'deploy/install_kv_tier.py'),'--operation-id',row['id'],'--apply'],
                   cwd=ROOT,check=True,timeout=s['timeout_seconds']-30)
    ops.require(pins()==s['source_pins'],'Static implementation changed during preparation')
    provision=work.private_json(resource_state(ROOT)/'ops/kv-tier'/row['id']/'provision.json')
    ops.require(provision['stage']=='PUBLISHED' and provision['code_sha256']==s['code_sha256'] and
                provision['operation_id']==row['id'],'Prepared registry differs')
    tier.atomic(artifacts/'kv-preparation-result.json',review.encoded({'schema':'omc-kv-preparation-result/1',
        'request_id':row['id'],'spec_sha256':row['spec_sha256'],'native_id':lease['id'],
        'registration':provision['registration'],'models_started':False}))
    return {'status':'PREPARED','native_id':lease['id'],'request_id':row['id']}


def preparation(row,root,backend):
    """Read one exact preparation attempt; never resubmit a lost ACK."""
    directory=root/row['id'];unit=backend.show(row['unit']);s=row['spec']
    if unit.get('LoadState')=='loaded':
        ops.require(unit.get('Description')=='omc-kv-work:'+row['id']+':'+row['spec_sha256'],'Preparation unit identity differs')
        invoke=unit.get('InvocationID')
        ops.require(not row['invocation_id'] or not invoke or row['invocation_id']==invoke,'Preparation incarnation differs')
        if invoke:row['invocation_id']=invoke
    is_retirement=row.get('phase')=='retire'
    handoff_path=directory/('retirement-handoff.json' if is_retirement else 'handoff.json')
    handoff=work.private_json(handoff_path) if handoff_path.exists() else None
    if handoff:
        ops.require(handoff['request_id']==row['id'] and handoff['spec_sha256']==row['spec_sha256'] and
                    (not row['native_id'] or row['native_id']==handoff['native_id']) and
                    (not row['invocation_id'] or row['invocation_id']==handoff['invocation_id']),'Preparation handoff differs')
        row['native_id']=handoff['native_id'];row['invocation_id']=handoff['invocation_id']
    live=backend.jobs();matches=[x for x in live['leases']+live['waiting']
                               if x.get('label')==label(row) or x.get('id')==row['native_id']]
    ops.require(len(matches)<=1,'Multiple native preparations for one request')
    if matches:
        found=matches[0];ops.require(not row['native_id'] or row['native_id']==found['id'],'Native preparation changed')
        row['native_id']=found['id']
        return 'PREPARING' if found.get('supervisor_state')=='LIVE' else 'UNKNOWN'
    if not row['native_id']:row['native_id']=backend.preparation_receipt_id(row)
    receipt=backend.receipt(row['native_id']) if row['native_id'] else None
    terminal=unit.get('ActiveState') in ('inactive','failed') or unit.get('SubState')=='exited'
    if not receipt:
        if terminal and not handoff and unit.get('ExecMainCode') in ('1','exited') and unit.get('ExecMainStatus')=='125':
            row['failure']='NATIVE_ADMISSION_REFUSAL';return 'FAILED'
        return 'UNKNOWN'
    if unit.get('LoadState')=='not-found':terminal=True
    if not terminal:return 'PREPARING'
    ops.require(receipt['schema']=='storage-job-receipt/v1' and receipt['id']==row['native_id'] and
                receipt['label']==label(row) and receipt['ram_limit_bytes']==s['worker_ram_bytes'] and
                receipt['swap_limit_bytes']==0 and receipt['budget_bytes']==s['growth_bytes'],'Preparation receipt differs')
    row['native_receipt']=receipt
    if receipt['exit_code']!=0:row['failure']='PREPARATION_FAILED';return 'FAILED'
    ops.require(handoff and handoff['artifacts']==str(Path(receipt['work_dir'])/'artifacts') and
                handoff['project']==receipt['project'] and handoff['boot_id']==receipt['boot_id'] and
                not (Path(receipt['work_dir'])/'tmp').exists(),'Preparation release proof incomplete')
    if is_retirement:
        result=json.loads(tier.read_regular(Path(handoff['artifacts'])/'kv-retirement-result.json',65536))
        r=result.get('retirement',{})
        ops.require(result['schema']=='omc-kv-retirement-result/1' and result['native_id']==row['native_id'] and
                    result['request_id']==row['id'] and result['spec_sha256']==row['spec_sha256'] and
                    r['status']=='RETIRED' and r['private_storage_released'] is True and r['models_started'] is False and
                    r['operation_id']==row['id'] and r['registration_sha256']==s['registration_sha256'],'Retirement result differs')
        row['result']=r;return 'RETIRED'
    result=json.loads(tier.read_regular(Path(handoff['artifacts'])/'kv-preparation-result.json',65536))
    ops.require(result['schema']=='omc-kv-preparation-result/1' and result['native_id']==row['native_id'] and
                result['request_id']==row['id'] and result['spec_sha256']==row['spec_sha256'] and
                result['models_started'] is False,'Preparation output differs')
    services=kv.registration(result['registration'],row['id'],s['code_sha256'])
    policy_value=ops.read(OWNER/'graph/resource-policy.json')['remote_kv_audit']
    ops.require(kv.registered_services(policy_value,OWNER,row['id'])==services,'Owner operation registration differs')
    row['registration']=result['registration'];return 'READY'


def measurement(job):
    ops.require(job['state']=='SUCCEEDED' and job['reservation_active'] is False and
                kv.validate_result(job['spec'],job['runner']),'Native document result/termination is unverified')
    result=job['runner']['receipt']['workload']
    return {'repeat_ttft_ms':statistics.median(r['ttft_ms'] for r in result['requests'][4:]),
            'quote_verified_answers':result['review_evidence']['quote_verified_answers'],
            'working_set_kv_bytes_estimate':result['working_set_kv_bytes_estimate'],
            'job_id':job['job_id'],'spec_sha256':job['spec_sha256'],
            'result_sha256':ops.digest(job['runner'])}


def feedback(value,row,at):
    f=value['feedback'];family=row['spec']['family'];m=row.get('measurements',{});previous=f['families'].get(family)
    if row['state']=='FAILED':
        decision={'mode':'baseline','decision':'ROLLBACK_FAILED_KV_WORK','strikes':0,'cooldown_until':at+600}
        if previous:decision={**previous,**decision}
    elif set(m)=={'baseline','disk'}:
        b,d=m['baseline'],m['disk']
        keep=d['repeat_ttft_ms']<=b['repeat_ttft_ms']*.95 and d['quote_verified_answers']>=b['quote_verified_answers']
        decision={'mode':'disk' if keep else 'baseline','decision':'KEEP_MEASURED_DISK' if keep else 'KEEP_BASELINE',
                  'baseline_ms':b['repeat_ttft_ms'],'reference_disk_ms':d['repeat_ttft_ms'],
                  'strikes':0,'cooldown_until':at+600}
    elif previous:
        decision=dict(previous)
        if 'disk' in m and at>=decision['cooldown_until']:
            decision['strikes']=decision['strikes']+1 if m['disk']['repeat_ttft_ms']>decision['baseline_ms']*1.1 else 0
            if decision['strikes']>=2:decision.update(mode='baseline',decision='ROLLBACK_REPEATED_REGRESSION',cooldown_until=at+600)
    else:raise ValueError('Missing paired source feedback')
    f['revision']+=1;decision['evidence_request']=row['id'];f['families'][family]=decision
    f['history']=(f['history']+[{'request_id':row['id'],'family':family,'state':row['state'],'decision':decision['decision'],
                              'scope':'Source/release-bound shared GPU observation; no causal or HSWM W claim'}])[-32:]


def retirement_step(value,root,backend,config):
    candidates=[r for r in value['requests'].values() if r['state'] in TERMINAL and 'registration' in r and
                r.get('retirement',{}).get('state') not in {'RETIRED','FAILED'}]
    if not candidates:
        failures=[r['id'] for r in value['requests'].values() if r.get('retirement',{}).get('state')=='FAILED']
        return {'status':'RETIREMENT_FAILED' if failures else 'IDLE','failed_retirements':failures,
                'policy_revision':value['feedback']['revision'],'execution_performed':False}
    parent=min(candidates,key=lambda r:r['created_epoch']);p=config['kv_work']
    if 'retirement' not in parent:
        spec={'request_id':parent['id'],'source_pins':pins(),'native_registry':work.native_registry(),
              'parent_spec_sha256':parent['spec_sha256'],
              'registration_sha256':hashlib.sha256(native.encoded(parent['registration'])).hexdigest(),
              'worker_ram_bytes':128<<20,'growth_bytes':32<<20,
              'wait_seconds':p['wait_seconds'],'timeout_seconds':p['timeout_seconds']}
        parent['retirement']={'id':parent['id'],'phase':'retire','spec':spec,'spec_sha256':ops.digest(spec),
            'state':'QUEUED','unit':'omc-kv-retire-'+parent['id']+'.service',
            'native_id':None,'invocation_id':None,'launch_intent':False}
    row=parent['retirement'];s=row['spec']
    ops.require(ops.digest(s)==row['spec_sha256'] and s['parent_spec_sha256']==parent['spec_sha256'] and
                s['native_registry']==work.native_registry(),'Retirement/owner identity changed')
    if not row['launch_intent']:
        ops.require(pins()==s['source_pins']==LOADED,'Implementation changed before retirement')
        ops.require(backend.show(row['unit']).get('LoadState')=='not-found','Unexpected retirement unit')
        path=root/row['id']/'retirement-request.json'
        tier.atomic(path,review.encoded({'schema':'omc-kv-prepare-request/1','row':row}))
        row.update(launch_intent=True,state='START_INTENT');work.save(root,value)
        try:backend.launch(row,path)
        except (OSError,ValueError,subprocess.SubprocessError) as error:row.update(state='UNKNOWN',last_error=str(error)[:400])
        effect=True
    else:row['state']=preparation(row,root,backend);effect=False
    work.save(root,value)
    return {'status':'RETIREMENT_'+row['state'],'request_id':parent['id'],'execution_performed':effect}


def step(config,*,apply=False,backend=None):
    _,root=policy(config);backend=backend or Backend()
    if not apply:return {'status':'OBSERVE_ONLY','execution_performed':False}
    with work.locked(root):
        value=state(root);pending=[r for r in value['requests'].values() if r['state'] not in TERMINAL]
        if not pending:return retirement_step(value,root,backend,config)
        row=min(pending,key=lambda r:r['created_epoch']);s=row['spec'];directory=root/row['id']
        ops.require(ops.digest(s)==row['spec_sha256'] and work.native_registry()==s['native_registry'],'KV request/native owner changed')
        if not row['launch_intent']:
            ops.require(pins()==s['source_pins']==LOADED,'Implementation changed before preparation')
            ops.require(backend.show(row['unit']).get('LoadState')=='not-found','Unexpected preparation unit')
            tier.atomic(directory/'request.json',review.encoded({'schema':'omc-kv-prepare-request/1','row':row}))
            row.update(launch_intent=True,state='START_INTENT');work.save(root,value)
            try:backend.launch(row,directory/'request.json')
            except (OSError,ValueError,subprocess.SubprocessError) as error:
                row.update(state='UNKNOWN',last_error=str(error)[:400])
            work.save(root,value);return {'status':row['state'],'request_id':row['id'],'execution_performed':True}
        if 'registration' not in row:
            row['state']=preparation(row,root,backend)
            if row['state']=='FAILED':row['completed_epoch']=time.time();feedback(value,row,time.time())
            work.save(root,value)
            return {'status':row['state'],'request_id':row['id'],'execution_performed':False}
        corpus=work.private_json(directory/'corpus.json')
        ops.require(ops.digest(corpus)==s['source_digest'],'Pinned corpus changed')
        for mode in s['selection']['modes']:
            slot=row['jobs'].setdefault(mode,{'job_id':None,'submit_intent':False})
            if slot.get('state')=='SUCCEEDED':continue
            source=review.source({'schema':review.INPUT_SCHEMA,'operation_id':row['id'],'mode':mode,'documents':corpus['documents']})
            if not slot['job_id']:
                ops.require(pins()==s['source_pins']==LOADED,'Implementation changed before owner submission')
                path=OWNER/'.cache/resource-broker/kv-inputs'/(row['id']+'-'+mode+'.json');path.parent.mkdir(mode=0o700,exist_ok=True)
                immutable(path,review.encoded(source),limit=32768);slot['submit_intent']=True;row['state']='SUBMIT_INTENT';work.save(root,value)
                # The owner key fences both a lost acknowledgement and restart.
                job=backend.owner('submit','--input',str(path),'--key','omc:kv:'+row['id']+':'+mode,
                                  '--template',review.TEMPLATE,'--auto')
                slot['job_id']=job['job_id']
            else:job=backend.owner('show',slot['job_id'])
            ops.require(job['job_id']==slot['job_id'] and job['idempotency_key']=='omc:kv:'+row['id']+':'+mode and
                        job['spec']['template']==review.TEMPLATE and kv.source(job['spec']['input'])==source and
                        job['spec']['code_sha256']==s['code_sha256'] and
                        job['spec']['service']==row['registration']['services'][mode],'Owner job identity differs')
            slot.update(state=job['state'],reservation_active=job['reservation_active'])
            if job['state']=='SUCCEEDED':
                m=measurement(job);tier.atomic(directory/(mode+'-result.json'),review.encoded(job))
                row.setdefault('measurements',{})[mode]=m
                if mode!=s['selection']['modes'][-1]:row['state']='NEXT_MODE'
                else:row['state']='SUCCEEDED';row['completed_epoch']=time.time();feedback(value,row,time.time())
            elif job['state'] in ('FAILED','CANCELLED','REJECTED') and not job['reservation_active']:
                row.update(state='FAILED',failure='OWNER_JOB_'+job['state'],completed_epoch=time.time())
                tier.atomic(directory/(mode+'-result.json'),review.encoded(job));feedback(value,row,time.time())
            else:row['state']='OWNER_'+job['state']
            work.save(root,value);return {'status':row['state'],'request_id':row['id'],'job_id':slot['job_id'],'execution_performed':False}
        raise ValueError('KV completion state was not committed')


def inspect(config,detail=True):
    _,root=policy(config);value=state(root)
    if not detail:
        counts={};retirements={}
        for row in value['requests'].values():
            counts[row['state']]=counts.get(row['state'],0)+1
            if row.get('retirement'):
                s=row['retirement']['state'];retirements[s]=retirements.get(s,0)+1
        return {'configured':True,'counts':counts,'policy_revision':value['feedback']['revision'],
                'retirement_counts':retirements,
                'active_requests':[r['id'] for r in value['requests'].values() if r['state'] not in TERMINAL]}
    return {'configured':True,'state':value,'allocation_authority':'Existing native storage and model owners only'}


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('action',choices=('prepare-child','retire-child'))
    parser.add_argument('--request',type=Path,required=True);args=parser.parse_args()
    print(json.dumps(prepare_child(args.request,retire=args.action=='retire-child')))
