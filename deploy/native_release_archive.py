"""Delegate inactive CLI release relocation to the registered native owner under real pressure."""
import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import time

if __package__:
    from .journal_archive_cycle import need, write, guest_backup
else:
    from journal_archive_cycle import need, write, guest_backup

FILES=('storage_runtime_releases.py','storage_closed_tree.py','storage_relocation.py','storage_tier.py','storage_guard.py')


def source_pin(root):
    return hashlib.sha256(b''.join(hashlib.sha256((root/'scripts'/n).read_bytes()).digest() for n in FILES)).hexdigest()


def select(config):
    root=Path(config['checkout'])
    need(root.is_absolute() and root.resolve()==root and source_pin(root)==config['source_sha256'],'Native release owner changed')
    result=subprocess.run([sys.executable,'-B','scripts/storage_runtime_releases.py'],cwd=root,
                          capture_output=True,text=True,timeout=240,check=True)
    paths=json.loads(result.stdout)['selected']
    need(isinstance(paths,list) and len(paths)<=128,'Discovery exceeded the native job bound')
    selected=[]
    for name in sorted(paths):
        path=Path(name);st=path.lstat()
        need(path.is_absolute() and path.resolve()==path and st.st_uid==os.getuid() and
             (stat.S_ISREG(st.st_mode) or stat.S_ISDIR(st.st_mode)),'Changed native selection')
        selected.append([name,st.st_dev,st.st_ino,st.st_mtime_ns,st.st_ctime_ns])
    return selected


def completed(state,config):
    """Use each immutable owner's transaction and registry entry after a lost reply."""
    registry=json.loads(Path(config['tier_config']).read_bytes())
    need(state.get('selected') and registry['owner_checkout']==config['checkout'],'Missing selection or registry owner')
    entries={e['id']:e for e in registry['datasets']}
    for name,*_ in state['selected']:
        path=Path(name)
        kind='claude' if path.parent==Path.home()/'.local/share/claude/versions' else 'codex'
        entry=entries.get('storage:dev01:cli-'+kind+'-'+path.name)
        if not path.is_symlink() or not entry:return False
        journal_path=Path(entry['relocation_journal'])
        if journal_path.resolve()!=journal_path or journal_path.stat().st_size>65536:return False
        proof=json.loads(journal_path.read_bytes())
        if (proof.get('phase')!='COMPLETE' or not proof.get('original_retired') or proof.get('source')!=str(path)
                or Path(proof['destination'])!=path.resolve(strict=True)
                or not proof.get('snapshot_id') or not proof.get('full_archive_restore_verified_at')):return False
    return True


def cycle(config,path,*,apply=False):
    root=Path(config['checkout'])
    need(source_pin(root)==config['source_sha256'],'Native release owner changed')
    state=json.loads(path.read_bytes()) if path.exists() else {}
    if state.get('phase')=='INTENT':
        if completed(state,config):
            if apply:
                state.update(phase='COMPLETE',completed_at=time.time());write(path,state)
            return {'status':'RECONCILED_COMPLETE'}
        return {'status':'RECONCILE_EXISTING_NATIVE_OPERATION','label':state['label']}
    view=json.loads(subprocess.check_output([config['omc'],'launch','pool-status'],timeout=30))
    pool=view['pools'][config['pool_uuid']]
    if pool.get('reason')!='POOL_DISK_HEADROOM' or not pool.get('reclaim_to_ceiling_bytes'):
        return {'status':'NO_DATA_PRESSURE'}
    selected=select(config)
    if not selected:return {'status':'NO_INACTIVE_RELEASES'}
    guard=guest_backup.probe('proxmox',*guest_backup.CT307)
    if guard['status']!='CLEAR':return {'status':guard['status'],'eligible':len(selected),'guest_guard':guard}
    # Admission, retained space, RAM and serialization still belong to proxmox-scratch.
    jobs=json.loads(subprocess.check_output([config['scratch'],'jobs','--for-label','omc-release-archive',
                                             '--ram-bytes',str(1024**3)],cwd=root,timeout=35))
    if jobs.get('submission',{}).get('can_attempt_admission') is not True or jobs.get('resource_headroom',{}).get('blockers') or not jobs.get('available'):
        return {'status':'WAIT_NATIVE_ADMISSION','eligible':len(selected)}
    if not apply:return {'status':'READY','eligible':len(selected)}
    label='omc-release-archive-'+hashlib.sha256(json.dumps(selected).encode()).hexdigest()[:20]
    state={'phase':'INTENT','label':label,'selected':selected,'at':time.time()}
    write(path,state)
    call=subprocess.run([config['scratch'],'run',label,'--timeout','1800','--max-bytes',str(8*1024**3),'--ram-bytes',str(1024**3),
                         '--',sys.executable,'-B','scripts/storage_runtime_releases.py','--run'],
                        cwd=root,capture_output=True,text=True,timeout=2400)
    if completed(state,config):
        state.update(phase='COMPLETE',completed_at=time.time(),returncode=call.returncode)
    else:
        state.update(returncode=call.returncode)
    write(path,state)
    return {'status':state['phase'],'eligible':len(selected),'label':label}


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--policy',type=Path,required=True);p.add_argument('--apply',action='store_true')
    a=p.parse_args();st=a.policy.lstat()
    need(a.policy.resolve()==a.policy and stat.S_ISREG(st.st_mode) and st.st_uid==os.getuid() and not st.st_mode&0o077
         and st.st_size<16*1024,'Private native release policy required')
    config=json.loads(a.policy.read_bytes());need(config['schema']=='omc-native-release-archive/1','Invalid release policy')
    need(Path(config['tier_config'])==Path.home()/'.config/storage-tier/config.json','Expected the native tier registry')
    with a.policy.with_name('release.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        print(json.dumps(cycle(config,a.policy.with_name('release-state.json'),apply=a.apply)))


if __name__=='__main__':main()
