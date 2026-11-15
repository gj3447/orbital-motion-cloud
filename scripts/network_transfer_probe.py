#!/usr/bin/env python3
"""Bounded dev-01/DGX SSH stream diagnostic; it is not a resource lease."""
from __future__ import annotations
import argparse, fcntl, hashlib, json, os, resource, signal, subprocess, sys, time, uuid, shlex, selectors
from pathlib import Path

HERE=Path(__file__).resolve().parent; ROOT=HERE.parent
PAYLOAD_BYTES=1<<20; WARMUPS=1; SAMPLES=3; TTL=90
LIMITS={"parent_address_space_bytes":128<<20,"parent_cpu_seconds":4,"remote_address_space_bytes":128<<20,"remote_cpu_seconds":2,"remote_alarm_seconds":12,"operation_wall_seconds":60,"stdout_extra_bytes":8192,"stderr_bytes":8192}
SESSION_TIMEOUT_SECONDS=12
try:
 from . import metahumo_native
except ImportError:
 import metahumo_native
RUN_DEADLINE=None

def remaining(maximum):
 if RUN_DEADLINE is None: return maximum
 value=min(maximum,RUN_DEADLINE-time.monotonic())
 if value<=0: raise TimeoutError("diagnostic total wall budget expired")
 return value

def digest(v): return hashlib.sha256(json.dumps(v,sort_keys=True,separators=(",",":"),ensure_ascii=False).encode()).hexdigest()
def sha(p): return hashlib.sha256(Path(p).read_bytes()).hexdigest()
def require(ok,msg):
 if not ok: raise RuntimeError(msg)
def _limit_parent(): resource.setrlimit(resource.RLIMIT_AS,(LIMITS["parent_address_space_bytes"],)*2); resource.setrlimit(resource.RLIMIT_CPU,(LIMITS["parent_cpu_seconds"],)*2)
def _bounded(raw,n):
 require(len(raw)<=n,"bounded output exceeded"); return raw
def owner_call(owner,*args,timeout=12):
 if args == ("status",):
  # Keep the owner's read-only validation, but do not serialize full historical
  # job payloads across this boundary. Every reservation flag is still retained.
  code = """import json,sys
from pathlib import Path
sys.path.insert(0,str(Path(sys.argv[1])/'scripts'))
import resource_broker
v=resource_broker.read_status(root=Path(sys.argv[1]))
v={k:v[k] for k in ('ledger_state','observation_fresh','resources','jobs')}
v['jobs']=[{'reservation_active':j['reservation_active']} for j in v['jobs']]
print(json.dumps(v))
"""
  return subprocess.run([sys.executable,"-c",code,str(owner)],cwd=owner,text=True,capture_output=True,timeout=remaining(timeout),check=False)
 return subprocess.run([sys.executable,str(owner/"scripts"/"resource_broker.py"),*args],cwd=owner,text=True,capture_output=True,timeout=remaining(timeout),check=False)
def verify_shared_owner(owner):
 owner=Path(owner).resolve(); require(owner.is_absolute(),"owner must be absolute")
 rows=[]
 for unit in ("resource-dispatch.service","resource-observe.service"):
  r=subprocess.run(["systemctl","--user","show",unit,"--property=WorkingDirectory","--value"],text=True,capture_output=True,timeout=remaining(5),check=False)
  require(r.returncode==0 and r.stdout.strip(),"live owner verification unavailable"); rows.append(Path(r.stdout.strip()).resolve())
 require(all(x==owner for x in rows),"owner is not the live shared broker checkout"); return owner
def live_boots(owner):
 r=owner_call(owner,"status"); require(r.returncode==0,"owner status unavailable")
 value=json.loads(_bounded(r.stdout.encode(),2<<20)); require(value.get("observation_fresh") is True,"owner observation is not fresh")
 rows={x.get("host_uid"):x for x in value.get("resources",[]) if isinstance(x,dict)}
 out={}
 for uid in ("host:dev-01","host:dgx"):
  row=rows.get(uid,{}); boot=(row.get("observation") or {}).get("boot_id"); require(row.get("status")=="OK" and isinstance(boot,str) and boot,"fresh boot observation missing: "+uid); out[uid]=boot
 return out
def no_active(owner):
 r=owner_call(owner,"status"); require(r.returncode==0,"owner status unavailable")
 v=json.loads(_bounded(r.stdout.encode(),2<<20)); require(v.get('ledger_state')=='READY' and isinstance(v.get('jobs'),list),"shared ledger not ready"); require(not any(j.get("reservation_active") for j in v['jobs']),"shared execution has active reservation")
