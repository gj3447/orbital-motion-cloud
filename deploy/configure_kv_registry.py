#!/usr/bin/env python3
"""One-time owner upgrade to immutable per-operation KV registrations.

Preparing subsequent operations never changes shared resource-policy.json or
native-endpoints.json. This maintenance step refuses live or queued owner work.
"""
import argparse
import fcntl
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
from scripts.resource_state import location as resource_state
from deploy.install_resource_native import OWNER,install
from deploy.install_kv_tier import atomic,contract,native,resource_kv

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--apply',action='store_true');args=p.parse_args()
    code=hashlib.sha256((resource_state(ROOT)/'bin/aarch64/omc-resource-endpoint').read_bytes()).hexdigest()
    recipe={'host_uid':'host:dgx','profile_uid':'resource:profile:dgx-isolated-kv-v1',
            'uuid':'GPU-ffed5bca-3452-8e9e-03fb-b2a4d8f40bc5','physical_margin_bytes':resource_kv.MARGIN,
            'owner_memory_bytes':resource_kv.OWNER_MEMORY,'limits':resource_kv.LIMITS,
            'registry_directory':'.cache/resource-broker/kv-services'}
    resource_kv.policy(recipe)
    if not args.apply:print(json.dumps({'controller_sha256':code,'static_recipe':recipe,'models_started':False},indent=2));return
    local=ROOT/'.cache/native-resource/kv-registry-upgrade';local.mkdir(parents=True,exist_ok=True,mode=0o700)
    with (OWNER/'.cache/resource-broker/execution.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        jobs=json.loads(subprocess.run([sys.executable,str(OWNER/'scripts/resource_broker.py'),'status'],check=True,capture_output=True,timeout=15).stdout)['jobs']
        contract.require(not any(j.get('reservation_active') or j.get('state')=='QUEUED' for j in jobs),
                         'Queued or active owner work defers shared policy upgrade')
        policy_path=OWNER/'graph/resource-policy.json';before=policy_path.read_bytes();policy=json.loads(before)
        reg_path=native.registration_path(OWNER);reg_before=native.secure_read(reg_path,16384)
        if not (local/'resource-policy.before.json').exists():atomic(local/'resource-policy.before.json',before)
        if not (local/'native-endpoints.before.json').exists():atomic(local/'native-endpoints.before.json',reg_before)
        result=install('dgx',upgrade=True,kv_registry=True)
        with tempfile.TemporaryDirectory(prefix='verify-',dir=local) as path:
            tmp=Path(path);target=native.registration_path(tmp);target.parent.mkdir(parents=True)
            atomic(target,native.secure_read(Path(result['candidate_registration']),16384))
            caps=native.call(tmp,'host:dgx','dgx','capabilities',{})
            contract.require(caps['code_sha256']==code and caps['enforcement_available'] is True and
                             resource_kv.TEMPLATES.issubset(caps['templates']),'Native registry controller unavailable')
            updated=json.loads(reg_before);updated['endpoints']['host:dgx']=native.registration(tmp,'host:dgx','dgx')[0]
        directory=OWNER/recipe['registry_directory'];directory.mkdir(parents=True,exist_ok=True,mode=0o700)
        policy['remote_kv_audit']=recipe
        for template in sorted(resource_kv.TEMPLATES):
            if template not in policy['templates']:policy['templates'].append(template)
        automation=policy.get('automatic_dispatch',{})
        contract.require(automation.get('enabled') is True and automation.get('opt_in_required') is True,
                         'Existing owner opt-in dispatcher required')
        if resource_kv.DOCUMENT_TEMPLATE not in automation['templates']:
            automation['templates'].append(resource_kv.DOCUMENT_TEMPLATE)
        atomic(reg_path,native.encoded(updated),expected=reg_before)
        atomic(policy_path,(json.dumps(policy,ensure_ascii=False,indent=2)+'\n').encode(),expected=before)
        result.update(status='STATIC_REGISTRY_READY',models_started=False,policy_sha256=hashlib.sha256(policy_path.read_bytes()).hexdigest())
        atomic(local/'result.json',json.dumps(result,indent=2).encode())
        print(json.dumps(result))

if __name__=='__main__':main()
