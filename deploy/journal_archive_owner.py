"""Native endpoints for copying closed systemd journals. Invoked only by the pressure controller."""
import contextlib
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile
import time

MIB = 1024**2
NAME = re.compile(r'(?:system|user-[0-9]+)@[0-9a-f]{32}-[0-9a-f]{16}-[0-9a-f]{16}\.journal\Z')
MAX_FILE = 256*MIB


class UnsealedJournal(ValueError):
    pass


def need(ok, why):
    if not ok:
        raise ValueError(why)


def owner(request):
    machine = Path('/etc/machine-id').read_text().strip()
    need(re.fullmatch('[0-9a-f]{32}',machine) and machine==request['machine'], 'Source machine changed')
    root = Path('/var/log/journal')/machine
    actual=subprocess.check_output(['findmnt','-n','-o','SOURCE','--mountpoint','/'],text=True,timeout=8).strip()
    need(actual==request['root_source'] and os.statvfs('/').f_fsid==request['root_fsid'],'Source root filesystem changed')
    need(root.resolve()==root and root.is_dir() and root.stat().st_dev==os.stat('/').st_dev
         and root.stat().st_uid==0 and not root.stat().st_mode & 0o022, 'Journal is not on the registered guest root')
    return root


def identity(info):
    return [info.st_dev,info.st_ino,info.st_size,info.st_mtime_ns,info.st_ctime_ns]


def archived(info, age):
    return (stat.S_ISREG(info.st_mode) and info.st_uid==0 and not info.st_mode & 0o022 and info.st_nlink==1
            and 0<info.st_size<=MAX_FILE and info.st_mtime<=time.time()-age)


def inventory(request):
    root=owner(request)
    found=[]
    for file in root.iterdir():
        if NAME.fullmatch(file.name):
            st=file.lstat()
            if archived(st,request['age']):
                found.append({'name':file.name,'id':identity(st),'allocated':st.st_blocks*512})
    return sorted(found,key=lambda row:(row['id'][3],row['name']))


@contextlib.contextmanager
def opened(request):
    root=owner(request); row=request['file']; name=row['name']
    need(NAME.fullmatch(name),'Invalid rotated journal name')
    path=root/name
    fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    with os.fdopen(fd,'rb') as stream:
        info=os.fstat(fd)
        need(identity(info)==row['id'] and archived(info,request['age']), 'Journal changed before opening')
        raw=subprocess.check_output(['journalctl','--no-pager','--header','--file=/proc/self/fd/'+str(fd)],
                                    pass_fds=(fd,),env={**os.environ,'LC_ALL':'C'},text=True,timeout=15)
        fields=dict(line.strip().split(': ',1) for line in raw.splitlines() if ': ' in line.strip())
        if fields.get('State')!='ARCHIVED' or fields.get('Machine ID')!=request['machine']:
            raise UnsealedJournal('Journal writer has not sealed this local segment')
        yield path,stream
        # All source checks before retirement are inside the same open descriptor.


def stream_digest(stream, sink=None):
    digest=hashlib.sha256()
    while block:=stream.read(MIB):
        digest.update(block)
        if sink is not None:sink.write(block)
    return digest.hexdigest()


def source(request,action):
    if action=='inventory':return inventory(request)
    if action=='stat':
        root=owner(request);name=request['file']['name'];need(NAME.fullmatch(name),'Unexpected source name')
        try:info=(root/name).lstat()
        except FileNotFoundError:return {'status':'ABSENT'}
        return {'status':'MATCH' if identity(info)==request['file']['id'] else 'CHANGED'}
    with opened(request) as (path,stream):
        if action=='verify':
            checked=subprocess.run(['journalctl','--no-pager','--verify','--file=/proc/self/fd/'+str(stream.fileno())],
                                   pass_fds=(stream.fileno(),),stdout=subprocess.DEVNULL,stderr=subprocess.PIPE,timeout=120)
            return {'status':'VERIFIED' if checked.returncode==0 else 'JOURNAL_INTEGRITY_FAILED'}
        digest=stream_digest(stream,sys.stdout.buffer if action=='stream' else None)
        need(identity(os.fstat(stream.fileno()))==request['file']['id']
             and identity(path.lstat())==request['file']['id'], 'Source changed during read')
        if action=='stream':return None
        need(action=='retire' and digest==request['sha256'],'Verified archive or source digest differs')
        path.unlink()
        sync_dir(path.parent)
        return {'status':'RETIRED','sha256':digest,'allocated':request['file']['allocated']}


