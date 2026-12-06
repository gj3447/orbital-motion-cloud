#!/usr/bin/env python3
"""Retire only one proved-terminal KV operation, preserving results and policy.

There is no force-stop or shared-cache pruning. An active/uncertain model, proxy,
owner reservation or queued reference prevents cleanup. Original weights and
other operation directories are outside this command's fixed target paths.
"""
import argparse
import fcntl
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys
import time

ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
from scripts.resource_state import location as resource_state
from deploy.install_kv_tier import Admin,OWNER,atomic,contract,native,resource_kv


def terminal_jobs(jobs,op):
    selected=[j for j in jobs if j.get('spec',{}).get('service',{}).get('operation_id')==op]
    for job in selected:
        contract.require(job['state'] in {'SUCCEEDED','FAILED','CANCELLED','REJECTED'} and not job['reservation_active'],
                         'KV operation still has queued or active owner work')
        if job.get('run_id'):
            proof=(job.get('runner') or {}).get('service_termination',{})
            contract.require(proof.get('confirmed') is True and proof.get('proxy_confirmed') is True and
                             proof.get('container_id')==job['spec']['service']['container_id'],
                             'Owner lacks exact model/proxy termination proof')
    return selected


def stopped(profile,row,unit,proxy,jobs):
    resource_kv.profile(profile)
    contract.require(row['Id']==profile['container_id'] and row['Config']['Labels']['omc.operation']==profile['operation_id'] and
                     row['Config']['Labels']['omc.plan']==profile['plan_sha256'],'Retirement container identity differs')
    state=row['State']
    contract.require(state['Status'] in {'created','exited'} and state['Pid']==0 and
                     not any(state[k] for k in ('Running','Paused','Restarting')),'Retirement never stops a live container')
    for value in (unit,proxy):
        contract.require(value.get('ActiveState') in {'inactive','failed'} and value.get('MainPID')=='0',
                         'Model/proxy unit is not terminal')
    if state['Status']=='exited':
        matches=[j for j in jobs if j.get('run_id') and j['spec']['service']['container_id']==profile['container_id']]
        contract.require(len(matches)==1,'Used container requires its unique terminal owner run')
    return {'container_id':profile['container_id'],'state':state,'unit':unit,'proxy':proxy}


def props(admin,unit):
    raw=admin.root('/usr/bin/systemctl','show',unit,'--property=ActiveState,MainPID,InvocationID,LoadState')
    return dict(line.split('=',1) for line in raw.decode().splitlines() if '=' in line)


def terminal_native(leases,jobs,op):
    selected=[r for r in leases if r.get('operation_id')==op]
    for row in selected:
        contract.require(row.get('schema')=='omc-kv-lease/1' and row.get('status') in {'SUCCEEDED','FAILED','CANCELLED'} and
                         row.get('termination_confirmed') is True,'Native KV lease remains unresolved')
        matches=[j for j in jobs if j.get('run_id')==row['run_id'] and
                 j['spec']['service']['container_id']==row['container_id']]
        contract.require(len(matches)==1,'Native terminal lease lacks its owner job')
    return selected


def verify_absent(admin,op,profiles,local_reg):
    contract.require(not local_reg.exists() and not local_reg.is_symlink(),'Retired DW registration reappeared')
    paths=['/var/lib/omc-kv-tier/'+op,'/etc/omc/resource/kv-services/'+op+'.json','/etc/sudoers.d/omc-worker-kv-'+op]
    for profile in profiles.values():
        contract.require(not admin.root('/usr/bin/docker','inspect','--format','{{.Id}}',profile['container_id'],allowed=(0,1)).strip(),
                         'Retired container reappeared')
        paths.extend('/etc/systemd/system/'+profile[k] for k in ('unit','proxy_unit'))
    for path in paths:
        contract.require(not admin.root('/usr/bin/stat','-c','%i',path,allowed=(0,1)),'Retired operation path reappeared: '+path)


