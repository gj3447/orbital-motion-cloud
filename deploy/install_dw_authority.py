#!/usr/bin/python3
"""Root-owned installation of the reviewed DW private execution profile.

Run only on the identity-checked dev-01, with source hashes pinned by the
controller. Creates its own accounts/files only. Existing keys are preserved.
"""
import hashlib
import fcntl
import json
import os
from pathlib import Path
import pwd
import shutil
import subprocess
import sys

SOURCE_NAMES = ('dw_protocol.py','dw_authority.py','dw_launcher.py','dw_worker.py','dw_seccomp.py')
OWNER = 'orbital-motion-cloud/dw-authority-v1'


def publication_lock(fn):
    def invoke(*args,**kwargs):
        require(os.geteuid()==0 and Path('/etc/hostname').read_text().strip()=='dev-01','Root on dev-01 required')
        Path('/etc/omc').mkdir(mode=0o755,parents=True,exist_ok=True)
        fd=os.open('/etc/omc/dw-authority.deploy.lock',os.O_RDWR|os.O_CREAT|os.O_NOFOLLOW,0o600)
        try:
            require(os.fstat(fd).st_uid==0 and os.fstat(fd).st_mode&0o077==0,'Publication lock ownership')
            fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
            return fn(*args,**kwargs)
        finally:os.close(fd)
    return invoke


def require(ok,message):
    if not ok:raise ValueError(message)


def command(argv, **kwargs):
    return subprocess.run(argv,check=True,capture_output=True,timeout=30,**kwargs).stdout


def account(name,home):
    try: entry=pwd.getpwnam(name)
    except KeyError:
        command(['/usr/sbin/useradd','--system','--user-group','--no-create-home','--home-dir',home,'--shell','/usr/sbin/nologin',name])
        entry=pwd.getpwnam(name)
    require(entry.pw_uid not in (0,1000) and entry.pw_dir==home and entry.pw_shell=='/usr/sbin/nologin','Existing account differs: '+name)
    require(command(['/usr/bin/id','-G',name]).decode().split()==[str(entry.pw_gid)],'Unexpected supplementary groups')
    return {'uid':entry.pw_uid,'gid':entry.pw_gid,'name':name}


def write(path,data,mode=0o644,previous=None):
    path=Path(path);path.parent.mkdir(parents=True,exist_ok=True,mode=0o755)
    require(not path.is_symlink(),'Symlink installation target')
    if path.exists():
        require(path.stat().st_uid==0 and (path.read_bytes()==data or previous is not None and hashlib.sha256(path.read_bytes()).hexdigest()==previous),
                'Unowned or concurrently changed file: '+str(path))
        if path.read_bytes()==data:return
    temp=path.with_name(path.name+'.install-next')
    fd=os.open(temp,os.O_CREAT|os.O_EXCL|os.O_WRONLY|os.O_NOFOLLOW,mode)
    try:
        with os.fdopen(fd,'wb') as stream:stream.write(data);stream.flush();os.fsync(stream.fileno())
        os.replace(temp,path);path.chmod(mode)
    finally:
        if temp.exists():temp.unlink()


