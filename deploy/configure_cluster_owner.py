"""Install an explicitly selected personal POSIX owner and bind existing launch."""
import argparse
import base64
import copy
import fcntl
import hashlib
import json
from pathlib import Path
import shlex
import subprocess
import sys

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from scripts import program_launch as launch,cluster_owner

INSTALL='''
import base64,hashlib,json,os,pathlib,pwd,sys,fcntl
r=json.load(sys.stdin); p=r['policy']; root=pathlib.Path(p['root'])
root.mkdir(parents=True,exist_ok=True)
for name in ('runs','packages','cache','runtime','tools'):(root/name).mkdir(exist_ok=True)
for name in ('work_root','cache_root'):
 if p.get(name):pathlib.Path(p[name]).mkdir(parents=True,exist_ok=True)
lock=(root/'owner.lock').open('a');fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
config=root/'owner.json'
if config.exists():
 old=json.loads(config.read_text())
 if r.get('expected_policy_sha256'):
  assert hashlib.sha256(config.read_bytes()).hexdigest()==r['expected_policy_sha256'], 'Owner policy changed before upgrade'
 assert old['enabled'] and old['host_uid']==p['host_uid'], 'Owner disabled or identity changed'
 for f in (root/'runs').glob('*/run.json'):
  assert json.loads(f.read_text())['status'] in ('SUCCEEDED','FAILED','CANCELLED'), 'Unresolved run blocks upgrade'
 backup=root/('owner.before-'+hashlib.sha256(config.read_bytes()).hexdigest()+'.json')
 if not backup.exists():backup.write_bytes(config.read_bytes())
 if r.get('preserve_existing'):
  incoming=p; p=dict(old)
  for field in r['overrides']:
   if field in incoming:p[field]=incoming[field]
  p['tasks']={**old['tasks'],**incoming['tasks']}
  p['tools']=dict(old['tools'])
  for tool in r.get('tool_overrides',[]):p['tools'][tool]=incoming['tools'][tool]
release=root/'runtime'/r['release'];release.mkdir(exist_ok=True)
for name,value in r['files'].items():
 data=base64.b64decode(value['data']);assert hashlib.sha256(data).hexdigest()==value['sha256']
 path=release/name
 if path.exists():assert path.read_bytes()==data,'Immutable release changed'
 else:path.write_bytes(data);path.chmod(0o644)
p['runner']=str(release/'cluster_job.py');p['worker']=str(release/'cluster-ci-worker.py')
if 'bounded_tmp.py' in r['files']:p['bounded_tmp_sha256']=r['files']['bounded_tmp.py']['sha256']
p['python_sha256']=hashlib.sha256(pathlib.Path(p['python']).read_bytes()).hexdigest()
p['worker_sha256']=r['files']['cluster-ci-worker.py']['sha256']
for name,entry in r.get('owner_files',{}).items():
 assert p['host_uid']=='host:dgx' and name=='resolv-'+entry['sha256']+'.conf','Named DGX resolver only'
 data=base64.b64decode(entry['data']);assert hashlib.sha256(data).hexdigest()==entry['sha256']
 path=root/name;assert p['dns']=={'path':str(path),'sha256':entry['sha256']},'Resolver policy binding'
 if path.exists():assert path.read_bytes()==data,'Immutable resolver changed'
 else:path.write_bytes(data);path.chmod(0o644)
if os.getuid()==0:
 owner=pwd.getpwnam(p['user'])
 for name in ('runs','packages','cache','tools'):os.chown(root/name,owner.pw_uid,owner.pw_gid)
 for name in ('work_root','cache_root'):
  if p.get(name):os.chown(p[name],owner.pw_uid,owner.pw_gid)
 if p.get('cache_root'):os.chown(pathlib.Path(p['cache_root']).parent,owner.pw_uid,owner.pw_gid)
temporary=config.with_suffix('.writing');temporary.write_text(json.dumps(p,sort_keys=True));temporary.chmod(0o644);temporary.replace(config)
print(json.dumps({'runner':p['runner'],'worker':p['worker'],'python_sha256':p['python_sha256'],
 'policy_sha256':hashlib.sha256(config.read_bytes()).hexdigest(),'config':str(config),
 'limits':{k:p[k] for k in ('max_memory_bytes','reserve_bytes')}}))
'''


