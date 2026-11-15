"""Install the verified OMC termination lifecycle on one idle enrolled owner."""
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
from scripts import cluster_owner,program_launch as launch
from deploy.upgrade_cluster_archive import owner_command,INSTALL

OPEN_NATIVE={
 'tests.test_runtime_contract_audit.NativeAdmissionAudit.test_native_and_omc_agree_at_the_same_headroom',
 'tests.test_runtime_contract_audit.NativeAdmissionAudit.test_ram_commitments_cannot_exceed_available_bytes_before_workers_charge'}


def main():
    ap=argparse.ArgumentParser(description=__doc__);ap.add_argument('--node',required=True)
    ap.add_argument('--verification',required=True,type=Path);ap.add_argument('--apply',action='store_true');a=ap.parse_args()
    state=a.verification.resolve();report=json.loads((state/'result.json').read_text())
    task=report.get('owner_receipt',{}).get('task_result',{})
    launch.require(report['status']=='SUCCEEDED' and task.get('schema')=='omc-core-regression/1' and task.get('tests',0)>=70 and
        not task.get('failures') and not task.get('errors') and not task.get('unexpectedSuccesses') and
        set(task.get('expectedFindings',[]))==OPEN_NATIVE,'Exact passing OMC regression evidence required')
    for name in ['scripts/cluster_job.py','scripts/cluster_owner.py','scripts/windows_owner.py','scripts/program_launch.py','scripts/owner_receipt.py']:
        tested=subprocess.check_output(['git','--git-dir='+str(state/'source.git'),'show',task['snapshotCommit']+':repo/'+name])
        launch.require(tested==(ROOT/name).read_bytes(),'Source changed since verification: '+name)
    catalog=launch.validate(launch.load(launch.DEFAULT));node=catalog['nodes'][a.node]
    launch.require(node['adapter']=='cluster-job','Existing cluster owner required')
    before=cluster_owner.query(node);launch.require(before['active']==0,'Owner has active or unresolved work')
    source=(ROOT/'scripts/cluster_job.py').read_bytes();digest=hashlib.sha256(source).hexdigest()
    if not a.apply:print(json.dumps({'status':'PLAN','node':a.node,'runner_sha256':digest,'resources_changed':False}));return
    installer=INSTALL.replace("'archive-'","'lifecycle-'").replace('owner.before-archive-','owner.before-lifecycle-')
    # Admission can become idle before its final maintenance releases both
    # locks. Wait briefly without holding one lock while waiting for the other.
    locking=' fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB);fcntl.flock(stage,fcntl.LOCK_EX|fcntl.LOCK_NB)'
    bounded=''' import time
 deadline=time.monotonic()+10
 while True:
  try:
   fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
   try:fcntl.flock(stage,fcntl.LOCK_EX|fcntl.LOCK_NB)
   except BlockingIOError:
    fcntl.flock(lock,fcntl.LOCK_UN);raise
   break
  except BlockingIOError:
   if time.monotonic()>=deadline:raise
   time.sleep(0.2)'''
    launch.require(installer.count(locking)==1,'Reviewed installation lock contract changed')
    installer=installer.replace(locking,bounded,1)
    request={'config':node['config'],'expected_policy':node['policy_sha256'],'expected_runner':node['runner_sha256'],
             'runner':base64.b64encode(source).decode(),'runner_sha256':digest,'installer':installer}
    loader='import io,json,sys;r=json.load(sys.stdin);sys.stdin=io.StringIO(json.dumps(r));exec(r["installer"])'
    with launch.DEFAULT.with_suffix('.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX);launch.require(launch.load(launch.DEFAULT)==catalog,'Catalog changed')
        result=subprocess.run(owner_command(node,loader),input=json.dumps(request).encode(),capture_output=True,timeout=45)
        launch.require(result.returncode==0,'Lifecycle installation failed: '+result.stderr.decode(errors='replace')[-700:])
        value=json.loads(result.stdout);evidence=ROOT/'.local/ops/core-rebalance-20261111'
        launch.atomic(evidence/(a.node+'-lifecycle-upgrade.json'),value)
        launch.require(launch.load(launch.DEFAULT)==catalog,'Catalog changed; reconcile recorded installation')
        launch.atomic(evidence/(a.node+'-catalog-before-lifecycle.json'),catalog)
        old_runner=node['runner'];node.update({k:value[k] for k in ['runner','runner_sha256','policy_sha256']})
        for program in catalog['programs'].values():
            profile=program.get('profiles',{}).get(a.node)
            if profile and profile['argv'][1]==old_runner:profile['argv'][1]=node['runner']
        launch.validate(catalog);launch.atomic(launch.DEFAULT,catalog)
    after=cluster_owner.query(node);launch.require(before['limits']==after['limits'],'Runtime limits changed')
    print(json.dumps({'status':'UPGRADED','node':a.node,**value}))


if __name__=='__main__':main()