@publication_lock
def install(source,pins):
    require(os.geteuid()==0 and Path('/etc/hostname').read_text().strip()=='dev-01','Root on dev-01 required')
    source=Path(source); payload={name:(source/'scripts'/name).read_bytes() for name in SOURCE_NAMES}
    require(all(hashlib.sha256(raw).hexdigest()==pins[name] for name,raw in payload.items()),'Reviewed source bytes changed')
    manifest_path=Path('/etc/omc/dw-authority-install.json')
    old=json.loads(manifest_path.read_bytes()) if manifest_path.exists() else None
    require(old is None or old.get('owner')==OWNER,'Existing installation owner')
    current_path=Path('/usr/local/lib/omc-dw/current')
    if old or current_path.is_symlink():
        # A source update is allowed only when no worker remains in flight.
        probe=command(['/usr/bin/python3','-I','-c',
            "import sys,json;sys.path.insert(0,'/usr/local/lib/omc-dw/current');from dw_protocol import call;v,f=call({'op':'status'});assert not any(x['state']=='RUNNING' for x in v['jobs']);print('QUIESCENT')"])
        require(probe.strip()==b'QUIESCENT','Authority must be quiescent')
    require(Path('/usr/bin/bwrap').exists() and Path('/usr/bin/bwrap').stat().st_uid==0,'Install distro-owned bubblewrap first')
    require(command(['/usr/bin/bwrap','--version']).decode().strip()=='bubblewrap 0.12.0','Pinned bubblewrap version')
    vault=account('omc-dw-vault','/var/lib/omc-dw-authority')
    workers={key:account('omc-dw-'+key,'/nonexistent') for key in ('a','b')}
    require(len({vault['uid'],*(w['uid'] for w in workers.values())})==3,'Account identities collide')
    state=Path('/var/lib/omc-dw-authority')
    if state.exists():
        require(not state.is_symlink() and state.stat().st_uid==vault['uid'],'Authority state ownership changed')
        require(old is not None or current_path.is_symlink() or not any(state.iterdir()),'Unowned authority state')
    else:state.mkdir(mode=0o700);os.chown(state,vault['uid'],vault['gid'])
    state.chmod(0o700)
    revision=hashlib.sha256(json.dumps(pins,sort_keys=True).encode()).hexdigest()
    version=Path('/usr/local/lib/omc-dw')/revision;version.mkdir(parents=True,exist_ok=True)
    for name,raw in payload.items():write(version/name,raw)
    current=version.parent/'current'
    if current.is_symlink():
        require(current.resolve()==(Path(old['version']) if old else version),'Existing runtime pointer changed')
    else:require(not current.exists(),'Unowned runtime pointer')
    config={'schema':'omc-dw-authority-policy/1','owner':OWNER,'admin_uid':1000,'authority_uid':vault['uid'],
            'workers':workers,'state':str(state),'socket':'/run/omc-dw-authority/control.sock','source_revision':revision,
            'bwrap_sha256':hashlib.sha256(Path('/usr/bin/bwrap').read_bytes()).hexdigest()}
    units={
      '/etc/systemd/system/omc-dw-authority.socket':b'[Unit]\nDescription=OMC DW capability socket\n\n[Socket]\nListenStream=/run/omc-dw-authority/control.sock\nSocketMode=0666\nDirectoryMode=0755\nRemoveOnStop=yes\n\n[Install]\nWantedBy=sockets.target\n',
      '/etc/systemd/system/omc-dw-authority.service':b'[Unit]\nDescription=OMC DW scoped signing authority\nRequires=omc-dw-authority.socket\nAfter=omc-dw-authority.socket\nStartLimitIntervalSec=60\nStartLimitBurst=3\n\n[Service]\nUser=omc-dw-vault\nGroup=omc-dw-vault\nExecStart=/usr/bin/python3 -I /usr/local/lib/omc-dw/current/dw_authority.py\nStateDirectory=omc-dw-authority\nStateDirectoryMode=0700\nUMask=0077\nNoNewPrivileges=yes\nProtectSystem=strict\nProtectHome=yes\nPrivateTmp=yes\nPrivateDevices=yes\nProtectKernelTunables=yes\nProtectKernelModules=yes\nProtectControlGroups=yes\nCapabilityBoundingSet=\nRestrictAddressFamilies=AF_UNIX\nMemoryMax=128M\nMemorySwapMax=0\nCPUQuota=25%\nTasksMax=24\nLimitNOFILE=128\nRestart=no\nTimeoutStopSec=10\n',
      '/usr/local/libexec/omc-dw-run':b'#!/bin/sh\nexec /usr/bin/python3 -I /usr/local/lib/omc-dw/current/dw_launcher.py "$@"\n',
      '/etc/sudoers.d/omc-dw-run':b'# Owner: orbital-motion-cloud/dw-authority-v1\nlagyeongjun ALL=(root) NOPASSWD: /usr/local/libexec/omc-dw-run *\n'
    }
    files={**units,'/etc/omc/dw-authority.json':json.dumps(config,sort_keys=True).encode()+b'\n'}
    if old:command(['/usr/bin/systemctl','stop','omc-dw-authority.service'])
    try:
        for path,data in files.items():write(path,data,0o755 if path.startswith('/usr/local/libexec/') else 0o440 if '/sudoers.d/' in path else 0o644,
                                           (old or {}).get('files',{}).get(path))
        link=current.with_name('current.next');require(not link.exists() and not link.is_symlink(),'Pending runtime pointer')
        link.symlink_to(version);os.replace(link,current)
        command(['/usr/sbin/visudo','-cf','/etc/sudoers.d/omc-dw-run'])
        command(['/usr/bin/systemctl','daemon-reload']);command(['/usr/bin/systemctl','enable','--now','omc-dw-authority.socket'])
        command(['/usr/bin/systemctl','start','omc-dw-authority.service'])
        public=command(['/usr/bin/python3','-I','-c',
            "import sys;sys.path.insert(0,'/usr/local/lib/omc-dw/current');from dw_protocol import call;v,f=call({'op':'status'});print(v['public_key'],end='')"])
        pub_path='/etc/omc/dw-authority.pub'
        # A code rollout may not silently rotate the existing authority identity.
        write(pub_path,public)
        files[pub_path]=public
        manifest={'owner':OWNER,'version':str(version),'source_pins':pins,'files':{k:hashlib.sha256(v).hexdigest() for k,v in files.items()}}
        write(manifest_path,json.dumps(manifest,sort_keys=True).encode()+b'\n',0o600,
              hashlib.sha256(manifest_path.read_bytes()).hexdigest() if old else None)
    except BaseException:
        # Preserve state and source versions; never delete a signing key on failure.
        raise
    return {'status':'INSTALLED','revision':revision,'authority_uid':vault['uid'],'workers':workers,
            'public_key_sha256':hashlib.sha256(public).hexdigest(),'key_contents_disclosed':False}


if __name__=='__main__':
    require(len(sys.argv)==3,'Use the controller-reviewed source root and pin JSON')
    print(json.dumps(install(sys.argv[1],json.loads(sys.argv[2]))))
