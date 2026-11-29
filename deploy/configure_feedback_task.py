"""Add the fixed feedback task to an idle existing personal OMC owner, preserving its policy."""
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
from deploy.install_cluster_runner import rollout_impact
from scripts import program_launch as launch,cluster_owner

INSTALL=r"""
import base64,fcntl,hashlib,json,pathlib,sys,os
r=json.load(sys.stdin);path=pathlib.Path(r['config']);before=path.read_bytes();p=json.loads(before)
assert hashlib.sha256(before).hexdigest()==r['expected_policy'],'Policy changed before extension'
assert p['enabled'] and p['authority']=='Dimension Walker' and p['host_uid']==r.get('host_uid','host:windows-metahumo-wsl'),'Exact personal owner required'
root=pathlib.Path(p['root']);lock=(root/'owner.lock').open('a');fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
assert path.read_bytes()==before,'Policy changed while acquiring owner'
for f in (root/'runs').glob('*/run.json'):
 assert json.loads(f.read_text())['status'] in ('SUCCEEDED','FAILED','CANCELLED'),'Active/uncertain run blocks extension'
old=p.get('feedback_extension')
if old:
 assert p['worker_sha256']==old['wrapper_sha256'],'Foreign worker superseded extension'
 base=old['base_worker'];base_sha=old['base_sha256']
else:base=p['worker'];base_sha=p['worker_sha256']
assert hashlib.sha256(pathlib.Path(base).read_bytes()).hexdigest()==base_sha,'Existing worker changed'
data=base64.b64decode(r['worker']);assert hashlib.sha256(data).hexdigest()==r['worker_sha256']
release=root/'runtime'/('feedback-'+r['worker_sha256']);release.mkdir(exist_ok=True)
worker=release/'feedback-worker.py'
if worker.exists():assert worker.read_bytes()==data,'Immutable worker changed'
else:worker.write_bytes(data);worker.chmod(0o644)
wrapper=release/'dispatch.py'
text=('import hashlib,runpy,sys\nfrom pathlib import Path\n'
 'if len(sys.argv)==2 and sys.argv[1]=="feedback-browser":\n'
 '    target='+repr(str(worker))+'\n    expected='+repr(r['worker_sha256'])+'\n'
 'else:\n    target='+repr(base)+'\n    expected='+repr(base_sha)+'\n'
 'assert hashlib.sha256(Path(target).read_bytes()).hexdigest()==expected,"Worker bytes changed"\n'
 'runpy.run_path(target,run_name="__main__")\n')
if wrapper.exists():assert wrapper.read_text()==text,'Immutable dispatcher changed'
else:wrapper.write_text(text);wrapper.chmod(0o644)
backup=root/('owner.before-feedback-'+r['expected_policy']+'.json')
if not backup.exists():backup.write_bytes(before)
p['worker']=str(wrapper);p['worker_sha256']=hashlib.sha256(wrapper.read_bytes()).hexdigest()
p['tasks']['feedback-browser']='feedback-browser'
p['feedback_extension']={'base_worker':base,'base_sha256':base_sha,'worker':str(worker),'worker_sha256':r['worker_sha256'],'wrapper_sha256':p['worker_sha256']}
# All host resource limits and existing tasks remain byte-equivalent values.
original=json.loads(before)
for k in original:
 if k not in ('worker','worker_sha256','tasks','feedback_extension'):assert p[k]==original[k]
assert all(p['tasks'][k]==v for k,v in original['tasks'].items())
if r.get('fix_stage_capacity'):
 import ast
 runner=pathlib.Path(original['runner']);raw=runner.read_bytes()
 assert hashlib.sha256(raw).hexdigest()==r['expected_runner'],'Installed owner runner changed'
 text=raw.decode();tree=ast.parse(text);stage=next(n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name=='stage')
 assert [a.arg for a in stage.args.args] in (['p','expected','stream'],['p','expected','stream','expected_bytes']),'Unknown stage signature'
 stage_source=r['stage_source']
 if not any(isinstance(n,ast.FunctionDef) and n.name=='source_metadata' for n in tree.body):
  assert p['authority']=='Dimension Walker' and p['host_uid']=='host:windows-metahumo-wsl','Preserve source validation boundary'
  stage_source=stage_source.replace('        source_metadata(temporary,p)\n','').replace('        source_metadata(temporary, p)\n','')
 lines=text.splitlines(True);text=''.join(lines[:stage.lineno-1])+stage_source+'\n'+''.join(lines[stage.end_lineno:])
 marker="'schema': 'omc-cluster-status/1',"
 if "'stage_accepts_expected_bytes': True" not in text:
  assert text.count(marker)==1;text=text.replace(marker,marker+" 'stage_accepts_expected_bytes': True,",1)
 parser="ap.add_argument('--sha256');ap.add_argument('--key')"
 if "ap.add_argument('--expected-bytes',type=int)" not in text:
  assert text.count(parser)==1;text=text.replace(parser,parser+";ap.add_argument('--expected-bytes',type=int)",1)
 call="value=stage(p,a.sha256,sys.stdin.buffer)"
 if call in text:text=text.replace(call,"value=stage(p,a.sha256,sys.stdin.buffer,a.expected_bytes)",1)
 else:assert "value=stage(p,a.sha256,sys.stdin.buffer,a.expected_bytes)" in text
 ast.parse(text);raw=text.encode();runner_sha=hashlib.sha256(raw).hexdigest();release=root/'runtime'/('stage-capacity-'+runner_sha);release.mkdir(exist_ok=True)
 target=release/'cluster_job.py'
 if target.exists():assert target.read_bytes()==raw,'Immutable runner changed'
 else:target.write_bytes(raw);target.chmod(0o644)
 p['runner']=str(target)
temp=path.with_suffix('.feedback-writing');temp.write_text(json.dumps(p,sort_keys=True));temp.chmod(0o644);temp.replace(path)
print(json.dumps({'policy_sha256':hashlib.sha256(path.read_bytes()).hexdigest(),'worker':str(worker),'worker_sha256':r['worker_sha256'],'previous_policy_sha256':r['expected_policy'],'resource_limits_changed':False,'runner':p.get('runner'),'runner_sha256':hashlib.sha256(pathlib.Path(p['runner']).read_bytes()).hexdigest() if p.get('runner') else None}))
"""

