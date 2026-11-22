"""Prepare/enroll the scoped DGX HOH CI owner after its source-scope decision.

The existing signed native resource endpoint, GPU services and policies stay
independent. This installer consumes a recorded owner decision; it cannot grant
permission merely by constructing a plan or adding a discovery binding.
"""
import argparse
import base64
import fcntl
import hashlib
import json
import ipaddress
from pathlib import Path
import subprocess
import sys

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from scripts import cluster_job,cluster_owner,program_launch as launch
from deploy import configure_cluster_owner


def plan(proposal):
    launch.require(proposal.get('schema')=='omc-dgx-ci-proposal/1' and proposal['host_uid']=='host:dgx','DGX CI proposal required')
    launch.require(proposal['projects'] in cluster_job.APPROVED_DGX_SCOPES,'Exact project scope required')
    root='/var/lib/omc-hoh-ci'
    p={'schema':'omc-cluster-owner/1','enabled':True,'authority':'METAHUMO','host_uid':'host:dgx',
       'root':root,'user':'omc-hoh-ci','home':root+'/home','python':'/usr/bin/python3',
       'work_root':root+'/workspace/runs','cache_root':root+'/workspace/cache',
       'source_scope':{'projects':proposal['projects'],'purpose':'FIXED_COMMIT_CI_ONLY',
                       'decision_ref':'urn:omc:source-decision:sha256:'+launch.digest(proposal)},
       # chu-check needs its own pinned worker (deploy/extend_dgx_ci.py); enrollment installs HOH tasks only.
       'tasks':{t:t for t in sorted((cluster_job.REGENERABLE_TASKS-{'chu-check'})|{'toolchain'})},
       'max_memory_bytes':proposal['memory_bytes'],'aggregate_memory_bytes':proposal['memory_bytes'],
       'reserve_bytes':proposal['reserve_bytes'],'cpu_cores':proposal['cpu_cores'],
       'max_parallel':proposal['parallel_jobs'],'max_seconds':proposal['timeout_seconds'],
       'max_archive_bytes':proposal['max_archive_bytes'],'max_run_bytes':proposal['max_run_bytes'],
       'max_package_bytes':2*1024**3,'max_retained_bytes':proposal['max_retained_bytes'],
       'disk_reserve_bytes':proposal['disk_reserve_bytes'],'maintain_successful_ci':True,
       'tools':{'node':'/usr/bin/true','uv':'/usr/bin/true'}}
    cluster_job.validate_dgx_policy(p)
    return p


def require_decision(proposal):
    launch.require(proposal.get('status')=='APPROVED' and isinstance(proposal.get('source_decision'),str)
                   and proposal['source_decision'].strip(),'Source scope decision is pending; proposal is not authorization')


