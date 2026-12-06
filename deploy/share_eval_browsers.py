"""Share byte-identical immutable browser distributions between two caches of one idle HOH owner."""
import argparse
from contextlib import ExitStack
import ctypes
import fcntl
import hashlib
import json
import os
from pathlib import Path
import pwd
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time

NAMES = re.compile(r'(?:chromium(?:_headless_shell)?|ffmpeg)-[0-9]{1,6}\Z')


def check(ok, message):
    if not ok: raise ValueError(message)


def inventory(root, exact_modes=False):
    # The canonical copy strips write bits. Executability and every content byte must match.
    sha=hashlib.sha256()
    size=count=0
    for dirpath,dirs,files in os.walk(root,followlinks=False):
        dirs.sort()
        for name in sorted([*dirs,*files]):
            path=Path(dirpath)/name
            st=path.lstat()
            check(st.st_dev==root.stat().st_dev and not st.st_mode & 0o7000 and
                  not os.listxattr(path,follow_symlinks=False), 'Special attributes or mount in browser')
            regular=stat.S_ISREG(st.st_mode)
            check(regular or stat.S_ISDIR(st.st_mode),'Special file in browser')
            permissions=stat.S_IMODE(st.st_mode) if exact_modes else bool(st.st_mode&0o111)
            row=[str(path.relative_to(root)),regular,permissions]
            if regular:
                size+=st.st_size; count+=1
                check(size<=1024**3 and count<=10000,'Browser distribution bound')
                with path.open('rb') as stream: row.append(hashlib.file_digest(stream,'sha256').hexdigest())
            sha.update(json.dumps(row).encode()+b'\n')
    check(count>0 and (root/'INSTALLATION_COMPLETE').is_file(),'Incomplete browser installation')
    return sha.hexdigest(),size


def publish(path, obj):
    fd,temp=tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd,'w') as stream:
            json.dump(obj,stream,sort_keys=True);stream.flush();os.fsync(stream.fileno())
        os.replace(temp,path)
        directory=os.open(path.parent,os.O_DIRECTORY)
        try:os.fsync(directory)
        finally:os.close(directory)
    finally:Path(temp).unlink(missing_ok=True)


def switch(path, target, parked):
    if path.is_symlink():
        check(path.readlink()==target,'Cache redirect changed')
        return
    if not parked.is_symlink(): parked.symlink_to(target,target_is_directory=True)
    check(parked.readlink()==target, 'Foreign staged link')
    rename=ctypes.CDLL(None,use_errno=True).renameat2
    if rename(-100,os.fsencode(parked),-100,os.fsencode(path),2):
        raise OSError(ctypes.get_errno(),'Browser directory exchange failed')
    directory=os.open(path.parent,os.O_DIRECTORY)
    try:os.fsync(directory)
    finally:os.close(directory)


def no_readers(roots, uid):
    roots=tuple(map(str,roots))
    def inside(path):
        path=path.removesuffix(' (deleted)')
        return any(path==r or path.startswith(r+'/') for r in roots)
    for proc in Path('/proc').iterdir():
        try:
            if not proc.name.isdigit() or proc.stat().st_uid!=uid:continue
            for link in [proc/'exe',proc/'cwd',*(proc/'fd').iterdir()]:
                try: check(not inside(os.readlink(link)), 'Browser still open')
                except FileNotFoundError:pass
            for line in (proc/'maps').read_text().splitlines():
                fields=line.split(None,5)
                check(len(fields)<6 or not inside(fields[5]), 'Browser mapping still active')
        except (FileNotFoundError,ProcessLookupError):pass


