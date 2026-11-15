#!/usr/bin/env python3
"""Fixed Dell 1 MiB canary adapter over Dashboard's one SQLite broker ledger.

The request only supplies the OMC identity/fence.  Host, GPU, input and broker
location are source constants; an undeployed Dell controller therefore fails
closed.  ``RESERVED`` is durable before ``START_INTENT`` so a failed process
can release a never-started hold without guessing about an ambiguous launch.
"""
from __future__ import annotations
import argparse
import hashlib
import json
import math
import re
import sys
import time
from pathlib import Path

try:
 from .placement import Refused, digest, require
except ImportError:
 from placement import Refused, digest, require

TEMPLATE='dell-gpu-buffer-audit/v1'
UUID='GPU-e54c7484-3b1a-371e-e788-58d818401825'
LIMIT=1<<30
SCHEMA='omc-gpu-owner-lifecycle/1'
DASHBOARD_ROOT=Path('/home/lagyeongjun/CD/METAHUMOTONIC_DASHBOARD')
FIXED_INPUT=DASHBOARD_ROOT/'data/resource-inputs/dell-gpu-buffer-audit.json'
HOST='host:delltower-precision-7960'
PROFILE='resource:profile:delltower-fixed-buffer-v1:stream'
WORKLOAD='omc:workload:dell-gpu-buffer-audit'
RUNTIME='omc:dell-buffer-canary:v1'
ADAPTER='omc:adapter:dell-gpu-canary-v1'

def _text(v,n):
 require(isinstance(v,str) and 1<=len(v)<=256,n+' required'); return v

def _job(job, readiness):
 require(isinstance(readiness,dict) and readiness.get('schema')=='omc-gpu-readiness-observation/1' and readiness.get('status')=='OBSERVED','Dell readiness required')
 require(readiness.get('host_uid')=='host:delltower-precision-7960' and isinstance(readiness.get('boot_id'),str),'Dell host/boot mismatch')
 rows=readiness.get('fleet_gpu_rows'); require(isinstance(rows,list) and sum(isinstance(x,dict) and x.get('uuid')==UUID for x in rows)==1,'Dell UUID not observed')
 require(isinstance(job,dict) and isinstance(job.get('spec'),dict) and job['spec'].get('template')==TEMPLATE,'registered Dell canary job required')
 for k in ('job_id','reservation_id','run_id'):_text(job.get(k),k)
 require(type(job.get('fencing_generation')) is int and job['fencing_generation']>0,'fencing generation required')
 spec=job['spec']; require(spec.get('limits',{}).get('memory_max_bytes')==LIMIT,'fixed cgroup limit required')
 payload=json.loads(spec.get('input',{}).get('input_inline',''))
 require(payload=={'uuid':UUID,'buffer_bytes':1048576},'fixed Dell payload required')
 allocation=job.get('allocation',{}); require(isinstance(allocation,dict) and allocation.get('host_uid')==readiness['host_uid'],'allocation host mismatch')
 require(allocation.get('profile_uid')==PROFILE,'allocation profile mismatch')
 devices=allocation.get('devices',[]); require(sum(isinstance(x,dict) and x.get('uuid')==UUID for x in devices)==1,'allocation GPU UUID mismatch')
 return spec, allocation

