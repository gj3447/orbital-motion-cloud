"""Install the repository's cluster_job.py on one idle personal owner, optionally with a fast TMPDIR.

The new runner is an immutable release. The owner's current runner must be an earlier
committed revision of the same file, so no owner-specific patch is lost. With --tmp-root
the job TMPDIR moves to a separately mounted disk that is owned by the job account and
private to it. The policy pins the runner's workspace helper and preserves other owner settings.
"""
import argparse
import base64
import copy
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
tmp=pathlib.Path(r['tmp_root']) if r.get('tmp_root') else None
if tmp is not None:
 info=os.stat(tmp)
 assert tmp.is_absolute() and tmp.resolve()==tmp and os.path.ismount(tmp),'Temporary root must be its own mount'
 assert info.st_dev!=os.stat(root).st_dev,'Temporary root must not share the workspace disk'
 assert info.st_uid==pwd.getpwnam(p['user']).pw_uid and stat.S_IMODE(info.st_mode)==0o700,'Temporary root must be private to the job account'
with (root/'owner.lock').open('a') as lock,(root/'stage.lock').open('a') as stage:
 fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB);fcntl.flock(stage,fcntl.LOCK_EX|fcntl.LOCK_NB)
 assert path.read_bytes()==before,'Policy changed under lock'
 assert all(json.loads(f.read_text())['status'] in ('SUCCEEDED','FAILED','CANCELLED') for f in (root/'runs').glob('*/run.json')),'Owner has unsettled runs'
 assert hashlib.sha256(pathlib.Path(p['runner']).read_bytes()).hexdigest()==r['expected_runner'],'Runner changed'
 data=base64.b64decode(r['runner']);assert hashlib.sha256(data).hexdigest()==r['runner_sha256'];compile(data,'cluster_job.py','exec')
 helper=base64.b64decode(r['bounded_tmp']);assert hashlib.sha256(helper).hexdigest()==r['bounded_tmp_sha256'];compile(helper,'bounded_tmp.py','exec')
 release=root/'runtime'/('tmp-'+r['runner_sha256']+'-'+r['bounded_tmp_sha256'][:16]);release.mkdir(exist_ok=True);target=release/'cluster_job.py'
 helper_path=release/'bounded_tmp.py'
 if helper_path.exists():assert helper_path.read_bytes()==helper,'Immutable workspace helper changed'
 else:helper_path.write_bytes(helper);helper_path.chmod(0o644)
 if target.exists():assert target.read_bytes()==data,'Immutable runner changed'
 else:target.write_bytes(data);target.chmod(0o644)
 backup=root/('owner.before-tmp-'+r['expected_policy']+'.json')
 if not backup.exists():backup.write_bytes(before);backup.chmod(0o600)
 old=dict(p);p['runner']=str(target);p['bounded_tmp_sha256']=r['bounded_tmp_sha256']
 if tmp is not None:p['tmp_root']=str(tmp)
 assert all(p[k]==v for k,v in old.items() if k not in ('runner','tmp_root','bounded_tmp_sha256')),'Unrelated owner setting changed'
 temporary=path.with_suffix('.tmp-writing');temporary.write_text(json.dumps(p,sort_keys=True));temporary.chmod(0o644);temporary.replace(path)
 print(json.dumps({'runner':str(target),'runner_sha256':r['runner_sha256'],'tmp_root':p.get('tmp_root'),'backup':str(backup),
  'policy_sha256':hashlib.sha256(path.read_bytes()).hexdigest(),'changed_fields':sorted(k for k in set(old)|set(p) if old.get(k)!=p.get(k))}))
