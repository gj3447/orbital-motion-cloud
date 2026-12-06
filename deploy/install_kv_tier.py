#!/usr/bin/env python3
"""Prepare stopped KV containers and publish their exact native owner profiles.

No model starts here. The existing broker reserves model+query memory before
the signed native endpoint can start a fixed root unit. Source and keys stay DW.
"""
import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from scripts.resource_state import location as resource_state
from deploy.install_resource_native import Admin, OWNER
from scripts import kv_tier_contract as contract
from scripts import p2p_release as release
sys.path.insert(0,str(OWNER/'scripts'))
import resource_kv
import resource_native as native

MODEL_CACHE='/opt/local-path-provisioner/pvc-d48aba84-d255-43e6-bdff-3ff6e8db44e2_ai_vllm-hf-cache/hub/models--Qwen--Qwen3-4B'

def unit_text(plan,cid):
    contract.validate_plan(plan)
    contract.require(re.fullmatch('[a-f0-9]{64}',cid),'Exact container ID required')
    proxy=plan['container_name']+'-proxy.service'
    return (f'[Unit]\nDescription=OMC isolated KV comparison {plan["operation_id"]} {plan["mode"]}\n'
            f'After=docker.service {proxy}\nRequires=docker.service {proxy}\nBindsTo={proxy}\n\n[Service]\nType=exec\nUser=root\n'
            f'ExecStart=/usr/bin/docker start --attach {cid}\n'
            f'ExecStop=/usr/bin/docker stop --time 10 {cid}\n'
            f'ExecStopPost=/usr/bin/docker stop --time 10 {cid}\n'
            f'ExecStopPost=/usr/bin/systemctl stop --no-block {proxy}\n'
            'Restart=no\nRuntimeMaxSec=900\nTimeoutStartSec=30\nTimeoutStopSec=30\nKillMode=control-group\n'
            'MemoryMax=128M\nMemorySwapMax=0\nCPUQuota=25%\nTasksMax=32\nOOMPolicy=stop\n'
            'NoNewPrivileges=yes\nPrivateTmp=yes\nProtectHome=yes\nProtectSystem=strict\n').encode()

def proxy_unit_text(plan):
    contract.validate_plan(plan)
    # The listener must be created in the host mount namespace: AppArmor's
    # unprivileged_userns profile rejects a Docker-bound disconnected path.
    # This fixed unprivileged relay retains no request body and exposes no TCP.
    return (f'[Unit]\nDescription=OMC fixed KV Unix socket relay {plan["operation_id"]} {plan["mode"]}\n'
            '\n[Service]\nType=exec\nUser=omc-worker\nGroup=omc-worker\n'
            f'ExecStart=/usr/bin/socat -T30 UNIX-LISTEN:{plan["socket"]},mode=0600,fork UNIX-CONNECT:{plan["backend_socket"]}\n'
            f'ExecStopPost=/usr/bin/rm -f -- {plan["socket"]}\n'
            'Restart=no\nRuntimeMaxSec=900\nTimeoutStopSec=5\nKillMode=control-group\nSuccessExitStatus=143 SIGTERM\n'
            'MemoryMax=64M\nMemorySwapMax=0\nCPUQuota=25%\nTasksMax=16\nOOMPolicy=stop\n'
            'NoNewPrivileges=yes\nUMask=0077\n').encode()

def sudo_rules(profiles):
    lines=[]
    for mode,p in sorted(profiles.items()):
        resource_kv.profile(p,mode)
        commands=[f'/usr/bin/docker inspect {p["container_id"]}',
                  f'/usr/bin/docker logs --tail 512 {p["container_id"]}',
                  f'/usr/bin/systemctl show {p["unit"]}',
                  f'/usr/bin/systemctl start --no-block {p["unit"]}',
                  f'/usr/bin/systemctl stop --no-block {p["unit"]}',
                  f'/usr/bin/systemctl show {p["proxy_unit"]}',
                  f'/usr/bin/systemctl stop --no-block {p["proxy_unit"]}',
                  f'/usr/bin/du -s -x -B1 -- {p["disk_path"]}']
        lines += ['omc-worker ALL=(root) NOPASSWD: '+s+'\n' for s in commands]
    return ''.join(lines).encode()