def inspect(job, readiness):
 """Normalize native state; never submit, cancel, dispatch, or recover a job."""
 spec, allocation=_job(job,readiness)
 runner=job.get('runner') if isinstance(job.get('runner'),dict) else {}
 base={'schema':SCHEMA,'job_id':job['job_id'],'reservation_id':job['reservation_id'],'run_id':job['run_id'],
       'fencing_generation':job['fencing_generation'],'template':TEMPLATE,'gpu_uuid':UUID,
       'boot_id':readiness['boot_id'],'allocation_digest':digest(allocation),'placement_executed':False}
 if job.get('state') == 'VERIFIED' and job.get('reservation_active') is True:
  receipt=runner.get('receipt',{})
  require(runner.get('termination_confirmed') is True and receipt.get('run_id')==job['run_id'] and receipt.get('outcome')=='SUCCEEDED','verified receipt/fence required')
  return {**base,'status':'VERIFIED_HELD_CAPACITY','next':'COMMIT_OR_ROLLBACK_EXACT_FENCE','commit_available':True,
          'scope':'RECONSTRUCTIBLE_1MIB_VERIFICATION; NOT_RETAINED_VRAM_OR_MODEL_RELOCATION',
          'rollback':'EXPLICIT_OWNER_ROLLBACK_RELEASES_ADMISSION_HOLD'}
 if job.get('reservation_active') is True:
  require(job.get('state') in {'RESERVED','START_INTENT','GATED','RUNNING','UNKNOWN','CANCEL_REQUESTED'},'invalid held native state')
  # Native broker can reconcile this same run id.  It cannot reserve a second
  # fence or turn cancellation into recovery.
  return {**base,'status':'HELD_NATIVE_RESERVATION','next':'RECONCILE_SAME_RUN','commit_available':False,
          'rollback':'OWNER_CANCEL_ONLY; NEVER_RESTORE_BY_CANCEL'}
 if job.get('state')=='SUCCEEDED':
  receipt=runner.get('receipt',{})
  require(runner.get('termination_confirmed') is True and runner.get('execution_confirmed') is True,'terminal proof required')
  require(receipt.get('run_id')==job['run_id'] and receipt.get('outcome')=='SUCCEEDED' and receipt.get('limits_verified') is True,'fenced receipt required')
  require(receipt.get('input')==spec.get('input') and receipt.get('allocation_bytes')==1048576,'receipt/spec mismatch')
  return {**base,'status':'EXECUTED_RELEASED','next':'RECORD_CANARY_ONLY','commit_available':False,
          'release_proof':{'state':'SUCCEEDED','reservation_active':False,'termination_confirmed':True},
          'rollback':'NOT_APPLICABLE_ALREADY_RELEASED'}
 return {**base,'status':'TERMINAL_NOT_COMMITTED','next':'HOLD','commit_available':False,
         'rollback':'NATIVE_TERMINAL_STATE_ONLY'}

def _request(value, phase=None):
 require(isinstance(value,dict) and value.get('schema')=='omc-rebalance-owner-request/1','owner request required')
 required={'schema','phase','operation','fence','idempotency_key','plan_digest','adapter_uid','workload_uid','source','target'}
 require(required<=set(value) and set(value)-required<={'memory_requirement'},'unknown or missing owner request fields')
 require(value.get('phase') in {'observe','reserve','stage','verify','commit','rollback'},'unknown owner phase')
 if phase is not None: require(value['phase']==phase,'phase argument mismatch')
 for key in ('operation','plan_digest','adapter_uid','workload_uid'):_text(value.get(key),key)
 require(type(value.get('fence')) is int and value['fence']>0,'fence required')
 require(value.get('idempotency_key')==value['operation']+':'+value['phase'],'idempotency identity mismatch')
 require(re.fullmatch(r'[a-z0-9][a-z0-9-]{0,62}',value['operation']) is not None,'invalid operation key')
 require(value['adapter_uid']==ADAPTER and value['workload_uid']==WORKLOAD,'fixed Dell canary identity required')
 target=value.get('target'); require(target=={'host_uid':HOST,'gpu_uuid':UUID,'profile_uid':PROFILE},'exact Dell target required')
 require(isinstance(value['source'],dict) and set(value['source'])=={'host_uid','gpu_uuid','profile_uid'},'source placement required')
 require(re.fullmatch(r'sha256:[a-f0-9]{64}',value['plan_digest']) is not None,'plan digest required')
 return value

def profile_contract(broker):
 """Read-only registration pins for the fixed canary's host-memory profile."""
 spec=broker.spec(FIXED_INPUT,TEMPLATE)
 pins={'policy':broker.policy,'owner_sources':{name:hashlib.sha256((broker.root/name).read_bytes()).hexdigest()
         for name in ('scripts/resource_broker.py','scripts/resource_remote.py','scripts/resource_health.py','scripts/fleet.py','graph/hosts.json')},
       'code_sha256':spec['code_sha256'],'input':spec['input'],
       'adapter_sha256':hashlib.sha256(Path(__file__).read_bytes()).hexdigest()}
 return {'host_uid':HOST,'gpu_uuid':UUID,'profile_uid':PROFILE,'runtime_identity':RUNTIME,
         'memory_source_pins':{'owner_contract':digest(pins)},'owner_host_memory_bytes':LIMIT,
         'owner_gpu_memory_bytes':0,'scope':'FIXED_COPY_CANARY_RAM_HOLD; NO_VRAM_RESERVATION'}

