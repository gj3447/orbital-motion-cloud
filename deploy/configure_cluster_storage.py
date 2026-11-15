"""Set a bounded retained-storage budget on an existing personal CI owner."""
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

INSTALL='''
import fcntl,hashlib,json,pathlib,shutil,sys
r=json.load(sys.stdin);path=pathlib.Path(r['config']);before=path.read_bytes();p=json.loads(before);root=pathlib.Path(p['root'])
assert p['authority']=='Dimension Walker' and p['host_uid']==r['host_uid'],'Exact personal owner required'
assert p['enabled'] and hashlib.sha256(before).hexdigest()==r['expected_policy'],'Policy changed'
retained=p['max_retained_bytes'] if r.get('retained_bytes') is None else r['retained_bytes']
packages=p['max_package_bytes'] if r.get('package_bytes') is None else r['package_bytes']
assert type(retained) is int and 16*1024**3<=retained<=64*1024**3,'Bounded retention policy required'
assert type(packages) is int and 1024**3<=packages<=8*1024**3 and packages+p['max_run_bytes']<=retained,'Bounded package policy required'
with (root/'owner.lock').open('a') as lock,(root/'stage.lock').open('a') as stage:
 fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB);fcntl.flock(stage,fcntl.LOCK_EX|fcntl.LOCK_NB)
 assert path.read_bytes()==before,'Policy changed under lock'
 assert all(json.loads(f.read_text())['status'] in ('SUCCEEDED','FAILED','CANCELLED') for f in (root/'runs').glob('*/run.json')),'Active or uncertain work blocks policy change'
 growth=max(0,retained-p['max_retained_bytes'],packages-p['max_package_bytes']);required=p['disk_reserve_bytes']+p['max_run_bytes']+growth
 free={name:shutil.disk_usage(p[name]).free for name in ['root','work_root','backing_path'] if p.get(name)}
 assert free and min(free.values())>=required,'Insufficient physical/backing storage for the retained budget'
 backup=root/('owner.before-storage-'+r['expected_policy']+'.json')
 if not backup.exists():backup.write_bytes(before);backup.chmod(0o600)
 old=dict(p);p['max_retained_bytes']=retained;p['max_package_bytes']=packages
 assert all(p[k]==v for k,v in old.items() if k not in ('max_retained_bytes','max_package_bytes')),'Other owner limits or worker changed'
 temporary=path.with_suffix('.storage-writing');temporary.write_text(json.dumps(p,sort_keys=True));temporary.chmod(0o644);temporary.replace(path)
 print(json.dumps({'host_uid':p['host_uid'],'previous_retained_bytes':old['max_retained_bytes'],'retained_bytes':retained,'previous_package_bytes':old['max_package_bytes'],'package_bytes':packages,'free_bytes':free,'required_free_bytes':required,'policy_sha256':hashlib.sha256(path.read_bytes()).hexdigest(),'changed_fields':[k for k in old if old[k]!=p[k]]}))
'''


def main():
    ap=argparse.ArgumentParser(description=__doc__);ap.add_argument('--node',required=True)
    ap.add_argument('--retained-gib',type=int,choices=range(16,65));ap.add_argument('--package-gib',type=int,choices=range(1,9))
    ap.add_argument('--apply',action='store_true');a=ap.parse_args()
    launch.require(a.retained_gib is not None or a.package_gib is not None,'Select an explicit storage budget')
    catalog=launch.validate(launch.load(launch.DEFAULT));node=catalog['nodes'][a.node]
    launch.require(node['adapter']=='cluster-job' and node['authority']=='Dimension Walker','Registered personal owner required')
    before=cluster_owner.query(node);launch.require(before['active']==0,'Owner busy')
    request={'config':node['config'],'host_uid':node['uid'],'expected_policy':node['policy_sha256'],
             'retained_bytes':a.retained_gib*1024**3 if a.retained_gib else None,'package_bytes':a.package_gib*1024**3 if a.package_gib else None,'installer':INSTALL}
    if not a.apply:print(json.dumps({'status':'PLAN','node':a.node,**{k:request[k] for k in ['retained_bytes','package_bytes']}}));return
    loader='import io,json,sys;r=json.load(sys.stdin);sys.stdin=io.StringIO(json.dumps(r));exec(r["installer"])'
    with launch.DEFAULT.with_suffix('.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX);launch.require(launch.load(launch.DEFAULT)==catalog,'Catalog changed')
        result=subprocess.run(owner_command(node,loader),input=json.dumps(request).encode(),capture_output=True,timeout=45)
        launch.require(result.returncode==0,'Storage policy update failed: '+result.stderr.decode(errors='replace')[-700:])
        value=json.loads(result.stdout)
        evidence=ROOT/'.local/ops/ci-storage-20261111'/(a.node+'-storage-policy-'+value['policy_sha256'][:12]+'.json');launch.atomic(evidence,value)
        launch.require(launch.load(launch.DEFAULT)==catalog,'Catalog changed; reconcile recorded owner policy')
        backup=launch.DEFAULT.with_name('catalog.before-storage-'+launch.digest(catalog)[:12]+'.json')
        if not backup.exists():launch.atomic(backup,catalog)
        node['policy_sha256']=value['policy_sha256'];launch.validate(catalog);launch.atomic(launch.DEFAULT,catalog)
    after=cluster_owner.query(node);launch.require(before['limits']==after['limits'],'Runtime limits changed')
    print(json.dumps({'status':'UPDATED','node':a.node,**value}))


if __name__=='__main__':main()
