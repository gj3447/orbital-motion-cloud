"""Bind an idle personal Linux owner's volumes and verified native lifecycle.

An immutable operation resumes a remote-policy/local-catalog publication split.
Existing tasks, accounts, workers and resource limits are preserved.
"""
import argparse
import base64
import copy
import fcntl
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from scripts import program_launch as launch,cluster_owner
from deploy.upgrade_cluster_archive import owner_command

INSTALL='''
import base64,fcntl,hashlib,json,os,pathlib,sys
r=json.load(sys.stdin)
assert not sys.flags.optimize,'Assertions must be enabled'
assert __import__('re').fullmatch('[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}',r['operation_id']),'Operation identity'
data=base64.b64decode(r['runner']);assert hashlib.sha256(data).hexdigest()==r['runner_sha256'],'Runner digest'
ns={'__name__':'candidate','__file__':r['config']};exec(compile(data,'cluster_job.py','exec'),ns)
path=pathlib.Path(r['config']);root=path.parent
assert path.resolve()==path and root.resolve()==root and not path.is_symlink(),'Direct owner path required'
record=root/('owner-transition.'+r['operation_id']+'.json')
intent=ns['digest']({k:v for k,v in r.items() if k not in ('runner','installer')})
def durable(p,v,mode=0o600):
 temporary=p.with_name(p.name+'.transition-writing')
 fd=os.open(temporary,os.O_WRONLY|os.O_CREAT|os.O_TRUNC|os.O_NOFOLLOW,mode)
 with os.fdopen(fd,'w') as out:
  json.dump(v,out,sort_keys=True);out.flush();os.fsync(out.fileno())
 os.chmod(temporary,mode);os.replace(temporary,p)
 fd=os.open(p.parent,os.O_RDONLY)
 try:os.fsync(fd)
 finally:os.close(fd)
with (root/'owner.lock').open('a') as lock,(root/'stage.lock').open('a') as stage:
 fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB);fcntl.flock(stage,fcntl.LOCK_EX|fcntl.LOCK_NB)
 before=path.read_bytes();p=json.loads(before);current=hashlib.sha256(before).hexdigest()
 assert p['enabled'] and p['authority']=='Dimension Walker' and p['host_uid']==r['host_uid'],'Exact personal owner required'
 assert p['root']==str(root),'Owner root changed'
 previous=None
 if record.exists():
  assert not record.is_symlink(),'Transition path changed'
  previous=json.loads(record.read_text());assert previous['intent_sha256']==intent,'Operation intent changed'
  if current==previous['result']['policy_sha256']:
   assert ns['sha'](p['runner'])==r['runner_sha256'] and ns['sha'](p['worker'])==p['worker_sha256'],'Installed code changed'
   assert ns['storage_status'](p)['state']=='VERIFIED','Installed volume binding changed'
   previous['phase']='COMMITTED';durable(record,previous)
   print(json.dumps(previous['result']));sys.exit(0)
 assert current==r['expected_policy'],'Policy changed outside this operation'
 assert ns['sha'](p['runner'])==r['expected_runner'],'Existing runner changed'
 assert ns['sha'](p['worker'])==p['worker_sha256'],'Existing worker changed'
 assert all(json.loads(f.read_text())['status'] in ns['TERMINAL'] for f in (root/'runs').glob('*/run.json')),'Owner has unsettled runs'
 candidate=dict(p);candidate['storage_binding']=r['storage_binding']
 assert ns['storage_status'](candidate)['state']=='VERIFIED','Proposed volume binding changed'
 release=root/'runtime'/('node-lifecycle-'+r['runner_sha256']);release.mkdir(exist_ok=True)
 target=release/'cluster_job.py'
 if target.exists():assert not target.is_symlink() and target.read_bytes()==data,'Immutable release changed'
 else:
  with target.open('xb') as out:out.write(data);out.flush();os.fsync(out.fileno())
  target.chmod(0o644)
 candidate['runner']=str(target)
 assert all(candidate[k]==v for k,v in p.items() if k not in ('runner','storage_binding')),'Existing owner contract changed'
 backup=root/('owner.before-node-lifecycle-'+r['expected_policy']+'.json')
 if not backup.exists():
  with backup.open('xb') as out:out.write(before);out.flush();os.fsync(out.fileno())
  backup.chmod(0o600)
 else:assert backup.read_bytes()==before,'Backup changed'
 final=json.dumps(candidate,sort_keys=True).encode()
 outcome={'host_uid':p['host_uid'],'runner':str(target),'runner_sha256':r['runner_sha256'],
          'policy_sha256':hashlib.sha256(final).hexdigest(),'previous_policy_sha256':r['expected_policy'],
          'resource_limits_changed':False,'worker_sha256':p['worker_sha256'],'storage_binding':r['storage_binding']}
 transition={'schema':'omc-owner-transition/1','intent_sha256':intent,'phase':'PREPARED','result':outcome}
 if previous:assert previous['result']==outcome,'Prepared result changed'
 durable(record,transition)
 assert path.read_bytes()==before,'Owner changed under lock'
 durable(path,candidate,0o644)
 transition['phase']='COMMITTED';durable(record,transition)
 print(json.dumps(outcome))
'''