def _memory_request(request,broker):
 required=request.get('memory_requirement')
 if required is None:return None
 require(isinstance(required,dict) and set(required)=={'host_memory_bytes','gpu_memory_bytes','domains'},'memory requirement fields')
 require(type(required['host_memory_bytes']) is int and required['host_memory_bytes']==LIMIT and
         type(required['gpu_memory_bytes']) is int and required['gpu_memory_bytes']==0,
         'fixed Dell canary requires 1GiB RAM and grants no VRAM reservation')
 rows=required['domains'];require(isinstance(rows,list) and len(rows) in {1,2},'fixed memory domains required')
 expected={HOST+':ram':('RAM',LIMIT),HOST+':'+UUID+':vram':('VRAM',0)}
 seen=set();identities=[];contract=profile_contract(broker)
 try:
  from .rebalance_memory import _identity
 except ImportError:
  from rebalance_memory import _identity
 for row in rows:
  require(isinstance(row,dict) and set(row)=={'identity','domain','owner_minimum_bytes'},'memory domain fields')
  domain=row['domain'];require(isinstance(domain,dict) and set(domain)=={'uid','kind'} and domain['uid'] in expected and domain['uid'] not in seen,'unregistered memory domain')
  kind,minimum=expected[domain['uid']]
  require(domain['kind']==kind and type(row['owner_minimum_bytes']) is int and row['owner_minimum_bytes']==minimum,'memory domain minimum differs')
  identity=_identity(row['identity'])
  require(identity['workload_uid']==WORKLOAD and identity['workload_revision']==TEMPLATE and
          identity['profile_uid']==PROFILE and identity['runtime_identity']==RUNTIME and
          identity['source_pins'].get('owner_contract')==contract['memory_source_pins']['owner_contract'],
          'memory profile owner identity differs')
  identities.append(identity);seen.add(domain['uid'])
 require(HOST+':ram' in seen and all(item==identities[0] for item in identities),'memory identity/domain set differs')
 return required

def _allocation(job):
 allocation=job.get('allocation') or {}
 require(allocation.get('host_uid')==HOST and allocation.get('profile_uid')==PROFILE and allocation.get('memory_bytes')==LIMIT,
         'native allocation differs from fixed profile')
 require(job['spec']['template']==TEMPLATE and job['spec']['limits']['memory_max_bytes']==LIMIT and
         json.loads(job['spec']['input']['input_inline'])=={'uuid':UUID,'buffer_bytes':1048576},'native fixed spec differs')
 require(sum(isinstance(row,dict) and row.get('uuid')==UUID for row in allocation.get('devices',[]))==1,'native GPU UUID differs')
 return allocation

def _measurements(job):
 runner=job.get('runner') or {};receipt=runner.get('receipt') or {}
 require(runner.get('termination_confirmed') is True and runner.get('execution_confirmed') is True and
         receipt.get('run_id')==job['run_id'] and receipt.get('outcome')=='SUCCEEDED' and receipt.get('limits_verified') is True and
         receipt.get('input')==job['spec']['input'] and receipt.get('allocation_bytes')==1048576,'native verified canary receipt required')
 duration=receipt.get('canary_elapsed_seconds')
 require(type(duration) in (int,float) and math.isfinite(duration) and 0<duration<=30 and
         receipt.get('measurement_scope')=='CUDA_INIT_ALLOC_COPY_VERIFY_RELEASE','native measured canary duration required')
 return [{'workload_uid':WORKLOAD,'duration_ms':duration*1000,'verified':True}]

def _receipt(request, **extra):
 value={'schema':'omc-rebalance-owner-result/1','operation':request['operation'],'fence':request['fence'],
        'phase':request['phase'],'idempotency_key':request['idempotency_key'],'plan_digest':request['plan_digest'],
        'adapter_uid':request['adapter_uid'],'workload_uid':request['workload_uid'],'target':request['target'],'status':'OK'}
 value.update(extra); return value

