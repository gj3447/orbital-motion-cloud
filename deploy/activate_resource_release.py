#!/usr/bin/env python3
"""Activate a published linked OMC release for resource commands using the original private ledgers."""
import argparse
import fcntl
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from scripts.memory_tier import atomic
from scripts.resource_state import location


def command(*args):
    return subprocess.check_output(args,text=True,timeout=30).strip()


def check(test,msg):
    if not test:
        raise ValueError(msg)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--apply',action='store_true')
    args=parser.parse_args()
    backups=Path.home()/'.local/state/omc'
    if args.apply:
        backups.mkdir(parents=True,exist_ok=True,mode=0o700)
        with (backups/'resource-release.lock').open('a') as lock:
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
            return activate(args,backups)
    return activate(args,backups)


def activate(args,backups):
    common=Path(command('git','-C',str(ROOT),'rev-parse','--path-format=absolute','--git-common-dir'))
    primary=common.parent
    check(common.name=='.git' and primary!=ROOT and primary.parent==ROOT.parent,'Expected sibling linked release')
    pin=command('git','-C',str(ROOT),'rev-parse','HEAD')
    check(not command('git','-C',str(ROOT),'status','--porcelain'),'Release has local changes')
    subprocess.run(['git','-C',str(ROOT),'merge-base','--is-ancestor',pin,'origin/main'],check=True)
    state=primary/'.local';info=state.lstat()
    binding={'schema':'omc-resource-state/1','root':str(state),'identity':[info.st_dev,info.st_ino]}
    registration=ROOT/'.local/resource-state.json'
    launcher=Path.home()/'.local/bin/omc'
    units=Path.home()/'.config/systemd/user'
    unit=units/'omc-ops-controller.service';timer=units/'omc-ops-controller.timer'
    files=(launcher,unit,timer)
    marker='# Managed by orbital_motion_cloud/deploy/configure_ops_stack.py'
    for path in files:
        check(not path.is_symlink() and path.is_file() and marker in path.read_text(),'Unrecognized installed file: '+str(path))
    config=state/'ops/config.json'
    check(config.is_file() and (state/'launch/catalog.json').is_file(),'Prior resource ledgers missing')
    service='omc-ops-controller.service'
    print(json.dumps({'release':pin,'resource_state':str(state),'apply':args.apply}),flush=True)
    if not args.apply:return
    registration.parent.mkdir(exist_ok=True,mode=0o700)
    if registration.exists():
        check(json.loads(registration.read_bytes())==binding,'Release already has a different owner')
    else:atomic(registration,(json.dumps(binding)+'\n').encode())
    check(location(ROOT)==state,'Unverified state owner')
    cli=[sys.executable,'-B',str(ROOT/'cli.py')]
    check(json.loads(command(*cli,'launch','check'))['status']=='VALID','Launch catalog unavailable')
    status=json.loads(command(*cli,'ops','inspect','--config',str(config)))
    for k in ('memory_work','kv_work'):
        if status.get(k):
            check(status[k].get('configured') is True and status[k].get('active_requests')==[],
                  'Drain or reconcile active '+k+' before switching')
    check(status['memory_feedback'].get('pending_intent') is not True,'Memory intent outstanding')
    # A damaged feedback file stays held. It is never replaced during an upgrade.
    was_active=command('systemctl','--user','show',service,'-p','ActiveState','--value')
    check(was_active in ('active','failed','inactive'),'Controller transition in progress')
    pointer=backups/'resource-source'
    check(not os.path.lexists(pointer) or pointer.is_symlink(), 'Unrecognized resource source pointer')
    backup=Path(tempfile.mkdtemp(prefix='resource-release-'+pin[:12]+'-',dir=backups))
    if pointer.is_symlink():
        (backup/'previous-resource-source').symlink_to(pointer.readlink(),target_is_directory=True)
    prepared=backup/'next-resource-source'
    prepared.symlink_to(ROOT,target_is_directory=True)
    for path in files:shutil.copy2(path,backup/path.name)
    env=shlex.quote(str(Path.home()/'.config/omc/agent-temp.sh'))
    text='#!/bin/sh\n'+marker+'\n[ ! -r '+env+' ] || . '+env+' || exit 75\ncase "${1-}" in\n'
    text+='  rebalance) if [ "${2-}" = disk ]; then exec '+shlex.join(cli)+' "$@"; fi\n'
    text+='    exec '+shlex.join([sys.executable,str(primary/'cli.py')])+' "$@" ;;\n'
    text+='  run|launch|ops|nodes|rollout|trinity) exec '+shlex.join(cli)+' "$@" ;;\n'
    text+='  *) exec '+shlex.join([sys.executable,str(primary/'cli.py')])+' "$@" ;;\nesac\n'
    from deploy.configure_ops_stack import configure_work_controller
    try:
        configure_work_controller(configuration=config)
        atomic(launcher,text.encode());launcher.chmod(0o755)
        subprocess.run(['systemctl','--user','restart',service],check=True,timeout=40)
        check(command('systemctl','--user','is-active',service)=='active','Resource service failed to start')
        check(json.loads(command(str(launcher),'launch','check'))['status']=='VALID','Installed CLI check failed')
        # Native consumers import the same verified source and original ledgers as the CLI.
        os.replace(prepared,pointer)
    except BaseException:
        for path in files:
            original=backup/path.name
            atomic(path,original.read_bytes());path.chmod(original.stat().st_mode & 0o777)
        subprocess.run(['systemctl','--user','daemon-reload'],check=True)
        subprocess.run(['systemctl','--user','restart' if was_active=='active' else 'stop',service],check=True)
        raise
    print(json.dumps({'status':'ACTIVE','release':pin,'source':str(pointer),'rollback_files':str(backup)}))


if __name__=='__main__':main()