def share(caches, store, name, account, apply, headroom):
    check(NAMES.fullmatch(name),'Unexpected browser distribution')
    paths=[c/name for c in caches]
    for p in paths:
        check(p.is_dir() and (not p.is_symlink() or p.resolve().is_relative_to(store)), 'Unregistered browser path')
    digest,size=inventory(paths[0])
    if inventory(paths[1])!=(digest,size):return {'name':name,'status':'DIFFERENT'}
    if not any(p.is_symlink() for p in paths) and inventory(paths[0],True)!=inventory(paths[1],True):
        return {'name':name,'status':'PERMISSIONS_DIFFER'}
    version=store/digest
    target=version/name
    if not apply:return {'name':name,'status':'MATCH','sha256':digest,'bytes':size}
    version.mkdir(exist_ok=True,mode=0o755)
    check(version.resolve()==version and version.stat().st_uid==0 and not version.stat().st_mode&0o022,
          'Canonical parent binding differs')
    if not target.exists():
        if size>headroom:return {'name':name,'status':'INSUFFICIENT_TRANSITION_HEADROOM','bytes':size}
        check(shutil.disk_usage(store).free>=size+20*1024**3,'Insufficient workspace reserve')
        tmp=Path(tempfile.mkdtemp(dir=version))
        try:
            candidate=tmp/name
            shutil.copytree(paths[0],candidate,copy_function=shutil.copyfile,symlinks=True)
            for path in [candidate,*candidate.rglob('*')]:
                check(not path.is_symlink(), 'Unexpected copied link')
                orig=paths[0]/path.relative_to(candidate)
                mode=0o550 if path.is_dir() or orig.stat().st_mode & 0o111 else 0o440
                os.chown(path,0,account.pw_gid,follow_symlinks=False)
                path.chmod(mode)
            check(inventory(candidate)==(digest,size),'Canonical browser bytes differ')
            subprocess.run(['sync','-f',str(candidate)],check=True)
            candidate.rename(target)
        finally:shutil.rmtree(tmp)
    check(not target.is_symlink() and inventory(target)==(digest,size),'Canonical distribution differs')
    receipt=version/(name+'.receipt.json')
    if receipt.exists():
        r=json.loads(receipt.read_bytes())
        check(r['paths']==list(map(str,paths)) and r['sha256']==digest,'Browser receipt differs')
    else:
        check(not any(p.is_symlink() for p in paths),'Unknown prior redirect')
        r=None
    if r and r['status']=='SHARED' and all(p.is_symlink() and p.readlink()==target for p in paths):
        return {'name':name,'status':'SHARED','sha256':digest,'bytes':size}
    if r is None or r['status']=='SHARED':
        r={'status':'VERIFIED','sha256':digest,'paths':list(map(str,paths)),
           'inodes':[None if p.is_symlink() else p.stat().st_ino for p in paths],'bytes':size}
        publish(receipt,r)
    prev=[p.parent/('.omc-prev-'+digest) for p in paths]
    try:
        no_readers(paths,account.pw_uid)
        for p,q in zip(paths,prev):switch(p,target,q)
        no_readers(prev,account.pw_uid)
        # Both aliases and the normal executable lookup must work for the actual job account.
        for p in paths:
            check(p.resolve()==target,'Published cache differs')
            executable=next((f for f in p.rglob('*') if f.name in ('chrome','headless_shell','chrome-headless-shell','ffmpeg-linux')),None)
            check(executable is not None,'Distribution executable missing')
            subprocess.run(['setpriv','--reuid',str(account.pw_uid),'--regid',str(account.pw_gid),'--clear-groups',
                            '--no-new-privs','/usr/bin/test','-x',str(executable)],check=True)
        if r['status']=='VERIFIED':
            for i,q in enumerate(prev):
                if r['inodes'][i] is None:
                    check(not q.exists() and not q.is_symlink(), 'Unexpected parked distribution')
                    continue
                check(not q.is_symlink() and q.stat().st_ino==r['inodes'][i] and inventory(q)==(digest,size),
                      'Retained original differs')
            r['status']='RETIRING';publish(receipt,r)
    except BaseException:
        if r['status']=='VERIFIED':
            for p,q,ino in reversed(list(zip(paths,prev,r['inodes']))):
                if (ino is not None and p.is_symlink() and p.readlink()==target and
                    q.is_dir() and not q.is_symlink() and q.stat().st_ino==ino):
                    rename=ctypes.CDLL(None,use_errno=True).renameat2
                    if rename(-100,os.fsencode(p),-100,os.fsencode(q),2):
                        raise OSError(ctypes.get_errno(),'Original distribution rollback failed')
                    q.unlink()
        raise
    for i,q in enumerate(prev):
        if q.exists():
            check(not q.is_symlink() and q.stat().st_ino==r['inodes'][i] and q.stat().st_dev==target.stat().st_dev,
                  'Original browser identity changed')
            shutil.rmtree(q)
    r['status']='SHARED';publish(receipt,r)
    return {'name':name,'status':'SHARED','sha256':digest,'bytes':size}


