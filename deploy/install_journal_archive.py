"""Install the reviewed journal spill path for one local resource controller."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

from journal_archive_cycle import read_policy

ROOT=Path(__file__).resolve().parents[1]
NAMES=('journal_archive_cycle.py','journal_archive_owner.py','pool_placement_evidence.py','native_release_archive.py','guest_backup.py')
UNIT='omc-journal-archive'
MARK='# Managed by OMC install_journal_archive.py'


def install(policy,apply):
    configuration=read_policy(policy)
    files={n:(ROOT/'deploy'/n).read_bytes() for n in NAMES}
    digest=hashlib.sha256(b''.join(hashlib.sha256(files[n]).digest() for n in NAMES)).hexdigest()
    directory=Path.home()/'.local/lib/omc/journal-archive'/digest
    if not apply:return {'status':'PLAN','release':digest,'timer':UNIT+'.timer'}
    for n in NAMES:
        committed=subprocess.check_output(['git','-C',str(ROOT),'show','HEAD:deploy/'+n])
        if committed!=files[n]:raise ValueError('Uncommitted archive worker')
    subprocess.run(['git','-C',str(ROOT),'merge-base','--is-ancestor','HEAD','origin/main'],check=True)
    directory.mkdir(parents=True,exist_ok=True,mode=0o700)
    for n,data in files.items():
        path=directory/n
        if not path.exists():
            fd=os.open(path,os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o500)
            with os.fdopen(fd,'wb') as f:f.write(data);f.flush();os.fsync(f.fileno())
        if path.is_symlink() or path.read_bytes()!=data:raise ValueError('Immutable archive worker changed')
    units=Path.home()/'.config/systemd/user'
    def quoted(arg):
        if any(ch in str(arg) for ch in '%$\n\r"\\'):raise ValueError('Unsupported systemd path')
        return '"'+str(arg)+'"'
    launch=' '.join(quoted(a) for a in [sys.executable,'-IB',directory/NAMES[0],'--policy',policy,'--apply'])
    definitions={'service':f'[Unit]\nDescription=Archive closed guest journals after verified pool pressure\n\n[Service]\nType=oneshot\nExecStart={launch}\nTimeoutStartSec=30min\nMemoryMax=160M\nTasksMax=48\nCPUQuota=50%\nNice=10\nUMask=0077\n',
                 'timer':f'[Unit]\nDescription=Check secondary pool recovery and archived journal inventory\n\n[Timer]\nOnStartupSec=2min\nOnUnitInactiveSec=2min\nAccuracySec=15s\nUnit={UNIT}.service\n\n[Install]\nWantedBy=timers.target\n'}
    definitions={UNIT+'.'+ext:body for ext,body in definitions.items()}
    release_policy=policy.with_name('releases.json')
    if release_policy.exists():
        native='omc-inactive-cli-releases'
        argv=' '.join(quoted(a) for a in [sys.executable,'-EsB',directory/'native_release_archive.py','--policy',release_policy,'--apply'])
        definitions[native+'.service']=f'[Unit]\nDescription=Delegate verified inactive release recovery to its native owner\n\n[Service]\nType=oneshot\nExecStart={argv}\nTimeoutStartSec=45min\nTasksMax=96\nUMask=0077\n'
        definitions[native+'.timer']=f'[Unit]\nDescription=Check installed CLI release growth under storage pressure\n\n[Timer]\nOnStartupSec=5min\nOnUnitInactiveSec=30min\nAccuracySec=30s\n\n[Install]\nWantedBy=timers.target\n'
    for name,body in definitions.items():
        path=units/name
        if path.is_symlink() or path.exists() and not path.read_text().startswith(MARK+'\n'):
            raise ValueError('Unrecognized installed unit')
        with tempfile.NamedTemporaryFile(dir=units,delete=False) as f:
            f.write((MARK+'\n'+body).encode());f.flush();os.fsync(f.fileno())
        os.replace(f.name,path)
    subprocess.run(['systemctl','--user','daemon-reload'],check=True)
    subprocess.run(['systemctl','--user','enable','--now',UNIT+'.timer'],check=True)
    if release_policy.exists():subprocess.run(['systemctl','--user','enable','--now',native+'.timer'],check=True)
    subprocess.run([configuration['omc'],'launch','pool-journal-owner','--pool-uuid',configuration['pool_uuid'],
                    '--policy',str(policy),'--apply'],check=True)
    return {'status':'INSTALLED','release':digest,'timer':UNIT+'.timer'}


if __name__=='__main__':
    ap=argparse.ArgumentParser(description=__doc__);ap.add_argument('--policy',required=True,type=Path)
    ap.add_argument('--apply',action='store_true');args=ap.parse_args()
    print(json.dumps(install(args.policy,args.apply)))