def route(owner):
 fleet=owner/"scripts"/"fleet.py"; hosts=owner/"graph"/"hosts.json"; require(fleet.is_file() and hosts.is_file(),"owner fleet sources missing")
 h=json.loads(hosts.read_text()); rows=[x for x in h.get("hosts",[]) if x.get("uid")=="host:dgx"]
 require(len(rows)==1 and rows[0].get("probe")=="dgx","registered DGX route changed")
 native=metahumo_native.transport(); entry,registration_sha=native.registration(owner,'host:dgx','dgx')
 actual={'kind':'SIGNED_NATIVE_RPC','alias':'dgx','user':entry['ssh_user'],
     'artifact_sha256':entry['binary_sha256'],'registration_sha256':registration_sha,
     'transport_sha256':sha(owner/'scripts/resource_native.py')}
 return {'fleet_sha256':sha(fleet),'hosts_sha256':sha(hosts),'route':actual,
     'route_uid':'access:host:dgx','route_digest':'sha256:'+digest({'host':rows[0],'native':actual})},native.ssh_argv(entry)
def one(argv,direction,source_boot,target_boot):
 require(direction in ('dev_to_dgx','dgx_to_dev'), 'diagnostic direction')
 data=hashlib.shake_256(direction.encode()).digest(PAYLOAD_BYTES); want=hashlib.sha256(data).hexdigest()
 start=time.monotonic()
 receipt=metahumo_native.call('dgx','diagnostic',{'kind':'ssh_transfer','direction':direction,
     'payload_hex':data.hex() if direction=='dev_to_dgx' else ''},timeout=remaining(SESSION_TIMEOUT_SECONDS))
 elapsed=(time.monotonic()-start)*1000
 remote_boot=target_boot if direction=='dev_to_dgx' else source_boot
 require(receipt.get('bytes')==PAYLOAD_BYTES and receipt.get('sha256')==want and receipt.get('boot_id')==remote_boot
     and receipt.get('boot_id_after')==remote_boot,'native transfer receipt mismatch')
 if direction=='dgx_to_dev':
  require(receipt.get('payload_hex')==data.hex(),'reverse payload hash mismatch')
 else: require(receipt.get('payload_hex')=='','unexpected return payload')
 # Keep evidence bounded; decoded payload is checked above, not retained again.
 receipt={k:v for k,v in receipt.items() if k!='payload_hex'}
 return {'elapsed_ms':elapsed,'payload_bytes':PAYLOAD_BYTES,'payload_sha256':want,
     'source_boot_id':source_boot,'target_boot_id':target_boot,'verified':True,
     'remote_receipt':receipt,'direction':direction}
def profile(argv,direction,boots,definition):
 source,target=("host:dev-01","host:dgx") if direction=="dev_to_dgx" else ("host:dgx","host:dev-01")
 try:
  rows=[one(argv,direction,boots[source],boots[target]) for _ in range(WARMUPS+SAMPLES)]
  p={"schema":"omc-ssh-transfer-profile/1","uid":"omc:network-profile:"+direction,"from_host_uid":source,"to_host_uid":target,"observer_host_uid":"host:dev-01","source_boot_id":boots[source],"target_boot_id":boots[target],"definition":definition,"definition_digest":"sha256:"+digest(definition),"payload_bytes":PAYLOAD_BYTES,"warmups":rows[:1],"samples":rows[1:],"observed_at_epoch":time.time(),"ttl_seconds":TTL,"status":"VERIFIED","physical_link_bandwidth":"UNKNOWN","network_rtt_us":"UNKNOWN"}; p["profile_digest"]="sha256:"+digest(p); return p
 except Exception as e: return {"schema":"omc-ssh-transfer-profile/1","uid":"omc:network-profile:"+direction,"from_host_uid":source,"to_host_uid":target,"observer_host_uid":"host:dev-01","status":"FAILED","reason":str(e)[:500],"payload_bytes":PAYLOAD_BYTES,"warmups":[],"samples":[],"physical_link_bandwidth":"UNKNOWN","network_rtt_us":"UNKNOWN"}