def atomic(path,raw,expected=None):
    path=Path(path)
    if expected is not None: contract.require(path.read_bytes()==expected,'Concurrent owner update: '+str(path))
    fd,tmp=tempfile.mkstemp(prefix='.kv-publish-',dir=path.parent)
    try:
        with os.fdopen(fd,'wb') as stream: stream.write(raw);stream.flush();os.fsync(stream.fileno())
        os.replace(tmp,path)
        fd=os.open(path.parent,os.O_RDONLY|os.O_DIRECTORY)
        try:os.fsync(fd)
        finally:os.close(fd)
    finally:
        if os.path.exists(tmp):os.unlink(tmp)

def immutable(path,raw,limit=16384):
    """Publish once; replay accepts exactly the same protected bytes."""
    path=Path(path)
    contract.require(type(limit) is int and 0<limit<=32768 and len(raw)<=limit,'Immutable KV data bound')
    if path.exists() or path.is_symlink():
        contract.require(native.secure_read(path,limit)==raw,'KV registration already differs: '+str(path));return
    fd,tmp=tempfile.mkstemp(prefix='.kv-register-',dir=path.parent)
    try:
        with os.fdopen(fd,'wb') as stream:stream.write(raw);stream.flush();os.fsync(stream.fileno())
        try:os.link(tmp,path)
        except FileExistsError:
            contract.require(native.secure_read(path,limit)==raw,'Concurrent KV registration differs')
        fd=os.open(path.parent,os.O_RDONLY|os.O_DIRECTORY)
        try:os.fsync(fd)
        finally:os.close(fd)
    finally:os.unlink(tmp)

def unchanged(admin,pins):
    for path,raw in pins['local'].items():
        contract.require(Path(path).read_bytes()==raw,'Shared owner policy changed during KV preparation: '+path)
    contract.require(admin.root('/usr/bin/cat','/etc/omc/resource/policy.json')==pins['root'],
                     'Shared native policy changed during KV preparation')

def registration(code):
    return {'schema':'omc-kv-tier-registration/2','host_uid':'host:dgx','image':contract.IMAGE,
            'model':'Qwen/Qwen3-4B','revision':contract.REVISION,'model_cache':MODEL_CACHE,
            'work_root':'/var/lib/omc-kv-tier','uid':994,'gid':981,
            'gpu_uuid':'GPU-ffed5bca-3452-8e9e-03fb-b2a4d8f40bc5','vllm_version':'0.25.1','lmcache_version':'0.5.1',
            'entry_sha256':code,'native_entry':f'/usr/local/lib/omc/kv-entry/{code}/omc-kv-entry'}

