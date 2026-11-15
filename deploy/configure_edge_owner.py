#!/usr/bin/env python3
"""Enroll only the named airo CPU data-utility owner using installed binaries."""
import argparse
import copy
import fcntl
import hashlib
import json
from pathlib import Path
import shlex
import subprocess
import sys

ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
from scripts import program_launch as l, edge_owner


def remote(argv,data=None):
    r=subprocess.run([*l.SSH,'airo',shlex.join(argv)],input=data,capture_output=True,timeout=25)
    l.require(r.returncode==0,'Airo native administration failed: '+r.stderr.decode(errors='replace')[-500:])
    return r.stdout


def put(path,data,previous=None):
    r=subprocess.run([*l.SSH,'airo',shlex.join(['sudo','-n','sha256sum',path])],capture_output=True,timeout=15)
    sha=hashlib.sha256(data).hexdigest()
    if r.returncode==0:
        current=r.stdout.decode().split()[0]
        if current==sha:return
        l.require(previous is not None and current==hashlib.sha256(previous).hexdigest(),'Existing owner file differs: '+path)
        remote(['sudo','-n','cp','-p','--no-clobber',path,path+'.before-'+current[:12]])
    else:l.require(r.returncode==1,'Unable to inspect owner target')
    stage=path+'.omc-stage-'+sha[:12]
    remote(['sudo','-n','dd','of='+stage,'conv=excl','status=none'],data)
    remote(['sudo','-n','chmod','644',stage])
    l.require(remote(['sudo','-n','sha256sum',stage]).decode().split()[0]==sha,'Staged file mismatch')
    remote(['sudo','-n','mv','-T',stage,path])


def main():
    ap=argparse.ArgumentParser(description=__doc__);ap.add_argument('--apply',action='store_true');a=ap.parse_args()
    if not a.apply:
        print(json.dumps({'node':'airo','cpu_cores':0.5,'ram_plus_swap_bytes':edge_owner.CAP,
                          'reserve_bytes':4*l.GIB,'tasks':['sha256-stdin','gzip-stdin']}));return 0
    c=l.validate(l.load(l.DEFAULT));before=copy.deepcopy(c)
    machine=remote(['sha256sum','/etc/machine-id']).decode().split()[0]
    l.require(remote(['uname','-m']).strip()==b'aarch64','Edge architecture changed')
    l.require(remote(['hostname']).strip()==b'airobotics-edge','Edge host identity changed')
    p={'schema':'omc-edge-owner/1','enabled':True,'host_uid':'host:airo','user':'airobotics',
       'machine_id_sha256':machine,'reserve_bytes':4*l.GIB,'max_jobs':1,'ram_plus_swap_bytes':edge_owner.CAP,
       'commands':[['/usr/bin/sha256sum'],['/usr/bin/gzip','-c']],
       'scope':'OMC-owned data utilities only; resident KG/network/camera services excluded'}
    raw=json.dumps(p,sort_keys=True).encode()+b'\n'
    remote(['sudo','-n','install','-d','-o','root','-g','root','-m','755','/etc/omc'])
    remote(['sudo','-n','install','-d','-o','root','-g','root','-m','755','/var/lib/omc-edge'])
    remote(['sudo','-n','touch','/var/lib/omc-edge/worker.lock'])
    remote(['sudo','-n','chown','airobotics:airobotics','/var/lib/omc-edge/worker.lock'])
    remote(['sudo','-n','chmod','600','/var/lib/omc-edge/worker.lock'])
    put('/etc/omc/edge-airo.json',raw)
    for name in ('omcedge.slice','omcedge-memory.service'):
        data=(ROOT/'deploy'/name).read_bytes()
        previous=data.split(b'\n[Install]')[0].rstrip(b'\n')+b'\n' if name=='omcedge-memory.service' else None
        put('/etc/systemd/system/'+name,data,previous)
    remote(['sudo','-n','systemctl','daemon-reload'])
    remote(['sudo','-n','systemctl','enable','--now','omcedge-memory.service'])
    n=c['nodes']['airo'];n.update(adapter='systemd-edge',ssh=['airo'],policy='/etc/omc/edge-airo.json',
        policy_sha256=hashlib.sha256(raw).hexdigest(),max_job_bytes=edge_owner.CAP,reserve_bytes=4*l.GIB)
    observed=edge_owner.observation(n)
    for task,argv in [('sha256-stdin',['/usr/bin/sha256sum']),('gzip-stdin',['/usr/bin/gzip','-c'])]:
        executable=remote(['sha256sum',argv[0]]).decode().split()[0]
        c['programs'][task]['profiles']['airo']={'argv':argv,'cwd':'/','executable_sha256':executable}
    l.validate(c)
    with l.DEFAULT.with_suffix('.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX);l.require(l.load(l.DEFAULT)==before,'Catalog changed during enrollment')
        backup=l.DEFAULT.with_name('catalog.before-edge-'+l.digest(before)[:12]+'.json')
        if not backup.exists():l.atomic(backup,before)
        l.atomic(l.DEFAULT,c)
    print(json.dumps({'status':'ENROLLED','node':'airo','kernel_limits':observed['kernel_limits']}));return 0


if __name__=='__main__':raise SystemExit(main())
