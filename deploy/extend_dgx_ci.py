"""Extend the scoped DGX CI owner to the repositories of a recorded user decision.

DGX is METAHUMO equipment. This installer only runs on the exact DGX CI owner, from
its recorded policy and runner, while it is idle. It installs the repository runner
and the CHU worker as immutable releases and changes exactly runner, source_scope,
tasks (adds chu-check), task_workers and tmp_root=/tmp (the DGX unit has PrivateTmp, so each
job gets its own short TMPDIR; long workspace paths overflowed AF_UNIX socket names). The new runner must accept the new policy
(`status`), or the previous policy is restored. Inference services, limits, reserve,
resolver and other tasks are untouched.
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
from scripts import cluster_job,cluster_owner,program_launch as launch

DECISION=ROOT/'.local/launch/dgx-ci-scope-decision-20261122.json'

INSTALL='''
import base64,fcntl,hashlib,json,os,pathlib,subprocess,sys
r=json.load(sys.stdin);path=pathlib.Path(r['config']);before=path.read_bytes();p=json.loads(before);root=pathlib.Path(p['root'])
assert p['authority']=='METAHUMO' and p['host_uid']=='host:dgx' and str(root)=='/var/lib/omc-hoh-ci' and p['user']=='omc-hoh-ci','Exact DGX CI owner required'
assert hashlib.sha256(before).hexdigest()==r['expected_policy'],'Policy changed'
assert hashlib.sha256(pathlib.Path(p['runner']).read_bytes()).hexdigest()==r['expected_runner'],'Runner changed'
def release(kind,name,data,digest):
 assert hashlib.sha256(data).hexdigest()==digest
 folder=root/'runtime'/(kind+'-'+digest);folder.mkdir(exist_ok=True);target=folder/name
 if target.exists():assert target.read_bytes()==data,'Immutable release changed'
 else:target.write_bytes(data);target.chmod(0o644)
 return target
with (root/'owner.lock').open('a') as lock,(root/'stage.lock').open('a') as stage:
 fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB);fcntl.flock(stage,fcntl.LOCK_EX|fcntl.LOCK_NB)
 assert path.read_bytes()==before,'Policy changed under lock'
 assert all(json.loads(f.read_text())['status'] in ('SUCCEEDED','FAILED','CANCELLED') for f in (root/'runs').glob('*/run.json')),'Owner has unsettled runs'
 runner=release('scope','cluster_job.py',base64.b64decode(r['runner']),r['runner_sha256'])
 worker=release('chu','chu_ci_worker.py',base64.b64decode(r['worker']),r['worker_sha256'])
 backup=root/('owner.before-scope-'+r['expected_policy']+'.json')
 if not backup.exists():backup.write_bytes(before);backup.chmod(0o600)
 old=json.loads(before)
 p['runner']=str(runner)
 p['source_scope']={'projects':r['projects'],'purpose':'FIXED_COMMIT_CI_ONLY','decision_ref':r['decision_ref']}
 p['tasks']={**p['tasks'],'chu-check':'chu-check'}
 p['task_workers']={'chu-check':{'path':str(worker),'sha256':r['worker_sha256']}}
 p['tmp_root']='/tmp'
 assert all(p[k]==v for k,v in old.items() if k not in ('runner','source_scope','tasks','task_workers','tmp_root')),'Only the scope fields may change'
 assert all(p['tasks'][k]==v for k,v in old['tasks'].items()),'Existing tasks changed'
 temporary=path.with_suffix('.scope-writing');temporary.write_text(json.dumps(p,sort_keys=True));temporary.chmod(0o644);temporary.replace(path)
 check=subprocess.run([p['python'],str(runner),'--config',str(path),'status'],capture_output=True,text=True,timeout=60)
 if check.returncode!=0:
  restore=path.with_suffix('.scope-restore');restore.write_bytes(before);restore.chmod(0o644);restore.replace(path)
  raise SystemExit('New runner refused the policy; restored: '+(check.stdout+check.stderr)[-600:])
 print(json.dumps({'runner':str(runner),'runner_sha256':r['runner_sha256'],'worker':str(worker),'worker_sha256':r['worker_sha256'],
  'backup':str(backup),'policy_sha256':hashlib.sha256(path.read_bytes()).hexdigest(),
  'changed_fields':sorted(k for k in set(old)|set(p) if old.get(k)!=p.get(k))}))
'''


def main():
    ap=argparse.ArgumentParser(description=__doc__);ap.add_argument('--apply',action='store_true');a=ap.parse_args()
    catalog=launch.validate(launch.load(launch.DEFAULT));node=catalog['nodes']['dgx']
    launch.require(node['adapter']=='cluster-job' and node['authority']=='METAHUMO' and node['uid']=='host:dgx','Exact DGX CI owner')
    decision=DECISION.read_bytes();record=json.loads(decision)
    launch.require(record['projects']==list(cluster_job.DGX_CI_PROJECTS) and record['user_verbatim'],'Decision must name exactly the runner scope')
    decision_ref='urn:omc:source-decision:sha256:'+hashlib.sha256(decision).hexdigest()
    runner=(ROOT/'scripts/cluster_job.py').read_bytes();worker=(ROOT/'scripts/chu_ci_worker.py').read_bytes()
    before=cluster_owner.query(node);launch.require(before['active']==0,'Owner busy')
    request={'config':node['config'],'expected_policy':node['policy_sha256'],'expected_runner':node['runner_sha256'],
             'runner':base64.b64encode(runner).decode(),'runner_sha256':hashlib.sha256(runner).hexdigest(),
             'worker':base64.b64encode(worker).decode(),'worker_sha256':hashlib.sha256(worker).hexdigest(),
             'projects':list(cluster_job.DGX_CI_PROJECTS),'decision_ref':decision_ref,'installer':INSTALL}
    if not a.apply:
        print(json.dumps({'status':'PLAN','decision_ref':decision_ref,'runner_sha256':request['runner_sha256'],
                          'worker_sha256':request['worker_sha256'],'projects':request['projects']}));return
    loader='import io,json,sys;r=json.load(sys.stdin);sys.stdin=io.StringIO(json.dumps(r));exec(r["installer"])'
    with launch.DEFAULT.with_suffix('.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX);launch.require(launch.load(launch.DEFAULT)==catalog,'Catalog changed before install')
        result=subprocess.run(owner_command(node,loader),input=json.dumps(request).encode(),capture_output=True,timeout=120)
        launch.require(result.returncode==0,'DGX extension failed: '+(result.stdout+result.stderr).decode(errors='replace')[-800:])
        outcome=json.loads(result.stdout)
        launch.require(launch.load(launch.DEFAULT)==catalog,'Catalog changed; reconcile the recorded DGX policy')
        backup=launch.DEFAULT.with_name('catalog.before-dgx-scope-'+launch.digest(catalog)[:12]+'.json')
        if not backup.exists():launch.atomic(backup,catalog)
        old_runner=node['runner'];node.update(runner=outcome['runner'],runner_sha256=outcome['runner_sha256'],policy_sha256=outcome['policy_sha256'])
        node['source_scope']={'projects':request['projects'],'purpose':'FIXED_COMMIT_CI_ONLY','decision_ref':decision_ref}
        for program in catalog['programs'].values():
            profile=program.get('profiles',{}).get('dgx')
            if profile and profile['argv'][1]==old_runner:profile['argv'][1]=node['runner']
        catalog['programs']['chu-ci-check']={'kind':'batch','memory_bytes':4*1024**3,'timeout_seconds':3600,'max_disk_bytes':4*1024**3,
            'max_output_bytes':8*1024**2,'stdin':'workload-data','source_ref':'CHU:docs/DEVELOPMENT.md',
            'profiles':{'dgx':{'argv':[node['python'],node['runner'],'--task','chu-check'],'cwd':node['state_root'],'executable_sha256':node['python_sha256']}}}
        launch.validate(catalog);launch.atomic(launch.DEFAULT,catalog)
    after=cluster_owner.query(node)
    launch.require(after['limits']==before['limits'] and after['active']==0,'DGX limits changed')
    print(json.dumps({'status':'EXTENDED','decision_ref':decision_ref,**outcome}))


if __name__=='__main__':main()