def install_entry(admin,entry_sha):
    binary=resource_state(ROOT)/'bin/aarch64/omc-kv-entry'
    raw=release.read(binary,2<<20)
    contract.require(release.platform(raw)=='aarch64' and hashlib.sha256(raw).hexdigest()==entry_sha,'Static entry identity')
    keys=ROOT/'.cache/native-resource/dgx/keys'
    artifact=ROOT/'.cache/native-resource/kv-entry'/entry_sha
    artifact.parent.mkdir(parents=True,exist_ok=True)
    if not artifact.exists():release.release(binary,keys/'signing.pem',artifact,artifact='omc-kv-entry')
    _,files=release.verified_release(artifact,keys/'signing.pub.der')
    target=f'/usr/local/lib/omc/kv-entry/{entry_sha}'
    admin.root('/usr/bin/install','-d','-o','root','-g','root','-m','755',target)
    for name,data in files.items():admin.file(target+'/'+name,data,'755' if name=='omc-kv-entry' else '644')
    admin.root('/usr/bin/openssl','pkeyutl','-verify','-rawin','-pubin','-keyform','DER','-inkey','/etc/omc/resource/dw.pub.der',
               '-in',target+'/release.json','-sigfile',target+'/release.sig')
    check=json.loads(admin.root(target+'/omc-kv-entry','--self-check'))
    contract.require(check=={'schema':'omc-kv-entry/1','uid':994,'gid':981,'fixed_modes':['baseline','disk']},'Static entry self-check failed')

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--operation-id',required=True)
    parser.add_argument('--apply',action='store_true')
    args=parser.parse_args()
    code=hashlib.sha256((resource_state(ROOT)/'bin/aarch64/omc-resource-endpoint').read_bytes()).hexdigest()
    entry=hashlib.sha256((resource_state(ROOT)/'bin/aarch64/omc-kv-entry').read_bytes()).hexdigest()
    plans={mode:contract.plan(registration(entry),args.operation_id,mode) for mode in ('baseline','disk')}
    if not args.apply:
        print(json.dumps({'plans':plans,'models_started':False,'owner_reservation_required':True},indent=2));return
    out=resource_state(ROOT)/'ops/kv-tier'/args.operation_id
    out.mkdir(parents=True,mode=0o700,exist_ok=True)
    receipt_path=out/'provision.json'
    receipt=json.loads(receipt_path.read_bytes()) if receipt_path.exists() else {'schema':'omc-kv-provision/1','operation_id':args.operation_id,'code_sha256':code,'entry_sha256':entry,'containers':{},'stage':'PREPARE'}
    contract.require(receipt['operation_id']==args.operation_id and receipt['code_sha256']==code and receipt['entry_sha256']==entry,'Provision identity changed')
    def save(stage): receipt['stage']=stage;atomic(receipt_path,json.dumps(receipt,indent=2).encode())
    with (OWNER/'.cache/resource-broker/execution.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        jobs=json.loads(subprocess.run([sys.executable,str(OWNER/'scripts/resource_broker.py'),'status'],check=True,capture_output=True,timeout=15).stdout)['jobs']
        contract.require(not any(j.get('reservation_active') for j in jobs),'Active owner reservation blocks provisioning')
        reg_path=native.registration_path(OWNER);reg_before=native.secure_read(reg_path,16384)
        policy_path=OWNER/'graph/resource-policy.json';policy_before=policy_path.read_bytes();owner=json.loads(policy_before)
        recipe=resource_kv.policy(owner.get('remote_kv_audit'))
        contract.require('registry_directory' in recipe,'Run the one-time KV registry upgrade before preparing operations')
        admin=Admin('dgx')
        root_before=admin.root('/usr/bin/cat','/etc/omc/resource/policy.json');root_policy=json.loads(root_before)
        contract.require(root_policy.get('schema')=='omc-resource-owner-policy/3' and
                         root_policy.get('kv_registry')=='kv-services' and root_policy.get('artifact_sha256')==code
                         and native.artifact_pin(OWNER,'host:dgx')==code,'Static native KV registry release differs')
        pins={'local':{str(reg_path):reg_before,str(policy_path):policy_before},'root':root_before}
        local_registration=OWNER/recipe['registry_directory']/(args.operation_id+'.json')
        root_registration='/etc/omc/resource/kv-services/'+args.operation_id+'.json'
        if receipt['stage']=='PUBLISHED':
            expected=native.encoded(receipt['registration'])
            contract.require(native.secure_read(local_registration,16384)==expected and
                             admin.root('/usr/bin/cat',root_registration)==expected,'Published KV registration changed')
            print(json.dumps({'stage':'PUBLISHED','receipt':str(receipt_path),'models_started':False}));return
        contract.require(admin.root('/usr/bin/id','-u','omc-worker').strip()==b'994' and
                         admin.root('/usr/bin/id','-g','omc-worker').strip()==b'981' and
                         admin.root('/usr/bin/id','-G','omc-worker').strip()==b'981',
                         'Dedicated query uid/gid or supplementary groups changed')
        existing=json.loads(admin.root('/usr/bin/docker','inspect','--format','{{json .State}}','vllm-receiver'))
        contract.require(existing['Running'] is True,'Existing receiver is not ready for isolated comparison')
        receipt['existing_receiver_before']=existing
        install_entry(admin,entry)
        contract.require(admin.root('/usr/bin/sha256sum',registration(entry)['native_entry']).decode().split()[0]==entry,'Native entry readback differs')
        contract.require(admin.root('/usr/bin/docker','image','inspect','--format','{{.Id}}',contract.IMAGE).strip().decode()==contract.IMAGE,'Pinned image unavailable')
        admin.root('/usr/bin/test','-x','/usr/bin/socat')
        contract.require(admin.root('/usr/bin/test','-d',MODEL_CACHE+'/snapshots/'+contract.REVISION)==b'','Pinned model snapshot unavailable')
        for path in ('/var/lib/omc-kv-tier','/var/lib/omc-kv-tier/'+args.operation_id):
            admin.root('/usr/bin/install','-d','-o','root','-g','981','-m','750',path)
        profiles={}
        for mode,plan in plans.items():
            directory=plan['directory'];save('PREPARE_'+mode.upper())
            admin.root('/usr/bin/install','-d','-o','root','-g','981','-m','750',directory)
            for suffix,perm in (('run','750'),('disk','700')):
                admin.root('/usr/bin/install','-d','-o','994','-g','981','-m',perm,directory+'/'+suffix)
            rows=admin.root('/usr/bin/docker','inspect',plan['container_name'],allowed=(0,1))
            observed=json.loads(rows) if rows else []
            contract.require(isinstance(observed,list) and len(observed)<=1,'Ambiguous container name')
            if observed:
                row=observed[0];cid=contract.verify_container(plan,row)
            else:
                argv=contract.docker_argv(plan)
                cid=admin.root(*argv).strip().decode()
                contract.require(re.fullmatch('[a-f0-9]{64}',cid),'Container create acknowledgement')
                receipt['containers'][mode]=cid;save('CREATED_'+mode.upper())
                row=json.loads(admin.root('/usr/bin/docker','inspect',cid))[0];contract.verify_container(plan,row)
            contract.require(row['State']['Status']=='created' and not row['State']['Running'],'Provisioning never restarts a used model container')
            receipt['containers'][mode]=cid
            unit=plan['container_name']+'.service';raw=unit_text(plan,cid)
            admin.file('/etc/systemd/system/'+unit,raw)
            proxy_unit=plan['container_name']+'-proxy.service';proxy_raw=proxy_unit_text(plan)
            admin.file('/etc/systemd/system/'+proxy_unit,proxy_raw)
            p={'schema':'omc-kv-service/2','mode':mode,'service_uid':f'omc:service:kv:{args.operation_id}:{mode}',
               'container_id':cid,'unit':unit,'unit_sha256':hashlib.sha256(raw).hexdigest(),'socket':plan['socket'],
               'proxy_unit':proxy_unit,'proxy_unit_sha256':hashlib.sha256(proxy_raw).hexdigest(),'backend_socket':plan['backend_socket'],
               'disk_path':directory+'/disk','model_id':plan['served_model'],'model_root':plan['model_path'],
               'plan_sha256':plan['plan_sha256'],'metadata_sha256':contract.digest(contract.metadata(row)),
               'operation_id':args.operation_id,'disk_budget_bytes':2<<30,'entry_sha256':entry}
            resource_kv.profile(p,mode);profiles[mode]=p;atomic(out/(mode+'.json'),json.dumps(plan,indent=2).encode())
        rules=sudo_rules(profiles);admin.root('/usr/sbin/visudo','-c','-f','-',data=rules)
        admin.file('/etc/sudoers.d/omc-worker-kv-'+args.operation_id,rules,'440')
        admin.root('/usr/bin/systemctl','daemon-reload')
        registration_value={'schema':'omc-kv-registration/1','operation_id':args.operation_id,
                            'artifact_sha256':code,'services':profiles}
        resource_kv.registration(registration_value,args.operation_id,code)
        unchanged(admin,pins)
        admin.file(root_registration,native.encoded(registration_value))
        receipt['profiles']=profiles;save('VERIFY_NATIVE_PROFILES')
        caps=native.call(OWNER,'host:dgx','dgx','capabilities',{'kv_operation_id':args.operation_id})
        contract.require(caps.get('native_boundary',{}).get('runtime_uid')==994 and caps.get('enforcement_available') is True,'Native runtime capability unavailable')
        for mode,p in profiles.items():
            row=caps.get('kv_profiles',{}).get(mode,{})
            contract.require(row.get('profile')==p and row.get('ready_to_start') is True,'Native KV profile readback failed: '+str(row.get('error',mode)))
        receiver=json.loads(admin.root('/usr/bin/docker','inspect','--format','{{json .State}}','vllm-receiver'))
        contract.require(receiver['Running'] and receiver['StartedAt']==existing['StartedAt'] and receiver['Pid']==existing['Pid'],'Existing receiver changed during preparation')
        unchanged(admin,pins)
        immutable(local_registration,native.encoded(registration_value))
        receipt['registration']=registration_value
        receipt['unchanged_shared_sha256']={path:hashlib.sha256(raw).hexdigest() for path,raw in pins['local'].items()}
        receipt['unchanged_root_policy_sha256']=hashlib.sha256(root_before).hexdigest()
        save('PUBLISHED')
        print(json.dumps({'stage':'PUBLISHED','receipt':str(receipt_path),'models_started':False,'source_transferred':False}))

if __name__=='__main__':main()