def _binding(request):
 identity={key:value for key,value in request.items() if key not in {'phase','idempotency_key'}}
 return {'operation':request['operation'],'fence':request['fence'],'plan_digest':request['plan_digest'],
         'request_identity_digest':digest(identity)}

def _bound_job(broker, request, create=False):
 rows=[j for j in broker.jobs() if j.get('owner_binding')==_binding(request)]
 require(len(rows)<=1,'duplicate OMC owner binding')
 if rows: return rows[0]
 require(create,'owner reservation is not bound')
 # The input is source-controlled.  Nothing from an OMC plan can become a
 # Dashboard path, payload, template, or remote command.
 require(FIXED_INPUT.is_file() and not FIXED_INPUT.is_symlink(),'fixed Dell input unavailable')
 key='omc:'+request['operation']+':'+str(request['fence'])
 job=broker.submit(FIXED_INPUT,key,TEMPLATE)
 return broker.bind_owner(job['job_id'],request['operation'],request['fence'],request['plan_digest'],
                          request_identity_digest=_binding(request)['request_identity_digest'])

def execute(request, broker):
 """Apply one owner phase through an injected native Broker (testable)."""
 request=_request(request)
 if request['phase']=='observe':
  snapshot=broker.observe()
  return _receipt(request, observation_digest=digest(snapshot))
 if request['phase'] in {'reserve','stage'}:
  _memory_request(request,broker)
 job=_bound_job(broker,request,create=request['phase']=='reserve')
 job=broker.owner_binding_current(job['job_id'])
 if request['phase']=='reserve':
  job=broker.reserve(job['job_id'],job['revision'])
  require(job['state'] in {'RESERVED','START_INTENT','RUNNING','GATED','UNKNOWN','VERIFIED'},'reserve refused')
  _allocation(job)
  required=request.get('memory_requirement')
  memory=None
  if required is not None:
   memory={'reservation_id':job['reservation_id'],'host_memory_bytes':LIMIT,'gpu_memory_bytes':0,'domains':required['domains']}
  return _receipt(request,job_id=job['job_id'],reservation_id=job['reservation_id'],run_id=job['run_id'],state=job['state'],memory_reservation=memory)
 if request['phase']=='stage':
  require(job['state'] in {'RESERVED','START_INTENT','RUNNING','GATED','UNKNOWN','VERIFIED'},'stage requires reserved fence')
  _allocation(job)
  job=broker.stage(job['job_id'],job['revision'])
  require(job['state'] in {'START_INTENT','RUNNING','GATED','UNKNOWN','VERIFIED'},'native stage failed')
  return _receipt(request,job_id=job['job_id'],reservation_id=job['reservation_id'],run_id=job['run_id'],state=job['state'])
 if request['phase']=='verify':
  # A bounded wait reconciles the same run; it never launches another attempt.
  deadline=time.monotonic()+10
  while job['state'] not in {'VERIFIED','FAILED','CANCELLED','TIMED_OUT','UNKNOWN'} and time.monotonic()<deadline:
   job=broker.reconcile(job['job_id'])
   if job['state']!='VERIFIED':time.sleep(.25)
  if job['state']=='UNKNOWN':job=broker.reconcile(job['job_id'])
  require(job['state']=='VERIFIED' and job.get('reservation_active') is True,'Dell canary not verified and held')
  _allocation(job);_measurements(job)
  return _receipt(request,job_id=job['job_id'],reservation_id=job['reservation_id'],run_id=job['run_id'],state='VERIFIED')
 if request['phase']=='commit':
  require(job['state'] in {'VERIFIED','SUCCEEDED'},'only verified held fence may commit')
  _allocation(job);measurements=_measurements(job)
  if job['state']=='VERIFIED':job=broker.commit(job['job_id'],job['revision'])
  require(job['state']=='SUCCEEDED' and job.get('reservation_active') is False and
          job.get('commit_fencing_generation')==job['fencing_generation'],'native commit release proof required')
  return _receipt(request,job_id=job['job_id'],reservation_id=job['reservation_id'],run_id=job['run_id'],
                  state='SUCCEEDED',reservation_active=False,measurements=measurements)
 # Never cancel/rollback an ambiguous START_INTENT/RUNNING/UNKNOWN execution.
 # A runtime ROLLED_BACK result is allowed to unblock a later operation, so
 # prove native release and the same durable fence on every replay as well.
 if job['state']=='ROLLED_BACK':
  require(job.get('reservation_active') is False and job.get('rollback_fencing_generation')==job.get('fencing_generation'),
          'native rollback release/fence proof required')
  return _receipt(request,job_id=job['job_id'],reservation_id=job['reservation_id'],run_id=job['run_id'],state='ROLLED_BACK',reservation_active=False)
 if job['state']=='QUEUED':job=broker.cancel(job['job_id'],job['revision'])
 if job['state'] in {'CANCELLED','FAILED','TIMED_OUT'} and job.get('reservation_active') is False:
  return _receipt(request,job_id=job['job_id'],state=job['state'],reservation_active=False)
 require(job['state'] in {'RESERVED','VERIFIED'},'ambiguous execution retains owner lease')
 job=broker.rollback(job['job_id'],job['revision'])
 require(job.get('state')=='ROLLED_BACK' and job.get('reservation_active') is False and
         job.get('rollback_fencing_generation')==job.get('fencing_generation'),
         'native rollback release/fence proof required')
 return _receipt(request,job_id=job['job_id'],reservation_id=job['reservation_id'],run_id=job['run_id'],
                 state='ROLLED_BACK',reservation_active=False)