def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--proposal',type=Path,default=ROOT/'.local/launch/dgx-ci-proposal.json')
    ap.add_argument('--worker',type=Path,default=ROOT.parent/'HOH/scripts/cluster-ci-worker.py')
    ap.add_argument('--node-binary');ap.add_argument('--uv-binary')
    ap.add_argument('--dns-server',action='append',default=[],help='Verified DNS address, bound only inside CI units')
    ap.add_argument('--apply',action='store_true');a=ap.parse_args()
    proposal=launch.load(a.proposal);policy=plan(proposal)
    owner_files={}
    if a.dns_server:
        servers=[str(ipaddress.ip_address(value)) for value in a.dns_server]
        launch.require(len(servers)<=3,'Resolver server bound')
        data=(''.join('nameserver '+server+'\n' for server in servers)+'options timeout:2 attempts:2\n').encode()
        digest=hashlib.sha256(data).hexdigest();name='resolv-'+digest+'.conf'
        policy['dns']={'path':policy['root']+'/'+name,'sha256':digest}
        owner_files[name]={'data':base64.b64encode(data).decode(),'sha256':digest}
    for name,value in [('node',a.node_binary),('uv',a.uv_binary)]:
        if value:policy['tools'][name]=value
    files={name:{'data':base64.b64encode(data).decode(),'sha256':hashlib.sha256(data).hexdigest()}
           for name,data in [('cluster_job.py',(ROOT/'scripts/cluster_job.py').read_bytes()),('cluster-ci-worker.py',a.worker.read_bytes())]}
    release=launch.digest({k:v['sha256'] for k,v in files.items()})
    if not a.apply:
        print(json.dumps({'status':'PLAN','decision':proposal['status'],'policy':policy,'release':release}));return 0
    require_decision(proposal)  # Before any remote write or source transmission.
    original=launch.validate(launch.load(launch.DEFAULT));old=original['nodes']['dgx']
    launch.require(old['uid']=='host:dgx' and old['authority']=='METAHUMO','Preserve the existing DGX identity/authority')
    launch.require(old['adapter'] in {'connect-only','cluster-job'},'Existing DGX executor must be preserved')
    if old['adapter']=='cluster-job':launch.require(cluster_owner.query(old)['active']==0,'DGX CI owner is active')
    route={'ssh':['dgx']}
    preparation="""
import os,pathlib,pwd,subprocess
try:
 u=pwd.getpwnam('omc-hoh-ci');assert u.pw_shell=='/usr/sbin/nologin','Dedicated CI account required'
except KeyError:
 subprocess.run(['useradd','--system','--user-group','--no-create-home','--shell','/usr/sbin/nologin','omc-hoh-ci'],check=True)
 u=pwd.getpwnam('omc-hoh-ci')
assert subprocess.check_output(['id','-G','omc-hoh-ci'],text=True).split()==[str(u.pw_gid)],'No privileged supplementary groups'
home=pathlib.Path('/var/lib/omc-hoh-ci/home');home.mkdir(parents=True,exist_ok=True);os.chown(home,u.pw_uid,u.pw_gid);home.chmod(0o700)
"""
    for script,data in [(preparation,None),(configure_cluster_owner.INSTALL,
            json.dumps({'files':files,'release':release,'policy':policy,'preserve_existing':True,
                'overrides':['dns'] if owner_files else [],'owner_files':owner_files,
                'tool_overrides':[name for name,arg in [('node',a.node_binary),('uv',a.uv_binary)] if arg],
                'expected_policy_sha256':old.get('policy_sha256')}).encode())]:
        r=subprocess.run(launch.remote(route,['sudo','-n','/usr/bin/python3','-c',script]),
                         input=data,capture_output=True,timeout=45)
        launch.require(r.returncode==0,'Scoped DGX installation failed: '+r.stderr.decode(errors='replace')[-800:])
    observed=json.loads(r.stdout)
    node={**old,'adapter':'cluster-job','ssh':['dgx'],'sudo':True,'python':policy['python'],'runner':observed['runner'],
          'config':observed['config'],'state_root':policy['root'],'source_scope':policy['source_scope'],
          'max_job_bytes':observed['limits']['max_memory_bytes'],'reserve_bytes':observed['limits']['reserve_bytes'],
          'runner_sha256':files['cluster_job.py']['sha256'],'policy_sha256':observed['policy_sha256'],
          'python_sha256':observed['python_sha256'],'source_ref':'docs/PROGRAM_LAUNCH.md:scoped DGX CI'}
    with launch.DEFAULT.with_suffix('.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX);current=launch.validate(launch.load(launch.DEFAULT))
        launch.require(current['nodes']['dgx']==old,'DGX binding changed during installation; reconcile it')
        backup=launch.DEFAULT.with_name('catalog.before-dgx-ci-'+launch.digest(current)[:12]+'.json')
        if not backup.exists():launch.atomic(backup,current)
        current['nodes']['dgx']=node
        for task in policy['tasks']:
            name='hoh-ci-'+task
            program=current['programs'].setdefault(name,{'kind':'batch','memory_bytes':1024**3,'timeout_seconds':3600,
                'max_disk_bytes':4*1024**3,'max_output_bytes':8*1024**2,'stdin':'workload-data','profiles':{},
                'source_ref':'HOH:docs/SERVER_CI.md'})
            program['profiles']['dgx']={'argv':[node['python'],node['runner'],'--task',task],
                                       'cwd':node['state_root'],'executable_sha256':node['python_sha256']}
        launch.validate(current);launch.atomic(launch.DEFAULT,current)
    print(json.dumps({'status':'INSTALLED_AND_BOUND','node':'dgx','observation':cluster_owner.query(node)}))
    return 0


if __name__=='__main__':sys.exit(main())