def retire(op,*,apply=False):
    contract.require(isinstance(op,str) and re.fullmatch('[a-f0-9]{32}',op),'Exact KV operation required')
    out=resource_state(ROOT)/'ops/kv-tier'/op
    provision=json.loads(native.secure_read(out/'provision.json',65536))
    contract.require(provision['operation_id']==op and provision['stage']=='PUBLISHED','Published operation required')
    registration=provision['registration'];profiles=resource_kv.registration(registration,op,provision['code_sha256'])
    receipt_path=out/'retirement.json';prior=json.loads(native.secure_read(receipt_path,65536)) if receipt_path.exists() else None
    with (OWNER/'.cache/resource-broker/execution.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        jobs=json.loads(subprocess.run([sys.executable,str(OWNER/'scripts/resource_broker.py'),'status'],
                                       check=True,capture_output=True,timeout=15).stdout)['jobs']
        selected=terminal_jobs(jobs,op)
        admin=Admin('dgx');root_policy=admin.root('/usr/bin/cat','/etc/omc/resource/policy.json')
        local_reg=OWNER/'.cache/resource-broker/kv-services'/(op+'.json')
        if prior and prior.get('status')=='RETIRED':
            verify_absent(admin,op,profiles,local_reg)
            result=prior|{'last_verified_absent_epoch':time.time()}
            if apply:atomic(receipt_path,json.dumps(result,indent=2).encode())
            return result
        files=admin.root('/usr/bin/find','/var/lib/omc-worker/state','-maxdepth','1','-type','f','-name','*.kv.json').decode().splitlines()
        contract.require(len(files)<=4096,'Native lease inventory bound')
        leases=[]
        for file in files:
            contract.require(str(Path(file).parent)=='/var/lib/omc-worker/state','Native lease path differs')
            leases.append(json.loads(admin.root('/usr/bin/jq','-c',
                '{schema,operation_id:.service.operation_id,run_id,status,termination_confirmed,container_id:.service.container_id}',file)))
        native_leases=terminal_native(leases,selected,op)
        contract.require(json.loads(root_policy).get('schema')=='omc-resource-owner-policy/3','Static registry policy required')
        shared={p:p.read_bytes() for p in (OWNER/'graph/resource-policy.json',native.registration_path(OWNER))}
        root_reg='/etc/omc/resource/kv-services/'+op+'.json'
        expected=native.encoded(registration)
        raw=admin.root('/usr/bin/cat',root_reg,allowed=(0,1))
        contract.require(raw==expected or prior and not raw,'Root operation registration differs')
        contract.require(native.secure_read(local_reg,16384)==expected if local_reg.exists() else bool(prior),'DW operation registration differs')
        observations={}
        for mode,p in profiles.items():
            raw=admin.root('/usr/bin/docker','inspect',p['container_id'],allowed=(0,1));rows=json.loads(raw) if raw else []
            if rows:
                contract.require(len(rows)==1,'Ambiguous retirement container')
                observations[mode]=stopped(p,rows[0],props(admin,p['unit']),props(admin,p['proxy_unit']),selected)
            else:contract.require(prior and mode in prior['observations'],'Missing container without retirement intent')
            for unit,key in ((p['unit'],'unit_sha256'),(p['proxy_unit'],'proxy_unit_sha256')):
                raw=admin.root('/usr/bin/sha256sum','--','/etc/systemd/system/'+unit,allowed=(0,1))
                contract.require(raw.decode().split()[0]==p[key] if raw else bool(prior),'Retirement unit changed')
        directory='/var/lib/omc-kv-tier/'+op
        identity=admin.root('/usr/bin/stat','-c','%u:%g:%a:%d:%i',directory,allowed=(0,1)).decode().strip()
        contract.require(identity.startswith('0:981:750:') or prior and not identity,'KV operation namespace identity differs')
        if prior:contract.require(not identity or identity==prior['directory_identity'],'KV operation namespace was replaced')
        result=prior or {'schema':'omc-kv-retirement/1','operation_id':op,'status':'PLANNED','observations':observations,
            'native_terminal_leases':native_leases,
            'registration_sha256':hashlib.sha256(expected).hexdigest(),'directory_identity':identity,
            'scope':'Only this operation containers, units, private scratch and active registration; source weights and result records retained'}
        contract.require(result['operation_id']==op and result['registration_sha256']==hashlib.sha256(expected).hexdigest(),'Retirement intent changed')
        if not apply:return result
        if not prior:
            for job in selected:
                if not job.get('run_id'):continue
                run_id=job['run_id'];contract.require(re.fullmatch('run-[a-f0-9]{32}',run_id),'Native run identity required')
                unit='resource-runner-'+hashlib.sha256(run_id.encode()).hexdigest()[:24]+'.service'
                contract.require(job['runner'].get('unit')==unit,'Worker journal identity differs')
                log=admin.root('/usr/bin/journalctl','_UID=994','_SYSTEMD_USER_UNIT='+unit,
                               '-n','64','--no-pager','--output=cat')
                atomic(out/(run_id+'-worker.log'),log)
            result['status']='RETIRE_INTENT';atomic(receipt_path,json.dumps(result,indent=2).encode())
        for p in profiles.values():
            # Without --force, Docker itself refuses a concurrently restarted
            # container. Resume accepts only absence covered by the intent.
            found=admin.root('/usr/bin/docker','inspect','--format','{{.Id}}',p['container_id'],allowed=(0,1)).strip()
            if found:admin.root('/usr/bin/docker','rm',p['container_id'])
            for unit in (p['unit'],p['proxy_unit']):
                contract.require(props(admin,unit).get('ActiveState') in {'inactive','failed'},'Retirement proxy became active')
                admin.root('/usr/bin/rm','-f','--','/etc/systemd/system/'+unit)
        admin.root('/usr/bin/rm','-f','--','/etc/sudoers.d/omc-worker-kv-'+op)
        admin.root('/usr/bin/systemctl','daemon-reload')
        if identity:admin.root('/usr/bin/rm','--recursive','--force','--one-file-system','--',directory)
        contract.require(not admin.root('/usr/bin/stat','-c','%i',directory,allowed=(0,1)),'KV private storage remains')
        admin.root('/usr/bin/rm','-f','--',root_reg)
        if local_reg.exists():
            contract.require(native.secure_read(local_reg,16384)==expected,'Concurrent DW operation change');local_reg.unlink()
        contract.require(admin.root('/usr/bin/cat','/etc/omc/resource/policy.json')==root_policy and
                         all(p.read_bytes()==raw for p,raw in shared.items()),'Shared policy changed during retirement')
        verify_absent(admin,op,profiles,local_reg)
        result.update(status='RETIRED',private_storage_released=True,models_started=False,
                      last_verified_absent_epoch=time.time(),
                      shared_policy_sha256=hashlib.sha256(root_policy).hexdigest())
        atomic(receipt_path,json.dumps(result,indent=2).encode());return result


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--operation-id',required=True);p.add_argument('--apply',action='store_true')
    a=p.parse_args();print(json.dumps(retire(a.operation_id,apply=a.apply)))