def main(argv=None):
 parser=argparse.ArgumentParser(description=__doc__)
 parser.add_argument('phase',choices=('profile','observe','reserve','stage','verify','commit','rollback'))
 parser.add_argument('--request',type=Path)
 args=parser.parse_args(argv)
 try:
  require((args.phase=='profile')==(args.request is None),'effect phase requires --request; profile accepts none')
  if str(DASHBOARD_ROOT/'scripts') not in sys.path: sys.path.insert(0,str(DASHBOARD_ROOT/'scripts'))
  import resource_broker
  try:
   from .network_transfer_probe import verify_shared_owner
  except ImportError:
   from network_transfer_probe import verify_shared_owner
  require(verify_shared_owner(DASHBOARD_ROOT)==DASHBOARD_ROOT,'shared broker owner changed')
  if args.phase=='profile':
   # Broker.spec is a pure native input/code validator. Do not initialize its
   # SQLite ledger just to describe this registered fixed profile.
   from types import SimpleNamespace
   import resource_remote
   owner=SimpleNamespace(root=DASHBOARD_ROOT,policy=resource_broker.load_policy(DASHBOARD_ROOT),
                         remote_runner=resource_remote.RemoteGpuRunner(DASHBOARD_ROOT))
   owner.spec=lambda path,template:resource_broker.Broker.spec(owner,path,template)
   path=Path(__file__).resolve()
   result={'schema':'omc-gpu-owner-registration-preview/1','execution_authority':False,
           'profile':profile_contract(owner),'workload_uid':WORKLOAD,'workload_revision':TEMPLATE,
           'runtime_config':{'schema':'omc-rebalance-runtime-config/1','canary_workloads':[WORKLOAD],
             'adapters':{HOST:{'uid':ADAPTER,'executable':str(path),'sha256':hashlib.sha256(path.read_bytes()).hexdigest(),
                              'timeout_seconds':30,'fencing':'MONOTONIC_ENFORCED'}}}}
   print(json.dumps(result,sort_keys=True,separators=(',',':')));return 0
  with args.request.open('rb') as stream:raw=stream.read(2*1024*1024+1)
  require(len(raw)<=2*1024*1024,'request exceeds budget')
  request=_request(json.loads(raw),args.phase)
  print(json.dumps(execute(request,resource_broker.Broker(root=DASHBOARD_ROOT)),sort_keys=True,separators=(',',':')))
  return 0
 except (OSError,ValueError,json.JSONDecodeError) as error:
  print('error: '+str(error),file=sys.stderr); return 2

if __name__=='__main__': raise SystemExit(main())
