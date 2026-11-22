"""Set the memory reserve an existing personal cluster-job owner keeps free at admission.

Only reserve_bytes changes. The owner must be idle, its policy must be the one the
catalog recorded, and the previous policy is kept beside it for restoration.
"""
import argparse
import fcntl
import json
from pathlib import Path
import subprocess
import sys

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from deploy.upgrade_cluster_archive import owner_command
from scripts import cluster_owner,program_launch as launch

MIB=1024**2
# cluster_job's host protection rejects an owner with less than 2 GiB of reserve.
LOW,HIGH=2048,16384

INSTALL='''
import fcntl,hashlib,json,pathlib,sys
r=json.load(sys.stdin);path=pathlib.Path(r['config']);before=path.read_bytes();p=json.loads(before);root=pathlib.Path(p['root'])
assert p['authority']=='Dimension Walker' and p['host_uid']==r['host_uid'],'Exact personal owner required'
assert p['enabled'] and hashlib.sha256(before).hexdigest()==r['expected_policy'],'Policy changed'
reserve=r['reserve_bytes'];assert type(reserve) is int and 2048*1024**2<=reserve<=16384*1024**2,'Bounded reserve required'
with (root/'owner.lock').open('a') as lock:
 fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
 assert path.read_bytes()==before,'Policy changed under lock'
 assert all(json.loads(f.read_text())['status'] in ('SUCCEEDED','FAILED','CANCELLED') for f in (root/'runs').glob('*/run.json')),'Active or uncertain work blocks policy change'
 backup=root/('owner.before-reserve-'+r['expected_policy']+'.json')
 if not backup.exists():backup.write_bytes(before);backup.chmod(0o600)
 old=dict(p);p['reserve_bytes']=reserve
 assert all(p[k]==v for k,v in old.items() if k!='reserve_bytes'),'Other owner limits or worker changed'
 temporary=path.with_suffix('.reserve-writing');temporary.write_text(json.dumps(p,sort_keys=True));temporary.chmod(0o644);temporary.replace(path)
 print(json.dumps({'host_uid':p['host_uid'],'previous_reserve_bytes':old['reserve_bytes'],'reserve_bytes':reserve,'backup':str(backup),
  'policy_sha256':hashlib.sha256(path.read_bytes()).hexdigest(),'changed_fields':[k for k in old if old[k]!=p[k]]}))
'''


def main():
    ap=argparse.ArgumentParser(description=__doc__);ap.add_argument('--node',required=True)
    ap.add_argument('--reserve-mib',type=int,required=True,help='%d..%d'%(LOW,HIGH));ap.add_argument('--apply',action='store_true')
    a=ap.parse_args();launch.require(LOW<=a.reserve_mib<=HIGH,'Reserve outside %d..%d MiB'%(LOW,HIGH))
    catalog=launch.validate(launch.load(launch.DEFAULT));node=catalog['nodes'][a.node]
    launch.require(node['adapter']=='cluster-job' and node['authority']=='Dimension Walker','Registered personal owner required')
    before=cluster_owner.query(node);launch.require(before['active']==0,'Owner busy')
    request={'config':node['config'],'host_uid':node['uid'],'expected_policy':node['policy_sha256'],'reserve_bytes':a.reserve_mib*MIB,'installer':INSTALL}
    if not a.apply:
        print(json.dumps({'status':'PLAN','node':a.node,'previous_reserve_bytes':node['reserve_bytes'],'reserve_bytes':request['reserve_bytes']}));return
    loader='import io,json,sys;r=json.load(sys.stdin);sys.stdin=io.StringIO(json.dumps(r));exec(r["installer"])'
    with launch.DEFAULT.with_suffix('.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX);launch.require(launch.load(launch.DEFAULT)==catalog,'Catalog changed')
        result=subprocess.run(owner_command(node,loader),input=json.dumps(request).encode(),capture_output=True,timeout=45)
        launch.require(result.returncode==0,'Reserve update failed: '+result.stderr.decode(errors='replace')[-700:])
        value=json.loads(result.stdout)
        launch.require(launch.load(launch.DEFAULT)==catalog,'Catalog changed; reconcile the recorded owner policy')
        backup=launch.DEFAULT.with_name('catalog.before-reserve-'+launch.digest(catalog)[:12]+'.json')
        if not backup.exists():launch.atomic(backup,catalog)
        # The planner admits with the catalog's reserve; it must equal the owner's.
        node.update(policy_sha256=value['policy_sha256'],reserve_bytes=request['reserve_bytes'])
        launch.validate(catalog);launch.atomic(launch.DEFAULT,catalog)
    after=cluster_owner.query(node)
    changed={k for k in set(before['limits'])|set(after['limits']) if before['limits'].get(k)!=after['limits'].get(k)}
    launch.require(changed<={'reserve_bytes'} and after['limits'].get('reserve_bytes',request['reserve_bytes'])==request['reserve_bytes'],'Owner readback differs: '+','.join(sorted(changed)))
    print(json.dumps({'status':'UPDATED','node':a.node,**value}))


if __name__=='__main__':main()