def main():
 ap=argparse.ArgumentParser(description=__doc__);ap.add_argument('--worker',type=Path);ap.add_argument('--apply',action='store_true');ap.add_argument('--impact-only',action='store_true',help='Read local launch intents that a feedback worker policy rotation would strand');ap.add_argument('--fix-stage-capacity',action='store_true',help='Preserve all caps; bound incoming bytes to actual remaining package space')
 ap.add_argument('--node',default='windows-metahumo-wsl',help='Registered personal cluster-job owner with a known physical host')
 a=ap.parse_args();require=launch.require
 require(not (a.apply and a.impact_only),'Choose one feedback extension mode')
 c=launch.validate(launch.load(launch.DEFAULT));original=copy.deepcopy(c);n=c['nodes'][a.node]
 impact=rollout_impact(c,a.node,launch.DEFAULT.parent/'runs')
 if a.impact_only:
  require(a.worker is None and not a.fix_stage_capacity,'Impact-only does not read or install a worker')
  print(json.dumps(impact));return
 require(a.worker is not None,'Worker is required unless --impact-only')
 raw=a.worker.read_bytes()
 require(len(raw)<64*1024 and n['authority']=='Dimension Walker' and n['adapter']=='cluster-job','Bounded personal worker')
 # A comparison route must name its physical machine; an unknown one cannot pair with another host.
 require(bool(n.get('physical_host_uid')),'Physical host required')
 require(not a.fix_stage_capacity or a.node=='windows-metahumo-wsl','Stage repair is defined for the WSL owner only')
 require(impact['status']=='CLEAR_AT_OBSERVATION','Local requests would be stranded or need reconciliation; inspect --impact-only')
 before=cluster_owner.query(n);require(before['active']==0,'Existing owner busy')
 payload={'config':n['config'],'host_uid':n['uid'],'expected_policy':n['policy_sha256'],'worker':base64.b64encode(raw).decode(),'worker_sha256':hashlib.sha256(raw).hexdigest()}
 payload.update(fix_stage_capacity=a.fix_stage_capacity,expected_runner=n['runner_sha256'])
 if a.fix_stage_capacity:
  import inspect
  from scripts import cluster_job
  payload['stage_source']=inspect.getsource(cluster_job.stage)
 if not a.apply:print(json.dumps({'status':'PLAN','node':n['uid'],'worker_sha256':payload['worker_sha256'],'resource_limits_changed':False}));return
 # Windows SSH's command line is bounded: transport the reviewed installer on
 # stdin, together with its fixed request, rather than embedding it in argv.
 payload['installer']=INSTALL
 loader="import io,json,sys; r=json.load(sys.stdin); sys.stdin=io.StringIO(json.dumps(r)); exec(r['installer'])"
 from deploy.upgrade_cluster_archive import owner_command
 # Serialize the local binding transaction and recheck before any remote change.
 with launch.DEFAULT.with_suffix('.lock').open('a') as lock:
  fcntl.flock(lock,fcntl.LOCK_EX)
  require(launch.load(launch.DEFAULT)==original,'Catalog changed before install')
  require(rollout_impact(c,a.node,launch.DEFAULT.parent/'runs')['status']=='CLEAR_AT_OBSERVATION',
          'Pending local requests appeared before install; inspect --impact-only')
  r=subprocess.run(owner_command(n,loader),input=json.dumps(payload).encode(),capture_output=True,timeout=45)
  require(r.returncode==0,'Extension failed: '+r.stderr.decode(errors='replace')[-1000:])
  outcome=json.loads(r.stdout)
  # If later local publication fails, preserve this outcome for exact reconciliation.
  # The WSL receipt keeps its original name; another node's receipt names that node.
  suffix='' if a.node=='windows-metahumo-wsl' else '-'+a.node
  repair=launch.DEFAULT.parent/('feedback-install-'+payload['worker_sha256']+suffix+'.json');launch.atomic(repair,outcome);repair.chmod(0o600)
  require(launch.load(launch.DEFAULT)==original,'Catalog changed after remote install; reconcile stored outcome')
  n['policy_sha256']=outcome['policy_sha256']
  if a.fix_stage_capacity:
   old_runner=n['runner'];n.update(runner=outcome['runner'],runner_sha256=outcome['runner_sha256'])
   for program in c['programs'].values():
    profile=program.get('profiles',{}).get('windows-metahumo-wsl')
    if profile and profile['argv'][1]==old_runner:profile['argv'][1]=n['runner']
  program=c['programs'].setdefault('hoh-feedback-browser',{'kind':'batch','memory_bytes':3*1024**3,'timeout_seconds':1200,'max_disk_bytes':2*1024**3,'max_output_bytes':8*1024**2,'stdin':'workload-data',
   'profiles':{},'source_ref':'HOH:backend/docs/FEEDBACK_CONTROLS.md'})
  # Adding a node keeps every other node's profile: the program is the same on each route.
  program['profiles'][a.node]={'argv':[n['python'],n['runner'],'--task','feedback-browser'],'cwd':n['state_root'],'executable_sha256':n['python_sha256']}
  launch.validate(c)
  backup=launch.DEFAULT.with_name('catalog.before-feedback-'+launch.digest(original)[:12]+'.json')
  if not backup.exists():launch.atomic(backup,original)
  launch.atomic(launch.DEFAULT,c)
 after=cluster_owner.query(n);require(after['active']==0 and after['limits']==before['limits'],'Owner readback mismatch')
 print(json.dumps({'status':'INSTALLED_AND_BOUND','node':n['uid'],**outcome,'limits':after['limits']}))
if __name__=='__main__':main()