def main(argv=None):
 global RUN_DEADLINE
 parser=argparse.ArgumentParser(description=__doc__)
 parser.add_argument("--owner",required=True,type=Path)
 parser.add_argument("--out",required=True,type=Path)
 parser.add_argument("--refresh",action="store_true",help="replace an existing diagnostic result; does not refresh owner observations")
 ns=parser.parse_args(argv)
 _limit_parent()
 RUN_DEADLINE=time.monotonic()+LIMITS['operation_wall_seconds']
 try:
  require(not any(p.is_symlink() for p in (ns.out,*ns.out.parents)),"output path may not contain symlinks")
  require(not ns.out.exists() or (ns.refresh and ns.out.is_file()),"output exists; use --refresh for a regular result")
  owner=verify_shared_owner(ns.owner)
  lock=owner/".cache/resource-broker/execution.lock"
  require(lock.is_file() and not any(p.is_symlink() for p in (lock,*lock.parents)),"existing direct shared execution lock required")
  with lock.open("a") as handle:
   try: fcntl.flock(handle,fcntl.LOCK_EX|fcntl.LOCK_NB)
   except BlockingIOError: raise RuntimeError("shared execution lock is busy")
   no_active(owner)
   before=live_boots(owner)
   require(Path('/proc/sys/kernel/random/boot_id').read_text().strip()==before['host:dev-01'],"local boot does not match owner observation")
   pins,base=route(owner)
   config=subprocess.run([*base[:1],'-G',*base[1:]],capture_output=True,timeout=remaining(5),check=True)
   config_bytes=_bounded(config.stdout,65536)
   version=subprocess.run(['ssh','-V'],capture_output=True,text=True,timeout=remaining(2),check=True)
   definition={"protocol":"DW_SIGN_SSH_JSON_HEX_GENERATED_BYTES_V2","route_uid":pins["route_uid"],
      "route_digest":pins["route_digest"],"payload_bytes":PAYLOAD_BYTES,
      "worker_sha256":metahumo_native.transport().artifact_pin(owner,"host:dgx"),"client_sha256":sha(__file__),
      "connection_mode":"NEW_NO_MULTIPLEX","compression":"DISABLED","limits":LIMITS,
      "ssh_version":version.stderr.strip(),'ssh_argv_sha256':digest(base),
      'effective_ssh_config_sha256':hashlib.sha256(config_bytes).hexdigest(),'negotiated_cipher':'UNKNOWN',
      "diagnostic_scope":"DIAGNOSTIC_NOT_RESOURCE_LEASE"}
   profiles=[profile(base,direction,before,definition) for direction in ('dev_to_dgx','dgx_to_dev')]
   post_reason=None
   try:
    after=live_boots(owner)
    require(after==before and Path('/proc/sys/kernel/random/boot_id').read_text().strip()==before['host:dev-01'],"boot changed during diagnostic")
   except (RuntimeError,ValueError,OSError,subprocess.SubprocessError,TimeoutError) as error:
    after={}
    post_reason=str(error)
    for row in profiles:
     row.update(status='FAILED',reason='postcheck: '+post_reason)
     row.pop('profile_digest',None)
     row['profile_digest']='sha256:'+digest(row)
   complete=all(p['status']=='VERIFIED' for p in profiles)
   value={"schema":"omc-ssh-transfer-measurements/1",'status':'VERIFIED' if complete else 'FAILED',
      "profiles":profiles,"provenance":{**pins,"source_boots_before":before,'source_boots_after':after,
      "operation_scope":"DIAGNOSTIC_NOT_RESOURCE_LEASE","total_payload_bytes":PAYLOAD_BYTES*8,
      'payload_budget_kind':'FIXED_MAXIMUM; FAILED_ATTEMPTS_MAY_TRANSFER_LESS'}}
   ns.out.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
   tmp=ns.out.with_name(ns.out.name+"."+uuid.uuid4().hex+".tmp")
   try:
    with tmp.open('x',encoding='utf-8') as stream:
     os.chmod(tmp,0o600)
     json.dump(value,stream,sort_keys=True,ensure_ascii=False,allow_nan=False)
     stream.write('\n')
    os.replace(tmp,ns.out)
   finally: tmp.unlink(missing_ok=True)
   print(json.dumps({'status':value['status'],'out':str(ns.out),'profiles':[
      {'uid':p['uid'],'status':p['status'],'reason':p.get('reason')} for p in profiles]}))
   return 0 if complete else 2
 except (RuntimeError,ValueError,OSError,subprocess.SubprocessError,TimeoutError) as error:
  print(json.dumps({'status':'BLOCKED','reason':str(error)}))
  return 2
 finally: RUN_DEADLINE=None
if __name__=="__main__": raise SystemExit(main())
