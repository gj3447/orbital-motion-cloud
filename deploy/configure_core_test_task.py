"""Enroll the fixed OMC core regression task on an idle personal POSIX owner."""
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
from scripts import program_launch as launch,cluster_owner
from deploy.upgrade_cluster_archive import owner_command

INSTALL='''
import fcntl,hashlib,json,pathlib,sys
r=json.load(sys.stdin);path=pathlib.Path(r['config']);before=path.read_bytes();p=json.loads(before);root=pathlib.Path(p['root'])
assert p['authority']=='Dimension Walker' and p['host_uid']==r['host_uid'],'Personal owner only'
assert hashlib.sha256(before).hexdigest()==r['expected_policy'],'Policy changed'
with (root/'owner.lock').open('a') as lock:
 fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
 assert path.read_bytes()==before,'Owner policy changed under lock'
 assert all(json.loads(f.read_text())['status'] in ('SUCCEEDED','FAILED','CANCELLED') for f in (root/'runs').glob('*/run.json')),'Owner has unsettled work'
 extension=p.get('core_test_extension')
 if extension:assert p['worker_sha256']==extension['dispatcher_sha256'],'Another dispatcher superseded the core extension'
 base=extension['base_worker'] if extension else p['worker'];base_sha=extension['base_sha256'] if extension else p['worker_sha256']
 assert hashlib.sha256(pathlib.Path(base).read_bytes()).hexdigest()==base_sha,'Existing worker changed'
 source=r['wrapper'].replace('BASE_WORKER_LITERAL',repr(base)).replace('BASE_SHA_LITERAL',repr(base_sha))
 data=source.encode();compile(data,'core-dispatch.py','exec');sha=hashlib.sha256(data).hexdigest()
 directory=root/'runtime'/('core-tests-'+sha);directory.mkdir(exist_ok=True);worker=directory/'dispatch.py'
 if worker.exists():assert worker.read_bytes()==data,'Immutable dispatcher changed'
 else:worker.write_bytes(data);worker.chmod(0o644)
 backup=root/('owner.before-core-tests-'+r['expected_policy']+'.json')
 if not backup.exists():backup.write_bytes(before)
 old=json.loads(before);p['worker']=str(worker);p['worker_sha256']=sha;p['tasks']['omc-core-contracts']='omc-core-contracts'
 p['core_test_extension']={'base_worker':base,'base_sha256':base_sha,'dispatcher_sha256':sha}
 assert all(p[k]==v for k,v in old.items() if k not in ['worker','worker_sha256','tasks','core_test_extension']),'Unrelated owner field changed'
 assert all(p['tasks'][k]==v for k,v in old['tasks'].items()),'Existing task changed'
 temporary=path.with_suffix('.core-writing');temporary.write_text(json.dumps(p,sort_keys=True));temporary.chmod(0o644);temporary.replace(path)
 print(json.dumps({'worker_sha256':sha,'policy_sha256':hashlib.sha256(path.read_bytes()).hexdigest(),'resource_limits_changed':False}))
'''
WRAPPER='''import hashlib,json,os,pathlib,runpy,sys
if len(sys.argv)==2 and sys.argv[1]=='omc-core-contracts':
 source=pathlib.Path(os.environ['OMC_CLUSTER_SOURCE']);meta=json.loads((source/'cluster-input.json').read_text())
 request=json.loads(pathlib.Path(os.environ['OMC_CLUSTER_REQUEST']).read_text())
 assert meta['schema']=='omc-core-input/1' and meta['repository']=='gj3447/orbital_motion_cloud' and meta['revision']==request['revision'],'Fixed OMC snapshot required'
 worker=source/'acceptance-worker.py';assert hashlib.sha256(worker.read_bytes()).hexdigest()==meta['acceptanceWorkerSha256'],'Worker digest changed'
 tools=json.loads(os.environ['OMC_CLUSTER_TOOLS']);cache=pathlib.Path(os.environ['OMC_CLUSTER_CACHE'])
 env={**os.environ,'UV_CACHE_DIR':str(cache/'uv'),'UV_PYTHON_INSTALL_DIR':str(cache/'python')}
 os.execve(tools['uv'],[tools['uv'],'run','--no-project','--python','3.13','python',str(worker)],env)
else:
 target=BASE_WORKER_LITERAL;expected=BASE_SHA_LITERAL
 assert hashlib.sha256(pathlib.Path(target).read_bytes()).hexdigest()==expected,'Existing worker bytes changed'
 runpy.run_path(target,run_name='__main__')
'''

def main():
    ap=argparse.ArgumentParser(description=__doc__);ap.add_argument('--node',choices=['mac-operator','macbook'],required=True);ap.add_argument('--apply',action='store_true');a=ap.parse_args()
    catalog=launch.validate(launch.load(launch.DEFAULT));node=catalog['nodes'][a.node]
    before=cluster_owner.query(node);launch.require(before['active']==0,'Owner busy')
    if not a.apply:print(json.dumps({'node':a.node,'task':'omc-core-contracts','memory':768*1024**2,'timeout':180,'resource_limits_changed':False}));return
    request={'config':node['config'],'host_uid':node['uid'],'expected_policy':node['policy_sha256'],'wrapper':WRAPPER}
    with launch.DEFAULT.with_suffix('.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX);launch.require(launch.load(launch.DEFAULT)==catalog,'Catalog changed')
        r=subprocess.run(owner_command(node,INSTALL),input=json.dumps(request).encode(),capture_output=True,timeout=30)
        launch.require(r.returncode==0,'Core task enrollment failed: '+r.stderr.decode(errors='replace')[-700:]);result=json.loads(r.stdout)
        evidence=ROOT/'.local/ops/core-rebalance-20261111';evidence.mkdir(parents=True,exist_ok=True)
        launch.atomic(evidence/(a.node+'-enrollment.json'),result)
        launch.require(launch.load(launch.DEFAULT)==catalog,'Catalog changed; reconcile recorded enrollment')
        launch.atomic(evidence/(a.node+'-catalog-before.json'),catalog)
        node['policy_sha256']=result['policy_sha256']
        catalog['programs'].setdefault('omc-core-contract-tests',{'kind':'batch','memory_bytes':768*1024**2,'timeout_seconds':180,
            'max_output_bytes':1024**2,'max_disk_bytes':64*1024**2,'stdin':'workload-data','source_ref':'tests/cluster_core_regression.py','profiles':{}})['profiles'][a.node]={
                'argv':[node['python'],node['runner'],'--task','omc-core-contracts'],'cwd':node['state_root'],'executable_sha256':node['python_sha256']}
        launch.validate(catalog);launch.atomic(launch.DEFAULT,catalog)
    after=cluster_owner.query(node);launch.require(before['limits']==after['limits'],'Runtime limits changed')
    print(json.dumps({'status':'ENROLLED','node':a.node,**result}))

if __name__=='__main__':main()
