"""Enroll the existing personal evaluation VM in OMC's cluster-job contract.

No VM RAM/disk resize, existing service restart, credential copy, or local
admission override. The dedicated non-login account executes only fixed CI tasks.
"""
import argparse
import base64
import copy
import fcntl
import hashlib
import importlib.util
import json
from pathlib import Path
import subprocess
import sys

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from scripts import program_launch as launch,cluster_owner


def plan(ssh, root, user, worker, node_binary, uv_binary):
    launch.token(ssh)
    launch.require(root.startswith('/') and root != '/' and '..' not in Path(root).parts, 'Owner directory')
    launch.require(user=='hoh-ci', 'Dedicated non-login CI account required')
    return {'schema':'omc-cluster-owner/1','enabled':True,'authority':'Dimension Walker',
            'host_uid':'host:inspect-eval-01','root':root,'python':'/usr/bin/python3',
            'user':user,'home':root+'/home',
            'work_root':root+'/workspace/runs','cache_root':root+'/workspace/cache',
            'tasks':{x:x for x in ('toolchain','python','interface','engine-node','engine-python','linux-contract','acceptance')},
            'max_memory_bytes':4*1024**3,'aggregate_memory_bytes':4*1024**3,
            'reserve_bytes':4*1024**3,'max_parallel':1,'cpu_cores':2,'max_seconds':3600,
            'max_archive_bytes':256*1024**2,'max_package_bytes':2*1024**3,
            'max_run_bytes':4*1024**3,'max_retained_bytes':24*1024**3,
            'disk_reserve_bytes':20*1024**3,
            'tools':{'node':node_binary,'uv':uv_binary}}


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--ssh',required=True);p.add_argument('--root',required=True)
    p.add_argument('--worker',type=Path,required=True);p.add_argument('--user',default='hoh-ci')
    p.add_argument('--node-binary',default='/usr/bin/true');p.add_argument('--uv-binary',default='/usr/bin/true')
    p.add_argument('--maintain-successful-ci',action=argparse.BooleanOptionalAction,default=None)
    p.add_argument('--apply',action='store_true');a=p.parse_args()
    policy=plan(a.ssh,a.root,a.user,a.worker,a.node_binary,a.uv_binary)
    if a.maintain_successful_ci is not None:policy['maintain_successful_ci']=a.maintain_successful_ci
    files={name:{'data':base64.b64encode(data).decode(),'sha256':hashlib.sha256(data).hexdigest()}
           for name,data in [('cluster_job.py',(ROOT/'scripts/cluster_job.py').read_bytes()),
                             ('bounded_tmp.py',(ROOT/'scripts/bounded_tmp.py').read_bytes()),
                             ('cluster-ci-worker.py',a.worker.read_bytes())]}
    release=launch.digest({k:v['sha256'] for k,v in files.items()})
    if not a.apply:
        print(json.dumps({'node':'inspect-eval-01','policy':policy,'release':release}));return 0
    original=launch.validate(launch.load(launch.DEFAULT));c=copy.deepcopy(original)
    old=c['nodes'].get('inspect-eval-01')
    if old:
        launch.require(old.get('authority')=='Dimension Walker' and old.get('uid')=='host:inspect-eval-01',
                       'Existing evaluation identity differs')
        if old.get('adapter')=='cluster-job':
            launch.require(old['state_root']==a.root,'Owner root relocation needs a separate migration')
        else:
            launch.require(old.get('adapter')=='connect-only','Existing evaluation executor must be preserved')
    spec=importlib.util.spec_from_file_location('existing_cluster_installer',ROOT/'deploy/configure_cluster_owner.py')
    installer=importlib.util.module_from_spec(spec);spec.loader.exec_module(installer)
    # The existing installer owns release hashes, directories, policy and upgrades.
    preparation='''
import pwd,subprocess,pathlib
try:
 account=pwd.getpwnam('hoh-ci')
 assert account.pw_shell=='/usr/sbin/nologin', 'Existing account is not the dedicated worker'
except KeyError:
 subprocess.run(['useradd','--system','--user-group','--no-create-home','--shell','/usr/sbin/nologin','hoh-ci'],check=True)
'''
    route={'ssh':[a.ssh]}
    r=subprocess.run(launch.remote(route,['sudo','-n','/usr/bin/python3','-c',preparation]),
                     capture_output=True,timeout=20)
    launch.require(r.returncode==0,'Dedicated worker account unavailable: '+r.stderr.decode(errors='replace')[-300:])
    flags={arg.split('=')[0] for arg in sys.argv[1:] if arg.startswith('--')}
    tool_overrides=[name for flag,name in [('--node-binary','node'),('--uv-binary','uv')] if flag in flags]
    r=subprocess.run(launch.remote(route,['sudo','-n','/usr/bin/python3','-c',installer.INSTALL]),
                     input=json.dumps({'files':files,'release':release,'policy':policy,
                                       'preserve_existing':True,'overrides':['maintain_successful_ci'] if a.maintain_successful_ci is not None else [],
                                       'tool_overrides':tool_overrides,
                                       'expected_policy_sha256':old.get('policy_sha256') if old else None}).encode(),
                     capture_output=True,timeout=30)
    launch.require(r.returncode==0,'Evaluation install failed: '+r.stderr.decode(errors='replace')[-500:])
    observed=json.loads(r.stdout)
    prepare_home='''
import pathlib,pwd,os,sys
home=pathlib.Path(sys.argv[1]);home.mkdir(exist_ok=True)
u=pwd.getpwnam('hoh-ci');os.chown(home,u.pw_uid,u.pw_gid);home.chmod(0o700)
'''
    subprocess.run(launch.remote(route,['sudo','-n','/usr/bin/python3','-c',prepare_home,policy['home']]),check=True,timeout=15)
    node={'uid':'host:inspect-eval-01','physical_host_uid':'host:proxmox',
          'authority':'Dimension Walker','adapter':'cluster-job','ssh':[a.ssh],'sudo':True,
          'python':policy['python'],'runner':observed['runner'],'config':observed['config'],
          'state_root':a.root,'max_job_bytes':observed['limits']['max_memory_bytes'],
          'reserve_bytes':observed['limits']['reserve_bytes'],
          'runner_sha256':files['cluster_job.py']['sha256'],'python_sha256':observed['python_sha256'],
          'policy_sha256':observed['policy_sha256'],'source_ref':'docs/PROGRAM_LAUNCH.md:evaluation VM'}
    c['nodes']['inspect-eval-01']=node
    for task in policy['tasks']:
        program=c['programs'].setdefault('hoh-ci-'+task,{'kind':'batch','memory_bytes':1024**3,
            'timeout_seconds':3600,'max_disk_bytes':8*1024**3,'max_output_bytes':8*1024**2,
            'stdin':'workload-data','profiles':{},'source_ref':'HOH:docs/SERVER_CI.md'})
        program['profiles']['inspect-eval-01']={'argv':[policy['python'],observed['runner'],'--task',task],
            'cwd':a.root,'executable_sha256':observed['python_sha256']}
    launch.validate(c)
    with launch.DEFAULT.with_suffix('.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        current=launch.validate(launch.load(launch.DEFAULT))
        launch.require(current['nodes'].get('inspect-eval-01')==original['nodes'].get('inspect-eval-01'),
                       'Evaluation binding changed; installed release requires reconciliation')
        backup=launch.DEFAULT.with_name('catalog.before-eval-'+launch.digest(current)[:12]+'.json')
        if not backup.exists():launch.atomic(backup,current)
        current['nodes']['inspect-eval-01']=node
        for task in policy['tasks']:
            name='hoh-ci-'+task
            current['programs'].setdefault(name,c['programs'][name])['profiles']['inspect-eval-01']=c['programs'][name]['profiles']['inspect-eval-01']
        # Full backend CI exceeded its 20-minute test budget on the HDD-backed
        # evaluation guest. Keep it on the native Linux build worker instead.
        if 'hoh-ci-backend' in current['programs']:
            current['programs']['hoh-ci-backend']['profiles'].pop('inspect-eval-01',None)
        launch.validate(current);launch.atomic(launch.DEFAULT,current)
    print(json.dumps({'status':'INSTALLED_AND_BOUND','node':'inspect-eval-01',
                      'observation':cluster_owner.query(node)}));return 0


if __name__=='__main__':sys.exit(main())