def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--node',required=True,choices=['windows-metahumo-wsl','mac-operator','macbook'])
    ap.add_argument('--ssh',required=True,nargs='+');ap.add_argument('--wsl-distribution')
    ap.add_argument('--remote-root',required=True);ap.add_argument('--python',default='/usr/bin/python3')
    ap.add_argument('--user',required=True);ap.add_argument('--home',required=True)
    ap.add_argument('--worker',type=Path,required=True)
    ap.add_argument('--work-root');ap.add_argument('--cache-root')
    ap.add_argument('--backing-path');ap.add_argument('--disk-gib',type=int,default=4)
    ap.add_argument('--node-binary',default='/usr/bin/true');ap.add_argument('--uv-binary',default='/usr/bin/true')
    ap.add_argument('--recovery-project',action='append',
                    help='Enroll an exact repository for verified omc-ci-result/1 scratch retirement')
    ap.add_argument('--maintain-successful-ci',action=argparse.BooleanOptionalAction,default=None)
    ap.add_argument('--memory-gib',type=int,default=1);ap.add_argument('--reserve-gib',type=int,default=2)
    ap.add_argument('--cpu-cores',type=int,default=2);ap.add_argument('--apply',action='store_true')
    a=ap.parse_args();c=launch.validate(launch.load(launch.DEFAULT));original=copy.deepcopy(c)
    launch.require(a.remote_root.startswith('/') and a.home.startswith('/'),'POSIX root/home required')
    node=c['nodes'].get(a.node,{})
    launch.require(node.get('authority','Dimension Walker')=='Dimension Walker','Personal nodes only')
    if node.get('adapter')=='cluster-job':
        launch.require(node['state_root']==a.remote_root,'Owner root relocation needs a separate migration')
    files={name:{'data':base64.b64encode(data).decode(),'sha256':hashlib.sha256(data).hexdigest()}
           for name,data in [('cluster_job.py',(ROOT/'scripts/cluster_job.py').read_bytes()),
                             ('bounded_tmp.py',(ROOT/'scripts/bounded_tmp.py').read_bytes()),('cluster-ci-worker.py',a.worker.read_bytes())]}
    release=launch.digest({k:v['sha256'] for k,v in files.items()})
    tasks={k:k for k in ('toolchain','backend','python','interface','engine-node','engine-python')}
    if a.wsl_distribution:tasks['linux-contract']='linux-contract'
    # Browser acceptance consumes HOH's sealed Linux x64 service bundle.
    if a.node=='windows-metahumo-wsl':tasks['acceptance']='acceptance'
    policy={'schema':'omc-cluster-owner/1','enabled':True,'authority':'Dimension Walker','host_uid':'host:'+a.node,
        'root':a.remote_root,'python':a.python,'user':a.user,'home':a.home,'tasks':tasks,
        'max_memory_bytes':a.memory_gib*1024**3,'aggregate_memory_bytes':a.memory_gib*1024**3,
        'reserve_bytes':a.reserve_gib*1024**3,'max_parallel':1,'cpu_cores':a.cpu_cores,'max_seconds':7200,
        'max_archive_bytes':256*1024**2,'max_package_bytes':2*1024**3,'max_run_bytes':a.disk_gib*1024**3,
        'max_retained_bytes':16*1024**3,'disk_reserve_bytes':8*1024**3,
        'tools':{'node':a.node_binary,'uv':a.uv_binary}}
    if a.work_root:policy['work_root']=a.work_root
    if a.cache_root:policy['cache_root']=a.cache_root
    if a.backing_path:policy['backing_path']=a.backing_path
    if a.recovery_project is not None:
        from scripts.cluster_job import recovery_projects
        policy['storage_recovery_projects'] = a.recovery_project
        recovery_projects(policy)
    if 'physical_pool' in node:
        policy['physical_pool_uuid'] = node['physical_pool']['pool_uuid']
    if a.maintain_successful_ci is not None:policy['maintain_successful_ci']=a.maintain_successful_ci
    route={'ssh':a.ssh,'wsl_distribution':a.wsl_distribution}
    if not a.apply:print(json.dumps({'status':'PLAN','node':a.node,'policy':policy,'release':release}));return 0
    if a.wsl_distribution:
        argv=['wsl.exe','-d',a.wsl_distribution,'-u','root','--exec',a.python,'-c',INSTALL]
        values=','.join("'"+x.replace("'","''")+"'" for x in argv)
        script='$a=@('+values+'); & $a[0] @($a[1..($a.Count-1)]); exit $LASTEXITCODE'
        command=[*launch.SSH,a.ssh[0],'powershell.exe -NoProfile -NonInteractive -EncodedCommand '+base64.b64encode(script.encode('utf-16le')).decode()]
    else:command=launch.remote(route,[a.python,'-c',INSTALL])
    flags=set(x.split('=')[0] for x in sys.argv[1:] if x.startswith('--'))
    mapping={'--work-root':['work_root'],'--cache-root':['cache_root'],'--backing-path':['backing_path'],
             '--memory-gib':['max_memory_bytes','aggregate_memory_bytes'],'--reserve-gib':['reserve_bytes'],
             '--cpu-cores':['cpu_cores'],'--disk-gib':['max_run_bytes'],'--python':['python']}
    overrides=[field for flag,fields in mapping.items() if flag in flags for field in fields]
    if a.recovery_project is not None:overrides.append('storage_recovery_projects')
    if 'physical_pool' in node:overrides.append('physical_pool_uuid')
    if a.maintain_successful_ci is not None:overrides.append('maintain_successful_ci')
    tool_overrides=[name for flag,name in [('--node-binary','node'),('--uv-binary','uv')] if flag in flags]
    r=subprocess.run(command,input=json.dumps({'files':files,'release':release,'policy':policy,'preserve_existing':True,
                    'overrides':overrides,'tool_overrides':tool_overrides,
                    'expected_policy_sha256':node.get('policy_sha256')}).encode(),capture_output=True,timeout=45)
    launch.require(r.returncode==0,'Install failed: '+r.stderr.decode(errors='replace')[-1500:])
    raw=json.loads(r.stdout)
    node.update(uid='host:'+a.node,authority='Dimension Walker',adapter='cluster-job',ssh=a.ssh,
        python=a.python,runner=raw['runner'],config=raw['config'],state_root=a.remote_root,
        max_job_bytes=raw['limits']['max_memory_bytes'],reserve_bytes=raw['limits']['reserve_bytes'],
        runner_sha256=files['cluster_job.py']['sha256'],python_sha256=raw['python_sha256'],policy_sha256=raw['policy_sha256'],
        source_ref='docs/PROGRAM_LAUNCH.md:personal cluster CI')
    if a.wsl_distribution:node.update(wsl_distribution=a.wsl_distribution,physical_host_uid='host:windows-metahumo')
    if a.node=='macbook':node['route_nodes']=['mac-operator']
    c['nodes'][a.node]=node
    for task in tasks:
        name='hoh-ci-'+task
        p=c['programs'].setdefault(name,{'kind':'batch','memory_bytes':1024**3,'timeout_seconds':3600,
            'max_disk_bytes':4*1024**3,'max_output_bytes':8*1024**2,'stdin':'workload-data','profiles':{},
            'source_ref':'HOH:docs/SERVER_CI.md'})
        p['profiles'][a.node]={'argv':[a.python,node['runner'],'--task',task],'cwd':a.remote_root,
                             'executable_sha256':raw['python_sha256']}
    launch.validate(c)
    with launch.DEFAULT.with_suffix('.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        current=launch.validate(launch.load(launch.DEFAULT))
        launch.require(current['nodes'].get(a.node)==original['nodes'].get(a.node),'This node changed during install; inspect before binding')
        backup=launch.DEFAULT.with_name('catalog.before-cluster-'+launch.digest(current)[:12]+'.json')
        if not backup.exists():launch.atomic(backup,current)
        current['nodes'][a.node]=node
        for task in tasks:
            name='hoh-ci-'+task
            current['programs'].setdefault(name,c['programs'][name])['profiles'][a.node]=c['programs'][name]['profiles'][a.node]
        if not a.wsl_distribution and 'hoh-ci-linux-contract' in current['programs']:
            current['programs']['hoh-ci-linux-contract']['profiles'].pop(a.node,None)
        launch.validate(current);launch.atomic(launch.DEFAULT,current)
    observed=cluster_owner.query(node)
    print(json.dumps({'status':'INSTALLED_AND_BOUND','node':a.node,'observation':observed}));return 0


if __name__=='__main__':sys.exit(main())
