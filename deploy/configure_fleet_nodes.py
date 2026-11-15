#!/usr/bin/env python3
"""Update the existing fleet timer, preserving its reports and prior files."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from scripts.placement import atomic


def install():
    home=Path.home(); backups=ROOT/'.local/launch/fleet-deployment-backups'; backups.mkdir(parents=True,exist_ok=True)
    def replace(path,data,mode):
        if path.exists():
            old=path.read_bytes(); saved=backups/(path.name+'.'+hashlib.sha256(old).hexdigest()[:16])
            if not saved.exists(): saved.write_bytes(old); saved.chmod(0o600)
        path.parent.mkdir(parents=True,exist_ok=True)
        temporary=path.with_suffix(path.suffix+'.omc-writing'); temporary.write_bytes(data); temporary.chmod(mode); os.replace(temporary,path)
    config=home/'.config/omc/fleet-hosts.json'; value=json.loads(config.read_text())
    for h in value['hosts']:
        if h['name'] in {'jetson-table','dgx-office'}: h['ssh_via']='delltower'
    if not any(h['name']=='windows-metahumo' for h in value['hosts']):
        value['hosts'].append({'name':'windows-metahumo','ssh':'windows-metahumo','platform':'windows'})
    replace(config,json.dumps(value,indent=2).encode()+b'\n',0o600)
    import shlex
    wrapper='#!/bin/sh\ncd '+shlex.quote(str(ROOT))+' || exit 1\nexec /usr/bin/python3 -B -m scripts.fleet_memory "$@"\n'
    replace(home/'.local/bin/omc-fleet-memory',wrapper.encode(),0o755)
    for name in ('omc-fleet-memory.service','omc-fleet-memory.timer'):
        replace(home/'.config/systemd/user'/name,(ROOT/'deploy'/name).read_bytes(),0o644)
    subprocess.run(['systemctl','--user','daemon-reload'],check=True)
    subprocess.run(['systemctl','--user','enable','--now','omc-fleet-memory.timer'],check=True)
    subprocess.run(['systemctl','--user','start','--no-block','omc-fleet-memory.service'],check=True)
    print(json.dumps({'status':'INSTALLED','timer':'omc-fleet-memory.timer','interval_seconds':300,
                      'state':str(home/'.local/state/omc/nodes.json'),'backups':str(backups)}))


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--apply',action='store_true');a=p.parse_args()
    if a.apply: install()
    else: print('Plan: update existing fleet wrapper/config/timer, add nodes refresh; use --apply')