def owner(request):
    root=Path('/var/lib/omc-hoh-worker')
    with ExitStack() as stack:
        locks=[stack.enter_context((root/name).open('a')) for name in ('owner.lock','stage.lock')]
        deadline=time.monotonic()+120
        while True:
            try:
                for lock in locks:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
                break
            except BlockingIOError:
                for lock in locks:fcntl.flock(lock,fcntl.LOCK_UN)
                check(time.monotonic()<deadline,'Owner storage is busy')
                time.sleep(2)
        raw=(root/'owner.json').read_bytes();p=json.loads(raw)
        check(hashlib.sha256(raw).hexdigest()==request['policy'] and p['enabled'] is True and
              p['host_uid']=='host:inspect-eval-01' and p['root']==str(root) and
              hashlib.sha256(Path(p['runner']).read_bytes()).hexdigest()==request['runner'] and
              hashlib.sha256(Path('/proc/self/exe').read_bytes()).hexdigest()==p['python_sha256'],
              'Evaluation owner changed')
        check(all(json.loads(f.read_bytes())['status'] in ('SUCCEEDED','FAILED','CANCELLED')
                  for f in (root/'runs').glob('*/run.json')),'Owner busy')
        cache=Path(p['cache_root'])
        check(cache==root/'workspace/cache' and cache.resolve()==cache,'Unexpected cache root')
        bundles=list((cache/'hoh-acceptance').glob('browser-*-axe-*/browsers'))
        if len(bundles)!=1 or not (bundles[0].parent/'complete.json').is_file():return []
        caches=[cache/'feedback-runtime/browsers',bundles[0]]
        if not all(c.is_dir() for c in caches):return []
        check(all(c.resolve()==c for c in caches),'Browser roots differ')
        store=root/'runtime/shared-browser-distributions'
        check(store.parent.resolve()==store.parent and store.parent.stat().st_uid==0 and
              not store.parent.stat().st_mode&0o022,'Untrusted runtime parent')
        if request['apply']:store.mkdir(exist_ok=True,mode=0o755)
        check(store.resolve()==store and (not store.exists() or (store.stat().st_uid==0 and not store.stat().st_mode&0o022)),
              'Untrusted shared cache')
        account=pwd.getpwnam(p['user'])
        if request['apply']:
            os.chown(store,0,account.pw_gid,follow_symlinks=False)
            store.chmod(0o750)
        names={f.name for f in caches[0].iterdir()} & {f.name for f in caches[1].iterdir()}
        import runpy
        native=runpy.run_path(p['runner'])
        out=[]
        for name in sorted(names,key=lambda n: (not n.startswith('ffmpeg-'),'headless_shell' not in n,n)):
            if not NAMES.fullmatch(name):continue
            headroom=p['max_retained_bytes']-native['retained_bytes'](p)
            out.append(share(caches,store,name,account,request['apply'],headroom))
        if request['apply'] and any(item['status']=='SHARED' for item in out):
            (root/'storage-accounting.json').unlink(missing_ok=True)
        return out


def execute(node,apply):
    from scripts import program_launch as launch
    check(node['uid']=='host:inspect-eval-01' and node['ssh']==['inspect-eval-01'] and
          node['authority']=='Dimension Walker','Private evaluation owner required')
    req={'policy':node['policy_sha256'],'runner':node['runner_sha256'],'apply':apply}
    argv=launch.remote(node,['sudo','-n','/usr/bin/python3','-I','-','--owner',json.dumps(req)])
    result=subprocess.run(argv,input=Path(__file__).read_bytes(),capture_output=True,timeout=240)
    check(result.returncode==0,'Browser sharing refused: '+result.stderr.decode(errors='replace')[-350:])
    return json.loads(result.stdout)


if __name__=='__main__':
    if sys.argv[1:2]==['--owner']:print(json.dumps(owner(json.loads(sys.argv[2]))))
    else:
        sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
        from scripts import program_launch as launch
        ap=argparse.ArgumentParser(description=__doc__);ap.add_argument('--catalog',type=Path,default=launch.DEFAULT)
        ap.add_argument('--apply',action='store_true');a=ap.parse_args()
        print(json.dumps(execute(launch.validate(launch.load(a.catalog))['nodes']['inspect-eval-01'],a.apply)))
