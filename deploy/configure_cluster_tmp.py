"""Give one idle personal cluster-job owner a job TMPDIR on a separately mounted fast disk.

Installs the repository's cluster_job.py as a new immutable runner release and sets
tmp_root; no other policy field changes. The disk must already be mounted, owned by
the owner's job account and private to it.
"""
import argparse
import base64
import fcntl
import hashlib
import json
from pathlib import Path
import subprocess
import sys

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from deploy.upgrade_cluster_archive import owner_command
from scripts import cluster_owner,program_launch as launch

INSTALL='''
import base64,fcntl,hashlib,json,os,pathlib,pwd,stat,sys
r=json.load(sys.stdin);path=pathlib.Path(r['config']);before=path.read_bytes();p=json.loads(before);root=pathlib.Path(p['root'])
assert p['authority']=='Dimension Walker' and p['host_uid']==r['host_uid'],'Exact personal owner required'
assert hashlib.sha256(before).hexdigest()==r['expected_policy'],'Policy changed'
tmp=pathlib.Path(r['tmp_root']);info=os.stat(tmp)
assert tmp.is_absolute() and tmp.resolve()==tmp and os.path.ismount(tmp),'Temporary root must be its own mount'
assert info.st_dev!=os.stat(root).st_dev,'Temporary root must not share the workspace disk'
assert info.st_uid==pwd.getpwnam(p['user']).pw_uid and stat.S_IMODE(info.st_mode)==0o700,'Temporary root must be private to the job account'
with (root/'owner.lock').open('a') as lock,(root/'stage.lock').open('a') as stage:
 fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB);fcntl.flock(stage,fcntl.LOCK_EX|fcntl.LOCK_NB)
 assert path.read_bytes()==before,'Policy changed under lock'
 assert all(json.loads(f.read_text())['status'] in ('SUCCEEDED','FAILED','CANCELLED') for f in (root/'runs').glob('*/run.json')),'Owner has unsettled runs'
 assert hashlib.sha256(pathlib.Path(p['runner']).read_bytes()).hexdigest()==r['expected_runner'],'Runner changed'
 data=base64.b64decode(r['runner']);assert hashlib.sha256(data).hexdigest()==r['runner_sha256'];compile(data,'cluster_job.py','exec')
 release=root/'runtime'/('tmp-'+r['runner_sha256']);release.mkdir(exist_ok=True);target=release/'cluster_job.py'
 if target.exists():assert target.read_bytes()==data,'Immutable runner changed'
 else:target.write_bytes(data);target.chmod(0o644)
 backup=root/('owner.before-tmp-'+r['expected_policy']+'.json')
 if not backup.exists():backup.write_bytes(before);backup.chmod(0o600)
 old=dict(p);p['runner']=str(target);p['tmp_root']=str(tmp)
 assert all(p[k]==v for k,v in old.items() if k not in ('runner','tmp_root')),'Only runner and tmp_root may change'
 temporary=path.with_suffix('.tmp-writing');temporary.write_text(json.dumps(p,sort_keys=True));temporary.chmod(0o644);temporary.replace(path)
 print(json.dumps({'runner':str(target),'runner_sha256':r['runner_sha256'],'tmp_root':str(tmp),'backup':str(backup),
  'policy_sha256':hashlib.sha256(path.read_bytes()).hexdigest(),'changed_fields':sorted(k for k in set(old)|set(p) if old.get(k)!=p.get(k))}))
'''


def main():
    ap=argparse.ArgumentParser(description=__doc__);ap.add_argument('--node',required=True);ap.add_argument('--tmp-root',required=True)
    ap.add_argument('--apply',action='store_true');a=ap.parse_args()
    catalog=launch.validate(launch.load(launch.DEFAULT));node=catalog['nodes'][a.node]
    launch.require(node['adapter']=='cluster-job' and node['authority']=='Dimension Walker','Registered personal owner required')
    before=cluster_owner.query(node);launch.require(before['active']==0,'Owner busy')
    raw=(ROOT/'scripts/cluster_job.py').read_bytes();new_sha=hashlib.sha256(raw).hexdigest()
    if not a.apply:print(json.dumps({'status':'PLAN','node':a.node,'tmp_root':a.tmp_root,'runner_sha256':new_sha,'previous_runner_sha256':node['runner_sha256']}));return
    request={'config':node['config'],'host_uid':node['uid'],'expected_policy':node['policy_sha256'],'expected_runner':node['runner_sha256'],
             'runner':base64.b64encode(raw).decode(),'runner_sha256':new_sha,'tmp_root':a.tmp_root,'installer':INSTALL}
    loader='import io,json,sys;r=json.load(sys.stdin);sys.stdin=io.StringIO(json.dumps(r));exec(r["installer"])'
    with launch.DEFAULT.with_suffix('.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX);launch.require(launch.load(launch.DEFAULT)==catalog,'Catalog changed before install')
        result=subprocess.run(owner_command(node,loader),input=json.dumps(request).encode(),capture_output=True,timeout=60)
        launch.require(result.returncode==0,'Install failed: '+result.stderr.decode(errors='replace')[-700:])
        outcome=json.loads(result.stdout)
        launch.require(launch.load(launch.DEFAULT)==catalog,'Catalog changed; reconcile the recorded owner policy')
        backup=launch.DEFAULT.with_name('catalog.before-tmp-'+launch.digest(catalog)[:12]+'.json')
        if not backup.exists():launch.atomic(backup,catalog)
        old_runner=node['runner'];node.update(runner=outcome['runner'],runner_sha256=outcome['runner_sha256'],policy_sha256=outcome['policy_sha256'])
        for program in catalog['programs'].values():
            profile=program.get('profiles',{}).get(a.node)
            if profile and profile['argv'][1]==old_runner:profile['argv'][1]=node['runner']
        launch.validate(catalog);launch.atomic(launch.DEFAULT,catalog)
    observed=cluster_owner.query(node)
    launch.require(observed['limits']==before['limits'] and observed['active']==0,'Owner limits changed')
    print(json.dumps({'status':'INSTALLED','node':a.node,**outcome}))


if __name__=='__main__':main()