def sync_dir(path):
    fd=os.open(path,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
    try:os.fsync(fd)
    finally:os.close(fd)


def directories(request, *, inspect_only=False):
    need(re.fullmatch('[0-9a-f]{32}',request['machine']) and (inspect_only or NAME.fullmatch(request['file']['name'])),'Invalid archive identity')
    result=[]
    devices=set()
    exports=[Path(line.split()[0]).resolve() for line in subprocess.check_output(['exportfs','-s'],text=True,timeout=8).splitlines() if line.strip()]
    for item in request['stores']:
        mount=Path(item['mount'])
        need(mount.is_absolute() and mount.resolve()==mount and os.path.ismount(mount),'Archive storage absent')
        volume=subprocess.check_output(['findmnt','-n','-o','UUID','--mountpoint',str(mount)],text=True,timeout=10).strip()
        need(volume==item['uuid'] and volume, 'Archive volume identity changed')
        fs=os.statvfs(mount)
        devices.add(mount.stat().st_dev)
        if not inspect_only:
            need(fs.f_bavail*fs.f_frsize >= request['reserve']+request['file']['id'][2], 'Archive reserve exhausted')
        root=mount/'omc-private-journal-archive'
        need(not any(root.is_relative_to(export) or export.is_relative_to(root) for export in exports),
             'Journal archive must remain outside NFS exports')
        for path in (root,root/request['machine']):
            if inspect_only and not os.path.lexists(path):continue
            if not inspect_only:
                try:
                    path.mkdir(mode=0o700)
                    sync_dir(path.parent)
                except FileExistsError:pass
            st=path.lstat()
            need(stat.S_ISDIR(st.st_mode) and path.resolve()==path and st.st_uid==0 and not st.st_mode&0o077
                 and st.st_dev==mount.stat().st_dev,'Archive directory is not private on the selected disk')
        result.append(root/request['machine'])
    need(len(result)==2 and len(devices)==2 and
         request['stores'][0]['uuid']!=request['stores'][1]['uuid'],'Two independent archive filesystems required')
    return result


def destination_capacity(request):
    """Measure identity, reserve and per-machine quota without creating an archive directory."""
    stores=[]
    for item,directory in zip(request['stores'],directories(request,inspect_only=True)):
        fs=os.statvfs(item['mount'])
        total=0
        if directory.exists():
            for child in directory.iterdir():
                if NAME.fullmatch(child.name):
                    st=child.lstat()
                    need(stat.S_ISREG(st.st_mode),'Unexpected archive entry')
                    total+=st.st_size
        stores.append({'volume':item['uuid'],'free_after_reserve_bytes':max(0,fs.f_bavail*fs.f_frsize-request['reserve']),
                       'quota_remaining_bytes':max(0,request['archive_cap']-total)})
    return {'status':'TWO_DESTINATIONS_OBSERVED','stores':stores}


def check_copy(path,size):
    with os.fdopen(os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK),'rb') as stream:
        st=os.fstat(stream.fileno())
        need(stat.S_ISREG(st.st_mode) and st.st_uid==0 and not st.st_mode & 0o077 and st.st_size==size,
             'Stored journal differs in type, access or size')
        digest=stream_digest(stream)
        need(identity(os.fstat(stream.fileno()))==identity(st),'Copy changed during verification')
        return digest


def store(request):
    dirs=directories(request);size=request['file']['id'][2];name=request['file']['name']
    need(type(size) is int and 0<size<=MAX_FILE,'Invalid archive size')
    rate=request['rate']
    need(type(rate) is int and MIB<=rate<=64*MIB,'Invalid transfer limit')
    with contextlib.ExitStack() as stack:
        for directory in sorted(dirs):
            lock=stack.enter_context((directory/'.archive.lock').open('a'))
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        targets=[d/name for d in dirs]; pending=[]
        for target in targets:
            total=0
            for child in target.parent.iterdir():
                st=child.lstat()
                if re.fullmatch(r'\.pending-[a-z0-9_]{8}\.journal',child.name):
                    need(stat.S_ISREG(st.st_mode) and st.st_uid==0 and not st.st_mode&0o077,'Unrecognized pending file')
                    child.unlink()
                elif NAME.fullmatch(child.name):
                    need(stat.S_ISREG(st.st_mode),'Unexpected archive entry')
                    total+=st.st_size
            need(total+(0 if target.exists() else size)<=request['archive_cap'],'Journal archive quota reached')
            if os.path.lexists(target):continue
            fd,tmp=tempfile.mkstemp(dir=target.parent,prefix='.pending-',suffix='.journal')
            stack.callback(Path(tmp).unlink,missing_ok=True)
            pending.append((target,Path(tmp),stack.enter_context(os.fdopen(fd,'wb'))))
        total=0;started=time.monotonic();digest=hashlib.sha256()
        while block:=sys.stdin.buffer.read(MIB):
            total+=len(block);need(total<=size,'Source exceeded declared size')
            digest.update(block)
            for _,_,file in pending:file.write(block)
            time.sleep(max(0,total/rate-(time.monotonic()-started)))
        need(total==size,'Incomplete journal transfer')
        for _,_,file in pending:file.flush();os.fsync(file.fileno())
        by_target={target:tmp for target,tmp,_ in pending}
        for target in targets:
            need(check_copy(by_target.get(target,target),size)==digest.hexdigest(),'Archive readback differs')
        checked=subprocess.run(['journalctl','--no-pager','--verify','--file='+str(by_target.get(targets[0],targets[0]))],
                               stdout=subprocess.DEVNULL,stderr=subprocess.PIPE,timeout=120)
        need(checked.returncode==0,'Archive reader could not verify the copied segment')
        for target,tmp,_ in pending:os.link(tmp,target)
        for d in dirs:sync_dir(d)
        return {'status':'TWO_COPIES_VERIFIED','sha256':digest.hexdigest(),'bytes':total,
                'volumes':[item['uuid'] for item in request['stores']]}


def readback(request):
    size=request['file']['id'][2]
    dirs=directories(request)
    for d in dirs:
        need(check_copy(d/request['file']['name'],size)==request['sha256'],'Stored archive no longer verifies')
    return {'status':'VERIFIED','sha256':request['sha256']}


def main():
    os.umask(0o077)
    need(os.geteuid()==0,'Native journal owner required')
    action,request=sys.argv[1],json.loads(sys.argv[2])
    need(action in ('capacity','store','readback','inventory','stat','verify','stream','retire'),'Unknown archive action')
    try:
        value=destination_capacity(request) if action=='capacity' else store(request) if action=='store' else readback(request) if action=='readback' else source(request,action)
    except UnsealedJournal:
        if action!='verify':raise
        value={'status':'SOURCE_NOT_SEALED'}
    if value is not None:print(json.dumps(value))


if __name__=='__main__':main()