'''


def committed_revisions():
    """SHA-256 of every committed version of scripts/cluster_job.py."""
    commits=subprocess.run(['git','log','--format=%H','--','scripts/cluster_job.py'],cwd=ROOT,capture_output=True,text=True,check=True).stdout.split()
    return {hashlib.sha256(subprocess.run(['git','show',c+':scripts/cluster_job.py'],cwd=ROOT,capture_output=True,check=True).stdout).hexdigest() for c in commits}


def rollout_impact(catalog, node_name, runs):
    """Compare stored requests against a prospective runner and policy rotation."""
    current = catalog['nodes'][node_name]
    future = copy.deepcopy(catalog)
    node = future['nodes'][node_name]
    node.update(runner=current['runner'] + '.next',
                runner_sha256=launch.digest({'replaces': current['runner_sha256']}),
                policy_sha256=launch.digest({'replaces': current['policy_sha256']}))
    for program in future['programs'].values():
        profile = program.get('profiles', {}).get(node_name)
        if profile and profile['argv'][1] == current['runner']:
            profile['argv'][1] = node['runner']

    affected, uncertain, previously_mismatched = [], [], []
    require = launch.require
    require(runs.absolute().resolve() == runs.absolute(), 'Launch state must be a direct path')
    require(not runs.exists() or runs.is_dir(), 'Launch state must be a directory')
    catalog_sha256 = launch.digest(catalog)
    directories = sorted(runs.iterdir()) if runs.exists() else []
    for directory in directories:
        require(not directory.is_symlink(), 'Indirect launch directory')
        if not directory.is_dir():
            continue
        path = directory / 'run.json'
        require(not path.is_symlink(), 'Indirect launch record')
        if not path.exists():
            continue
        require(path.is_file(), 'Launch record must be a regular file')
        require(path.stat().st_size <= 4 * 1024**2, 'Oversized launch record')
        record = launch.load(path)
        run_id, status = record['run_id'], record['status']
        require(record['schema'] == 'omc-program-run/1' and
                launch.NAME.fullmatch(run_id) and path.parent.name == run_id, 'Unexpected launch record')
        if status in {'SUCCEEDED', 'FAILED', 'CANCELLED'}:
            continue
        if status != 'WAITING' and (record.get('node') == node_name or
                                    record.get('execution_host_uid') == current['uid']):
            uncertain.append(run_id)
            continue
        request = record['request']
        program, on = request['program'], request.get('on')
        p = catalog['programs'].get(program)
        if not p or p['kind'] != 'batch' or (on and on not in p['profiles']):
            continue

        previous_binding = launch.execution_binding(catalog, program, on)
        future_binding = launch.execution_binding(future, program, on)
        if previous_binding == future_binding and 'binding_schema' in request:
            continue
        latest = {**request, 'program_sha256': launch.digest(p), 'catalog_sha256': catalog_sha256,
                  'binding_schema': 'omc-launch-intent/2', 'execution_binding_sha256': previous_binding}
        if not launch.same_intent(request, latest):
            previously_mismatched.append(run_id)
            continue
        if status == 'WAITING':
            affected.append(run_id)
        else:
            uncertain.append(run_id)
    return {'node': node_name, 'status': 'PENDING_REQUESTS' if affected or uncertain else 'CLEAR_AT_OBSERVATION',
            'affected_waiting': affected, 'unsettled': uncertain,
            'already_mismatched': previously_mismatched,
            'scope': 'PROSPECTIVE_LOCAL_REQUEST_IMPACT; OWNER_STATE_NOT_CHECKED'}


def main():
    ap=argparse.ArgumentParser(description=__doc__);ap.add_argument('--node',required=True);ap.add_argument('--tmp-root',help='Mounted fast disk for job TMPDIR; omit to keep the current setting')
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument('--apply', action='store_true')
    mode.add_argument('--impact-only', action='store_true',
                      help='Read local launch intents for a runner rotation, with no owner call')
    a=ap.parse_args()
    catalog=launch.validate(launch.load(launch.DEFAULT));node=catalog['nodes'][a.node]
    launch.require(node['adapter']=='cluster-job' and node['authority']=='Dimension Walker','Registered personal owner required')
    runs = launch.DEFAULT.parent / 'runs'
    impact = rollout_impact(catalog, a.node, runs)
    if a.impact_only:
        print(json.dumps(impact))
        return
    launch.require(impact['status'] == 'CLEAR_AT_OBSERVATION',
                   'Local requests would be stranded or need reconciliation; inspect --impact-only')
    before=cluster_owner.query(node);launch.require(before['active']==0,'Owner busy')
    raw=(ROOT/'scripts/cluster_job.py').read_bytes();new_sha=hashlib.sha256(raw).hexdigest()
    launch.require(node['runner_sha256'] in committed_revisions(),'Current runner is not a committed revision of cluster_job.py; refusing to drop its patches')
    if not a.apply:print(json.dumps({'status':'PLAN','node':a.node,'tmp_root':a.tmp_root,'runner_sha256':new_sha,'previous_runner_sha256':node['runner_sha256']}));return
    request={'config':node['config'],'host_uid':node['uid'],'expected_policy':node['policy_sha256'],'expected_runner':node['runner_sha256'],
             'runner':base64.b64encode(raw).decode(),'runner_sha256':new_sha,'tmp_root':a.tmp_root,'installer':INSTALL}
    helper=(ROOT/'scripts/bounded_tmp.py').read_bytes()
    request.update(bounded_tmp=base64.b64encode(helper).decode(),bounded_tmp_sha256=hashlib.sha256(helper).hexdigest())
    loader='import io,json,sys;r=json.load(sys.stdin);sys.stdin=io.StringIO(json.dumps(r));exec(r["installer"])'
    with launch.DEFAULT.with_suffix('.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX);launch.require(launch.load(launch.DEFAULT)==catalog,'Catalog changed before install')
        launch.require(rollout_impact(catalog,a.node,runs)['status'] == 'CLEAR_AT_OBSERVATION',
                       'Pending local requests appeared before install; inspect --impact-only')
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