def verify_regression(state):
    report=json.loads((state/'result.json').read_text())
    task=report.get('owner_receipt',{}).get('task_result',{})
    launch.require(report['status']=='SUCCEEDED' and task.get('schema')=='omc-core-regression/1'
        and task.get('status')=='PASS' and task.get('tests',0)>=70 and not any(task.get(k) for k in
        ('failures','errors','unexpectedSuccesses','expectedFindings')),'Native regression must pass without open findings')
    for name in ('scripts/cluster_job.py','scripts/cluster_owner.py','scripts/program_launch.py','scripts/owner_receipt.py',
                 'tests/test_cluster_node_lifecycle.py','tests/test_cluster_storage_transition.py',
                 'deploy/bind_cluster_storage.py','deploy/upgrade_cluster_archive.py','tests/cluster_core_regression.py'):
        tested=subprocess.check_output(['git','--git-dir='+str(state/'source.git'),'show',task['snapshotCommit']+':repo/'+name])
        launch.require(tested==(ROOT/name).read_bytes(),'Untested source change: '+name)


def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--node',required=True,choices=['inspect-eval-01','windows-metahumo-wsl'])
    ap.add_argument('--operation-id',required=True)
    ap.add_argument('--verification',type=Path)
    ap.add_argument('--apply',action='store_true');a=ap.parse_args()
    launch.require(re.fullmatch('[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}',a.operation_id),'Operation identity')
    folder=ROOT/'.local/ops/node-owner-integration-20261112'/a.operation_id
    stored=folder/'intent.json'
    if stored.exists():
        local=json.loads(stored.read_text());launch.require(local['node']==a.node,'Operation node changed')
        request=local['request'];node=local['original_node']
        launch.require(request['runner_sha256']==hashlib.sha256((ROOT/'scripts/cluster_job.py').read_bytes()).hexdigest(),
                       'Source changed since operation; inspect saved intent before resuming')
    else:
        catalog=launch.validate(launch.load(launch.DEFAULT));node=catalog['nodes'][a.node]
        launch.require(node['authority']=='Dimension Walker' and node['adapter']=='cluster-job','Personal existing owner required')
        before=cluster_owner.query(node);launch.require(before['active']==0,'Owner has unsettled work')
        data=(ROOT/'scripts/cluster_job.py').read_bytes();encoded=base64.b64encode(data).decode()
        probe="import base64,hashlib,json,pathlib,sys; r=json.load(sys.stdin); p=pathlib.Path(r['config']); raw=p.read_bytes(); assert hashlib.sha256(raw).hexdigest()==r['expected_policy']; ns={'__name__':'probe','__file__':str(p)}; exec(base64.b64decode(r['runner']),ns); policy=json.loads(raw); print(json.dumps(ns['storage_snapshot'](policy)))"
        response=subprocess.run(owner_command(node,probe),input=json.dumps({'config':node['config'],
            'expected_policy':node['policy_sha256'],'runner':encoded}),capture_output=True,text=True,timeout=40)
        launch.require(response.returncode==0,'Volume probe failed: '+response.stderr[-500:])
        snapshot=json.loads(response.stdout)
        binding={'schema':'omc-storage-binding/1','volumes':{role:{'path':v['path'],'identity':v['identity'],
            'min_free_inodes':32768 if v['free_inodes'] is not None else None} for role,v in snapshot.items()}}
        request={'operation_id':a.operation_id,'config':node['config'],'host_uid':node['uid'],
            'expected_policy':node['policy_sha256'],'expected_runner':node['runner_sha256'],
            'runner':encoded,'runner_sha256':hashlib.sha256(data).hexdigest(),'storage_binding':binding}
        local={'node':a.node,'original_node':copy.deepcopy(node),'before_limits':before['limits'],'request':request}
    if not a.apply:
        print(json.dumps({'status':'PLAN','node':a.node,'operation_id':a.operation_id,
                          'runner_sha256':request['runner_sha256'],'storage_binding':request['storage_binding']}));return
    launch.require(a.verification is not None,'Pinned native regression evidence required');verify_regression(a.verification.resolve())
    folder.mkdir(parents=True,exist_ok=True)
    # The local intent is durable before the first remote effect. A lost response
    # resumes the same remote transition instead of trusting a changed catalog.
    with (folder/'operation.lock').open('a') as operation:
        fcntl.flock(operation,fcntl.LOCK_EX|fcntl.LOCK_NB)
        if stored.exists():launch.require(json.loads(stored.read_text())==local,'Local operation changed')
        else:launch.atomic(stored,local)
        wire={**request,'installer':INSTALL}
        loader='import io,json,sys;r=json.load(sys.stdin);sys.stdin=io.StringIO(json.dumps(r));exec(r["installer"])'
        response=subprocess.run(owner_command(node,loader),input=json.dumps(wire).encode(),capture_output=True,timeout=60)
        launch.require(response.returncode==0,'Transition incomplete; resume same operation: '+response.stderr.decode(errors='replace')[-700:])
        outcome=json.loads(response.stdout);launch.atomic(folder/'remote.json',outcome)
        expected=copy.deepcopy(node);expected.update({k:outcome[k] for k in ('runner','runner_sha256','policy_sha256')})
        # Validate live owner identity before exposing the new catalog pin.
        observed=cluster_owner.query(expected)
        launch.require(observed['storage_binding']['state']=='VERIFIED' and observed['limits']==local['before_limits'],
                       'Native readback or runtime limits changed')
        launch.require(observed.get('disk_request_version')==1,'Native disk request protocol unavailable')
        expected.update(disk_request_version=1,max_run_bytes=observed['max_run_bytes'])
        with launch.DEFAULT.with_suffix('.lock').open('a') as lock:
            fcntl.flock(lock,fcntl.LOCK_EX)
            current=launch.validate(launch.load(launch.DEFAULT));present=current['nodes'][a.node]
            launch.require(present in (node,expected),'Node changed; preserve remote transition and reconcile explicitly')
            for program in current['programs'].values():
                profile=program.get('profiles',{}).get(a.node)
                if profile and profile['argv'][1]==node['runner']:profile['argv'][1]=expected['runner']
            current['nodes'][a.node]=expected;launch.validate(current);launch.atomic(launch.DEFAULT,current)
        launch.atomic(folder/'result.json',{'status':'BOUND','node':a.node,'operation_id':a.operation_id,
                      'outcome':outcome,'readback':observed})
        print(json.dumps({'status':'BOUND','node':a.node,'operation_id':a.operation_id,
                          'runner_sha256':expected['runner_sha256'],'limits_changed':False}))


if __name__=='__main__':main()
