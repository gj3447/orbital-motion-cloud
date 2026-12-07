"""Attribute native retained bytes and tier verified successful HOH checkouts to the enrolled cold disk."""
import argparse
from collections import Counter, defaultdict
from contextlib import ExitStack, contextmanager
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

OWNER = 'inspect-eval-01'
ROOT = Path('/var/lib/omc-hoh-worker')
COLD = Path('/srv/omc-hoh-cold')
LIMIT = 2 * 1024**3
RESERVE = 4 * 1024**3
KEY = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,63}\Z')
HASH = re.compile(r'[0-9a-f]{64}\Z')
REGISTRATION = 'eval-checkout-tier.json'


class OwnerBusy(ValueError):
    pass


class ColdUnavailable(ValueError):
    pass


def need(ok, why):
    if not ok:
        raise ValueError(why)


def file_hash(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def read(path, limit=2*1024**2):
    st = path.lstat()
    need(stat.S_ISREG(st.st_mode) and path.resolve() == path and st.st_size <= limit, 'Invalid record: '+path.name)
    return json.loads(path.read_bytes())


def fsync_dir(path):
    fd = os.open(path, os.O_DIRECTORY)
    try: os.fsync(fd)
    finally: os.close(fd)


def write(path, value):
    fd, name = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, 'w') as stream:
            json.dump(value, stream, sort_keys=True, allow_nan=False)
            stream.flush(); os.fsync(stream.fileno())
        os.replace(name, path)
        fsync_dir(path.parent)
    finally: Path(name).unlink(missing_ok=True)


def exchange(left, right):
    fn = ctypes.CDLL(None, use_errno=True).renameat2
    if fn(-100, os.fsencode(left), -100, os.fsencode(right), 2):
        raise OSError(ctypes.get_errno(), 'Checkout exchange failed')


def owner_policy(req):
    path = ROOT/'owner.json'
    policy = read(path)
    need(file_hash(path)==req['policy'] and policy['host_uid']=='host:'+OWNER and policy['enabled'] is True
         and policy['root']==str(ROOT) and policy['user']=='hoh-ci' and
         Path(policy['work_root'])==ROOT/'workspace/runs' and Path(policy['cache_root'])==ROOT/'workspace/cache'
         and file_hash(Path(policy['runner']))==req['runner'] and
         file_hash(Path('/proc/self/exe'))==policy['python_sha256']==req['python'], 'Evaluation owner binding changed')
    return policy


@contextmanager
def owner_lock(req):
    with ExitStack() as stack:
        for name in ('owner.lock','stage.lock'):
            lock = stack.enter_context((ROOT/name).open('a'))
            try: fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as e: raise OwnerBusy('Owner lock held') from e
        p = owner_policy(req)
        if any(read(f)['status'] not in ('SUCCEEDED','FAILED','CANCELLED') for f in (ROOT/'runs').glob('*/run.json')):
            raise OwnerBusy('Owner has unsettled runs')
        yield p


def cold_binding(reg):
    try: return verify_cold_binding(reg)
    except (OSError,ValueError,subprocess.SubprocessError) as error:
        raise ColdUnavailable('Cold volume could not be verified') from error


def verify_cold_binding(reg):
    need(reg.get('schema')=='omc-eval-checkout-tier/1' and reg['node']==OWNER and
         reg['mount']==str(COLD) and reg['serial']=='omchohcold01' and
         reg['volume']=='data20tb-backup:309/vm-309-disk-1.qcow2' and
         re.fullmatch(r'[0-9a-f-]{36}',reg['fs_uuid']), 'Unexpected cold registration')
    mounted = json.loads(subprocess.check_output(['findmnt','-J','-o','SOURCE,UUID,FSTYPE,OPTIONS','--mountpoint',str(COLD)]))['filesystems']
    need(subprocess.check_output(['findmnt','-n','-o','FSROOT','--mountpoint',str(COLD)],text=True).strip()=='/', 'Unexpected cold subvolume root')
    need(len(mounted)==1 and mounted[0]['uuid']==reg['fs_uuid'] and mounted[0]['fstype']=='btrfs' and
         {'nodev','nosuid','rw'} <= set(mounted[0]['options'].split(',')), 'Cold filesystem identity changed')
    dev = mounted[0]['source'].split('[')[0]
    disk = subprocess.check_output(['lsblk','-bdn','-o','SERIAL,SIZE',dev], text=True).split()
    need(disk==[reg['serial'],str(32*1024**3)] and COLD.is_mount() and COLD.stat().st_dev!=ROOT.stat().st_dev,
         'Cold volume binding differs')
    group=pwd.getpwnam('hoh-ci').pw_gid
    for path,mode in ((COLD,0o750),(COLD/'snapshots',0o750),(COLD/'intents',0o700)):
        info=path.lstat()
        need(path.resolve()==path and stat.S_ISDIR(info.st_mode) and info.st_uid==0 and
             info.st_gid==group and info.st_dev==COLD.stat().st_dev and stat.S_IMODE(info.st_mode)==mode,
             'Cold directory ownership or permissions changed')


def record(key):
    need(KEY.fullmatch(key), 'Invalid run ID')
    d = ROOT/'runs'/key
    r = read(d/'run.json')
    if not (r['key']==key and r['host_uid']=='host:'+OWNER and r['task']=='acceptance' and
            r['status']=='SUCCEEDED' and r['returncode']==0 and r['enforcement']=='SYSTEMD_CGROUP'):
        return None
    request = read(d/'request.json')
    t = read(d/'task-result.json')
    if not (all(request.get(k)==r[k] for k in ('key','task','archive_sha256','revision')) and
            HASH.fullmatch(r['archive_sha256']) and re.fullmatch('[0-9a-f]{40}',r['revision']) and
            t.get('schema')=='hoh/cluster-acceptance-result@1' and t.get('status')=='PASS' and
            t.get('mode') in ('local','public') and
            t.get('node')==r['host_uid'] and t.get('applicationCommit')==r['revision'] and
            t.get('archiveSha256')==r['archive_sha256'] and t.get('steps') and
            all(s.get('status')=='PASS' and not s.get('errors') for s in t['steps'])):
        return None
    return {'key':key,'revision':r['revision'],'archive':r['archive_sha256'],'report_sha256':file_hash(d/'task-result.json'),
            'finished_at':r['finished_at_epoch']}


def census(p):
    """Use the native owner's per-path apparent-byte definition; keep shared package entries separate."""
    runs = {}
    for f in (ROOT/'runs').glob('*/run.json'):
        r=read(f)
        runs[f.parent.name]={'task':r['task'],'status':r['status'],'revision':r.get('revision'),
                            'archive':r.get('archive_sha256'),'started_at':r.get('started_at_epoch'),
                            'finished_at':r.get('finished_at_epoch'),'source_bytes':0,'checkout_bytes':0,
                            'artifact_bytes':0,'other_work_bytes':0,'receipt_bytes':0}
    categories=Counter();packages={};caches=Counter();total=0
    def failed(error):raise error
    for dirname,dirs,files in os.walk(ROOT,onerror=failed):
        d=Path(dirname);parts=d.relative_to(ROOT).parts
        amount=0
        for name in files:
            st=(d/name).lstat();amount+=st.st_size
            if parts==('packages',) and re.fullmatch(r'[0-9a-f]{64}\.tar(?:\.gz)?',name):
                packages[name]={'bytes':st.st_size,'changed_at':st.st_ctime}
        total+=amount
        if len(parts)>=2 and parts[0]=='runs' and parts[1] in runs:
            runs[parts[1]]['receipt_bytes']+=amount;categories['receipts']+=amount
        elif len(parts)>=3 and parts[:2]==('workspace','runs') and parts[2] in runs:
            row=runs[parts[2]]
            field={'source':'source_bytes','artifacts':'artifact_bytes'}.get(parts[3] if len(parts)>3 else '', 'other_work_bytes')
            row[field]+=amount;categories[field]+=amount
            if parts[3:5]==('source','repo'):row['checkout_bytes']+=amount
        elif parts[:2]==('workspace','cache'):
            caches['/'.join(parts[2:4])]+=amount;categories['caches']+=amount
        else:categories['packages' if parts[:1]==('packages',) else 'other']+=amount
    return {'schema':'omc-retained-attribution/1','node':p['host_uid'],'basis':'APPARENT_BYTES_PER_NATIVE_PATH',
            'observed_at':time.time(),'retained':total,'limit':p['max_retained_bytes'],
            'categories':dict(categories),'runs':runs,'packages':packages,'caches':dict(caches)}


def compare(before, after):
    for field in ('schema','node','basis'):
        need(before.get(field)==after[field], 'Different attribution scope')
    counters=('source_bytes','artifact_bytes','other_work_bytes','receipt_bytes')
    changes=[]
    for k in sorted(before['runs'].keys() | after['runs'].keys()):
        old=before['runs'].get(k,{});new=after['runs'].get(k,{})
        if old and new:need((old['archive'],old['revision'])==(new['archive'],new['revision']), 'Run identity changed')
        delta={c:new.get(c,0)-old.get(c,0) for c in counters}
        if any(delta.values()):
            changes.append({'key':k, 'revision':(new or old)['revision'], 'status':(new or old)['status'],
                            **delta, 'total':sum(delta.values())})
    changes.sort(key=lambda r:(-abs(r['total']),r['key']))
    package_delta={k:after['packages'].get(k,{}).get('bytes',0)-before['packages'].get(k,{}).get('bytes',0)
                   for k in before['packages'].keys() | after['packages'].keys()}
    cache_delta={k:after['caches'].get(k,0)-before['caches'].get(k,0)
                 for k in before['caches'].keys() | after['caches'].keys()}
    total=after['retained']-before['retained']
    known=sum(r['total'] for r in changes)+sum(package_delta.values())+sum(cache_delta.values())
    # Package directory locks, home, configuration, runtime and unbound paths remain visible.
    other=lambda s:s['categories'].get('other',0)+s['categories'].get('packages',0)-sum(v['bytes'] for v in s['packages'].values())
    residual=other(after)-other(before)
    need(known+residual==total,'Attribution does not reconcile to the owner total')
    return {'from':before['observed_at'],'to':after['observed_at'],'retained_delta':total,'run_changes':changes,
            'package_changes':{k:v for k,v in package_delta.items() if v},
            'cache_changes':{k:v for k,v in cache_delta.items() if v},'other_delta':residual}


def witness_row(path, root, st):
    rel=path.relative_to(root).as_posix()
    # renameat2 changes the root directory ctime; all descendants keep their inode generation.
    return json.dumps([rel,st.st_dev,st.st_ino,st.st_mode,st.st_uid,st.st_gid,st.st_size,
                       st.st_mtime_ns,None if path==root else st.st_ctime_ns,st.st_nlink],
                      separators=(',',':')).encode()+b'\n'


def source_witness(root):
    sha=hashlib.sha256()
    def walk(path):
        st=path.lstat();sha.update(witness_row(path,root,st))
        if stat.S_ISDIR(st.st_mode):
            for child in sorted(path.iterdir()):walk(child)
    walk(root)
    return sha.hexdigest()


def inventory(root, uid, *, witness=None):
    """Portable content/metadata and internal hardlink identity; never dereference a checkout symlink."""
    need(root.resolve()==root and root.is_dir(), 'Indirect checkout')
    dev=root.stat().st_dev
    sha=hashlib.sha256();size=count=0;links={}
    def walk(path):
        nonlocal size,count
        st=path.lstat();count+=1
        if witness is not None:witness.update(witness_row(path,root,st))
        need(count<=150000 and st.st_dev==dev and st.st_uid==uid and not st.st_mode & (stat.S_ISUID|stat.S_ISGID),
             'Unsupported entry ownership, mount or set-id mode')
        rel=path.relative_to(root).as_posix()
        names=sorted(os.listxattr(path,follow_symlinks=False))
        need('security.capability' not in names,'Unexpected file capability')
        attrs=[(k,os.getxattr(path,k,follow_symlinks=False).hex()) for k in names]
        row=[rel,st.st_mode,st.st_uid,st.st_gid,st.st_mtime_ns,attrs]
        if stat.S_ISREG(st.st_mode):
            size+=st.st_size;need(size<=LIMIT,'Checkout exceeds transfer budget')
            if st.st_nlink>1:
                group=links.setdefault(st.st_ino,[rel,0,st.st_nlink]);group[1]+=1;row.append(group[0])
            row.extend([st.st_size,file_hash(path)])
        elif stat.S_ISLNK(st.st_mode):
            target=os.readlink(path)
            if os.path.isabs(target):
                need(rel in ('backend/ts/node_modules','repo/backend/ts/node_modules') and re.fullmatch(re.escape(str(ROOT))+
                     r'/workspace/cache/hoh-acceptance/runtime-[a-f0-9]{20}/app/node_modules',target),'External checkout link')
            else:
                need(Path(os.path.normpath(path.parent/target)).is_relative_to(root),'Escaping relative checkout link')
            row.append(target)
        else:need(stat.S_ISDIR(st.st_mode),'Special checkout entry')
        sha.update(json.dumps(row,ensure_ascii=True,separators=(',',':')).encode()+b'\n')
        if stat.S_ISDIR(st.st_mode):
            for child in sorted(path.iterdir()):walk(child)
        after=path.lstat()
        need((st.st_ino,st.st_ctime_ns)==(after.st_ino,after.st_ctime_ns),'Checkout changed while reading')
    walk(root)
    need(all(n==expected for _,n,expected in links.values()),'External checkout hardlink')
    return {'sha256':sha.hexdigest(),'bytes':size,'entries':count}


def no_mount(root):
    for line in Path('/proc/self/mountinfo').read_text().splitlines():
        name=re.sub(r'\\([0-7]{3})',lambda m:chr(int(m[1],8)),line.split()[4])
        need(not Path(name).is_relative_to(root),'Nested checkout mount')


def no_readers(root):
    prefix=str(root)
    def inside(raw):
        name=raw.removesuffix(' (deleted)')
        return name==prefix or name.startswith(prefix+'/')
    for proc in Path('/proc').iterdir():
        if not proc.name.isdigit():continue
        try:
            for f in [proc/'cwd',proc/'exe',*(proc/'fd').iterdir()]:
                try:need(not inside(os.readlink(f)), 'Checkout still open')
                except FileNotFoundError:pass
            for line in (proc/'maps').read_text(errors='surrogateescape').splitlines():
                cols=line.split(None,5);need(len(cols)<6 or not inside(cols[5]), 'Checkout still mapped')
        except (FileNotFoundError,ProcessLookupError):pass


def snapshot_id(path):
    output=subprocess.check_output(['btrfs','subvolume','show',str(path)],text=True)
    match=re.search(r'^\s*UUID:\s*([a-f0-9-]{36})$',output,re.M)
    need(match is not None,'Missing Btrfs subvolume UUID')
    return match[1]


def readonly(path):
    return subprocess.check_output(['btrfs','property','get','-ts',str(path),'ro'],text=True).strip()=='ro=true'


def link_artifact_input(workspace, identity):
    """The build already hardlinks this input to the preserved sealed artifact. Express that alias once."""
    src=workspace/'source/native.tar.gz'
    dest=workspace/'artifacts'/('hoh-native-'+identity['revision']+'.tar.gz')
    link=Path('..')/'artifacts'/dest.name
    if src.is_symlink():
        return dest.stat().st_size if src.readlink()==link and dest.is_file() else 0
    if not (src.is_file() and dest.is_file() and dest.resolve()==dest and os.path.samefile(src,dest)):return 0
    proof=read(ROOT/'runs'/identity['key']/'task-result.json')
    build=proof.get('nativeBuild') or {}
    if not (build.get('commit')==identity['revision'] and build.get('archiveSha256')==proof.get('nativeArchiveSha256')
            and build.get('manifestSha256')==proof.get('manifestSha256') and build.get('archive')==str(dest)):return 0
    if not 0 < src.stat().st_size <= 256*1024**2:return 0
    need(file_hash(dest)==build['archiveSha256'] and src.stat().st_size==build['bytes'],'Sealed artifact changed')
    tmp=src.parent/'.omc-native-input-link'
    if not os.path.lexists(tmp):tmp.symlink_to(link)
    need(tmp.is_symlink() and tmp.readlink()==link and os.path.samefile(src,dest),'Input identity changed')
    os.replace(tmp,src);fsync_dir(src.parent)
    need(os.path.samefile(src,dest),'Sealed input alias did not resolve')
    return build['bytes']


def check_remaining(original, sealed):
    """Following a partial unlink, every surviving entry must still belong to the verified snapshot."""
    for folder,dirs,files in os.walk(original,followlinks=False):
        for name in dirs+files:
            old=Path(folder)/name;kept=sealed/old.relative_to(original)
            a=old.lstat();b=kept.lstat()
            need((a.st_mode,a.st_uid,a.st_gid)==(b.st_mode,b.st_uid,b.st_gid),'Remaining source metadata differs')
            def attributes(path):
                return {k:os.getxattr(path,k,follow_symlinks=False) for k in os.listxattr(path,follow_symlinks=False)}
            need(attributes(old)==attributes(kept),'Remaining source attributes differ')
            if stat.S_ISREG(a.st_mode):
                need(a.st_size==b.st_size and a.st_mtime_ns==b.st_mtime_ns and file_hash(old)==file_hash(kept),
                     'Remaining source bytes changed')
            elif stat.S_ISLNK(a.st_mode):need(os.readlink(old)==os.readlink(kept),'Remaining source link differs')
            else:need(stat.S_ISDIR(a.st_mode),'Special remaining source entry')


def transfer(req,key):
    reg=req['registration'];cold_binding(reg);uid=pwd.getpwnam('hoh-ci').pw_uid
    part=req['part'];need(part in ('whole','repo'),'Invalid checkout part')
    workspace=ROOT/'workspace/runs'/key
    src=workspace/'source' if part=='whole' else workspace/'source/repo'
    dest=COLD/'snapshots'/(part+'-'+key)
    staging=COLD/'snapshots'/('.incoming-'+part+'-'+key)
    parked=src.parent/'.omc-checkout-original'
    receipt=COLD/'intents'/(key+'.json')
    row=None; resumed_retirement=False
    with owner_lock(req) as policy:
        identity=record(key);need(identity,'Only verified successful HOH acceptance checkouts qualify')
        need(src.parent.resolve()==src.parent and src.parent.stat().st_dev==ROOT.stat().st_dev,'Foreign checkout workspace')
        if receipt.exists():
            row=read(receipt);need(row['identity']==identity and row['part']==part and row['volume']==reg['fs_uuid'],'Checkout receipt binding changed')
            resumed_retirement=row['phase']=='RETIRING'
            if row['phase'] in ('VERIFIED','RETIRING','COMPLETE') and 'snapshot_uuid' not in row:
                need(dest.resolve()==dest and readonly(dest) and inventory(dest,uid)==row['verified'],'Legacy snapshot differs')
                row['snapshot_uuid']=snapshot_id(dest);write(receipt,row)
            if row['phase']=='COMPLETE':
                need(src.is_symlink() and src.readlink()==dest and readonly(dest) and snapshot_id(dest)==row['snapshot_uuid'] and not os.path.lexists(parked),
                     'Completed checkout link changed')
                return row
        else:
            need(req['action']=='copy','Missing original copy intent')
            need(src.resolve()==src and src.is_dir() and src.stat().st_dev==ROOT.stat().st_dev and
                 not any(os.path.lexists(x) for x in (dest,staging,parked)), 'Checkout or cold destination changed')
    if row is None:
        import runpy
        runner=runpy.run_path(policy['runner'])
        archive=runner['archive_path'](policy,identity['archive'])
        if not archive.is_file() or archive.is_symlink():
            return {'phase':'INELIGIBLE','reason':'Original staged archive unavailable'}
        need(runner['archive_identity'](archive,policy['max_archive_bytes'])[0]==identity['archive'],
             'Staged archive hash differs')
        try:
            no_mount(src);no_readers(src)
            witness=hashlib.sha256()
            proof=inventory(src,uid,witness=witness)
        except ValueError as error:
            return {'phase':'INELIGIBLE','reason':str(error)}
        if shutil.disk_usage(COLD).free<RESERVE+proof['bytes']:
            raise ColdUnavailable('Cold filesystem reserve')
        row={'schema':'omc-cold-checkout/1','identity':identity,'part':part,'volume':reg['fs_uuid'],'phase':'COPYING',
             'source_witness':witness.hexdigest(),'inode':src.stat().st_ino,'device':src.stat().st_dev,'verified':proof,'started_at':time.time()}
        with owner_lock(req):
            need(record(key)==identity and (src.stat().st_dev,src.stat().st_ino)==(row['device'],row['inode']), 'Checkout changed before copy intent')
            write(receipt,row)
    proof=row['verified']
    if req['action']=='publish':need(row['phase'] in ('VERIFIED','RETIRING'), 'Checkout copy is not verified')
    if row['phase']=='COPYING':
        need(not src.is_symlink() and (src.stat().st_dev,src.stat().st_ino)==(row['device'],row['inode']),
             'Original checkout changed before copy')
        if not dest.exists():
            if not staging.exists():
                # A writable snapshot of the last immutable checkout shares unchanged Btrfs extents.
                prior=next((x for x in sorted((COLD/'snapshots').iterdir(),
                           key=lambda x:x.stat().st_ctime_ns,reverse=True) if x.name.startswith(part+'-') and KEY.fullmatch(x.name[len(part)+1:]) and x.is_dir() and readonly(x)),None)
                if prior:
                    subprocess.run(['btrfs','subvolume','snapshot',str(prior),str(staging)],check=True,stdout=sys.stderr)
                else:
                    subprocess.run(['btrfs','subvolume','create',str(staging)],check=True,stdout=sys.stderr)
            need(staging.resolve()==staging and not staging.is_symlink(),'Indirect staging subvolume')
            if not readonly(staging):
                account=pwd.getpwnam('hoh-ci')
                os.chown(staging,uid,account.pw_gid,follow_symlinks=False)
                subprocess.run(['setpriv','--reuid',str(uid),'--regid',str(account.pw_gid),'--clear-groups',
                                '--no-new-privs','rsync','-aHAXSxc','--delete','--bwlimit=32768','--',str(src)+'/',str(staging)+'/'],
                               check=True,stdout=sys.stderr,timeout=600)
                subprocess.run(['btrfs','property','set','-ts',str(staging),'ro','true'],check=True)
            try:
                need(inventory(staging,uid)==proof,'Cold snapshot does not match the source')
            except (ValueError,OSError):
                # Only the unpublished staging subvolume can be repaired by the next rsync.
                subprocess.run(['btrfs','property','set','-ts',str(staging),'ro','false'],check=True)
                raise
            os.rename(staging,dest);fsync_dir(dest.parent)
        else:
            need(dest.resolve()==dest and readonly(dest) and inventory(dest,uid)==proof,'Cold snapshot changed')
        subprocess.run(['sync','-f',str(dest)],check=True)
        row.update(phase='VERIFIED',snapshot_uuid=snapshot_id(dest));write(receipt,row)
    if req['action']=='copy':return row
    with owner_lock(req):
        cold_binding(reg);need(record(key)==identity and dest.resolve()==dest and readonly(dest) and snapshot_id(dest)==row['snapshot_uuid'], 'Owner or sealed checkout changed')
        if row['phase']=='VERIFIED':
            if not src.is_symlink():
                need((src.stat().st_dev,src.stat().st_ino)==(row['device'],row['inode']),'Source identity changed')
                no_mount(src);no_readers(src)
                unchanged=(source_witness(src)==row['source_witness'] if 'source_witness' in row else inventory(src,uid)==proof)
                need(unchanged,'Source no longer matches verified copy')
                if not os.path.lexists(parked):parked.symlink_to(dest,target_is_directory=True)
                need(parked.is_symlink() and parked.readlink()==dest,'Foreign parked checkout')
                exchange(src,parked);fsync_dir(src.parent)
            need(src.is_symlink() and src.readlink()==dest and parked.is_dir() and not parked.is_symlink(),
                 'Checkout cutover uncertain')
            need((parked.stat().st_dev,parked.stat().st_ino)==(row['device'],row['inode']),'Parked checkout identity changed')
            try:
                no_mount(parked);no_readers(parked)
                unchanged=(source_witness(parked)==row['source_witness'] if 'source_witness' in row else inventory(parked,uid)==proof)
                need(unchanged and readonly(dest) and snapshot_id(dest)==row['snapshot_uuid'],'Cutover bytes differ')
            except (ValueError,OSError):
                exchange(parked,src);fsync_dir(src.parent)
                need(parked.is_symlink() and parked.readlink()==dest,'Rollback link differs')
                parked.unlink();fsync_dir(src.parent)
                raise
            row.update(phase='RETIRING');write(receipt,row)
        need(row['phase']=='RETIRING' and src.is_symlink() and src.readlink()==dest,'Unknown checkout phase')
        if os.path.lexists(parked):
            st=parked.lstat()
            need(stat.S_ISDIR(st.st_mode) and (st.st_dev,st.st_ino)==(row['device'],row['inode']),'Changed retirement directory')
            no_mount(parked);no_readers(parked)
            if resumed_retirement:check_remaining(parked,dest)
            shutil.rmtree(parked);fsync_dir(parked.parent)
        if part=='repo': row['sealed_input_reference_bytes']=link_artifact_input(workspace,identity)
        (ROOT/'storage-accounting.json').unlink(missing_ok=True)
        row.update(phase='COMPLETE',finished_at=time.time());write(receipt,row)
        return row


def owner(req):
    with owner_lock(req) as p:
        if req['action']=='audit':
            import runpy
            view=census(p)
            actual=runpy.run_path(p['runner'])['retained_bytes'](p)
            need(view['retained']==actual,'Inventory changed during native readback')
            view.update(native_readback=actual,policy_sha256=req['policy'])
            return view
        if req['action']=='measure':
            import runpy
            return {'retained':runpy.run_path(p['runner'])['retained_bytes'](p),'limit':p['max_retained_bytes']}
        cold_binding(req['registration'])
        if req['action']=='evidence':
            receipts=[]
            for f in sorted((COLD/'intents').glob('*.json')):
                row=read(f);path=ROOT/'workspace/runs'/row['identity']['key']/'source'
                if row['part']=='repo':path=path/'repo'
                target=COLD/'snapshots'/(row['part']+'-'+row['identity']['key'])
                receipts.append({'key':row['identity']['key'],'part':row['part'],'phase':row['phase'],
                                 'bytes':row['verified']['bytes'],'sha256':row['verified']['sha256'],
                                 'path_matches':path.is_symlink() and path.readlink()==target and target.is_dir() and
                                     readonly(target) and snapshot_id(target)==row.get('snapshot_uuid')})
            usage=subprocess.check_output(['btrfs','filesystem','usage','-b',str(COLD)],text=True)
            used=re.search(r'^\s*Used:\s*(\d+)$',usage,re.M)
            return {'node':OWNER,'fs_uuid':req['registration']['fs_uuid'],'receipts':receipts,
                    'filesystem_used_bytes':int(used[1]) if used else None, 'free_bytes':shutil.disk_usage(COLD).free}
        if req['action']=='verify-volume':
            return {'status':'BOUND','node':OWNER,'fs_uuid':req['registration']['fs_uuid'],
                    'available_bytes':shutil.disk_usage(COLD).free}
        if req['action']=='aliases':
            shared=[];started=time.monotonic()
            for f in sorted((ROOT/'runs').glob('*/run.json')):
                key=f.parent.name
                w=ROOT/'workspace/runs'/key
                src=w/'source/native.tar.gz'
                if not src.is_file() or src.is_symlink() or src.parent.resolve()!=src.parent:continue
                identity=record(key)
                if identity:
                    size=link_artifact_input(w,identity)
                    if size:shared.append({'key':key,'reference_bytes':size})
                if len(shared)>=8 or time.monotonic()-started>=30:break
            if shared:(ROOT/'storage-accounting.json').unlink(missing_ok=True)
            return {'shared':shared}
        if req['action']=='plan':
            rows=[]; pending=[]
            for f in (COLD/'intents').glob('*.json'):
                r=read(f)
                if r['phase']!='COMPLETE':pending.append({'key':r['identity']['key'],'part':r['part']})
            pending.sort(key=lambda row:row['key'])
            if req.get('pending_only'):return {'pending':pending,'candidates':[]}
            for f in (ROOT/'runs').glob('*/run.json'):
                key=f.parent.name
                row=record(key)
                src=ROOT/'workspace/runs'/key/'source'
                if not row or src.is_symlink() or not src.is_dir() or (src/'repo').is_symlink():continue
                native=src/'native.tar.gz'
                part='repo' if native.is_symlink() or (native.is_file() and native.lstat().st_nlink>1) else 'whole'
                if part=='repo':src=src/'repo'
                if src.is_symlink() or not src.is_dir():continue
                size=sum((Path(d)/n).lstat().st_size for d,ds,fs in os.walk(src) for n in fs)
                if 16*1024**2<=size<=LIMIT:rows.append({**row,'part':part,'bytes':size})
            rows.sort(key=lambda r:(-(r['bytes']//(32*1024**2)),r['finished_at'],r['key']))
            return {'pending':pending,'candidates':rows}
    need(req['action'] in ('copy','publish'),'Unknown checkout action')
    with (COLD/'intents/transfer.lock').open('a') as lock:
        try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError as error:raise OwnerBusy('Cold checkout transfer in progress') from error
        return transfer(req,req['key'])


def invoke(node,action,**args):
    from scripts import program_launch as launch
    need(node['uid']=='host:'+OWNER and node['authority']=='Dimension Walker' and node['ssh']==[OWNER],
         'Private evaluation owner required')
    data={'action':action,'policy':node['policy_sha256'],'runner':node['runner_sha256'],'python':node['python_sha256'],**args}
    cmd=launch.remote(node,['sudo','-n','/usr/bin/python3','-I','-','--owner',json.dumps(data)])
    r=subprocess.run(cmd,input=Path(__file__).read_bytes(),capture_output=True,timeout=1200)
    need(r.returncode==0,'Checkout owner refused: '+r.stderr.decode(errors='replace')[-360:])
    result=json.loads(r.stdout)
    if result.get('status')=='WAIT_OWNER_IDLE':raise OwnerBusy(result['reason'])
    if result.get('status')=='COLD_UNAVAILABLE':raise ColdUnavailable(result['reason'])
    return result


def host_binding(reg):
    try:return verify_host_binding(reg)
    except (OSError,ValueError,subprocess.SubprocessError) as error:
        raise ColdUnavailable('PVE cold volume registration unavailable') from error


def verify_host_binding(reg):
    from deploy import guest_backup
    raw=subprocess.check_output([*guest_backup.SSH, 'proxmox', 'qm config 309 --current 1'],text=True,timeout=20)
    conf=dict(line.split(': ',1) for line in raw.splitlines() if ': ' in line)
    disk=conf.get('scsi2','').split(',')
    need(conf.get('name')==OWNER and disk[0]==reg['volume'] and 'serial='+reg['serial'] in disk and
         'size=32G' in disk and conf.get('scsi0','').split(',')[0]=='data20tb-backup:309/vm-309-disk-0.qcow2',
         'Registered PVE volume changed')
    return ('vm',309,'scsi0','data20tb-backup:309/vm-309-disk-0.qcow2')


def recover(catalog_path, apply, requested=None):
    from scripts import program_launch as launch
    from scripts.resource_judgment import recovery_decision,retained_shortfall
    catalog=launch.validate(launch.load(catalog_path));node=catalog['nodes'][OWNER]
    path=catalog_path.parent/REGISTRATION
    if not path.exists():return {'status':'UNREGISTERED'}
    st=path.lstat();need(path.resolve()==path and stat.S_ISREG(st.st_mode) and st.st_uid==os.getuid()
                        and not st.st_mode & 0o077,'Invalid checkout tier registration')
    reg=launch.load(path)
    need(reg['schema']=='omc-eval-checkout-tier/1' and reg['node']==OWNER,'Wrong checkout tier')
    from deploy import guest_backup
    target=host_binding(reg)
    def measure():return invoke(node,'measure')
    req=catalog['programs']['hoh-ci-acceptance']['max_disk_bytes']
    before=measure();sample=before
    if requested is not None:
        need(type(requested) is int and 0<=requested<=req,'Invalid retained requirement')
        req=requested
    margin=reg['growth_reserve_bytes'] if requested is None else 0
    need(type(margin) is int and 0<=margin<=1024**3,'Invalid cold growth reserve')
    satisfied=recovery_decision(retained_shortfall(before,req+margin))=='TARGET_SATISFIED'
    aliases=[]
    if apply and not satisfied:
        with guest_backup.mutation_guard('proxmox',*target):
            aliases=invoke(node,'aliases',registration=reg)['shared']
        if aliases:
            sample=measure()
            satisfied=retained_shortfall(sample,req+margin) is False
    plan=invoke(node,'plan',registration=reg,pending_only=apply and satisfied)
    if not apply:return {**plan,'measurement':before,'requested_bytes':req,'status':'PLAN'}
    completed=[];skipped=[]
    pending={r['key'] for r in plan['pending']}
    seen=set()
    for item in plan['pending']+plan['candidates']:
        key=item['key'];part=item['part']
        if key in seen:continue
        seen.add(key)
        if key not in pending and recovery_decision(retained_shortfall(sample,req+margin))=='TARGET_SATISFIED':break
        if len(completed)+len(skipped)>=32 or sum(r['bytes'] for r in completed)+item.get('bytes',0)>8*1024**3:break
        guest_backup.require_clear('proxmox',*target)
        result=invoke(node,'copy',registration=reg,key=key,part=part)
        if result['phase']=='INELIGIBLE':
            skipped.append({'key':key,'reason':result['reason']});continue
        if result['phase']!='COMPLETE':
            with guest_backup.mutation_guard('proxmox',*target):
                result=invoke(node,'publish',registration=reg,key=key,part=part)
        need(result['phase']=='COMPLETE' and result['identity']['key']==key,'Checkout receipt mismatch')
        new=measure();completed.append({'key':key,'part':part,'bytes':result['verified']['bytes'],'sealed_alias_bytes':result.get('sealed_input_reference_bytes',0),'sha256':result['verified']['sha256']})
        print(json.dumps({'key':key,'phase':'COMPLETE','available_bytes':new['limit']-new['retained']}),file=sys.stderr,flush=True)
        progressed=new['retained']<sample['retained']
        sample=new
        if not progressed and key not in pending:break
    return {'status':'CAPACITY_AVAILABLE' if sample['limit']-sample['retained']>=req else 'NO_ELIGIBLE_CAPACITY',
            'before':before,'after':sample,'requested_bytes':req,'margin_bytes':margin,'checkouts':completed,'input_aliases':aliases,'skipped':skipped}


def enroll(catalog_path, fs_uuid, apply):
    from scripts import program_launch as launch
    reg={'schema':'omc-eval-checkout-tier/1','node':OWNER,'mount':str(COLD),'serial':'omchohcold01',
         'volume':'data20tb-backup:309/vm-309-disk-1.qcow2','fs_uuid':fs_uuid,'growth_reserve_bytes':1024**3}
    host_binding(reg)
    node=launch.validate(launch.load(catalog_path))['nodes'][OWNER]
    observed=invoke(node,'verify-volume',registration=reg)
    need(observed['status']=='BOUND' and observed['fs_uuid']==fs_uuid,'Different cold volume')
    path=catalog_path.parent/REGISTRATION
    if apply:
        if path.exists():need(launch.load(path)==reg,'Conflicting cold tier enrollment')
        else:launch.atomic(path,reg)
    return {**observed,'enrolled':apply}


def cycle(catalog_path):
    from scripts import program_launch as launch
    if not (catalog_path.parent/REGISTRATION).exists():return {'status':'UNREGISTERED'}
    state=catalog_path.parent/'checkout-growth';state.mkdir(exist_ok=True,mode=0o700)
    node=launch.validate(launch.load(catalog_path))['nodes'][OWNER]
    with (state/'lock').open('a') as lock:
        try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError as error:raise OwnerBusy('Growth sampling is already active') from error
        previous=state/'sample.json'
        old=launch.load(previous) if previous.exists() else None
        first=invoke(node,'audit')
        # Publish the measured growth before a recovery attempt can be interrupted.
        if old:
            delta=compare(old,first)
            if delta['retained_delta'] or delta['run_changes']:launch.atomic(state/'last-change.json',delta)
        launch.atomic(previous,first)
        recovery=recover(catalog_path,True)
        if recovery.get('checkouts') or recovery.get('input_aliases'):
            after=invoke(node,'audit')
            launch.atomic(state/'last-recovery.json',{'recovery':recovery,'effect':compare(first,after)})
            launch.atomic(previous,after)
        return recovery


if __name__=='__main__':
    if sys.argv[1:2]==['--owner']:
        try:result=owner(json.loads(sys.argv[2]))
        except OwnerBusy as e:result={'status':'WAIT_OWNER_IDLE','reason':str(e)}
        except ColdUnavailable as e:result={'status':'COLD_UNAVAILABLE','reason':str(e)}
        print(json.dumps(result))
    else:
        sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
        from scripts import program_launch as launch
        ap=argparse.ArgumentParser(description=__doc__)
        ap.add_argument('action',choices=('audit','recover','enroll','cycle','evidence'));ap.add_argument('--catalog',type=Path,default=launch.DEFAULT)
        ap.add_argument('--apply',action='store_true');ap.add_argument('--filesystem-uuid');a=ap.parse_args()
        if a.action=='enroll' and not a.filesystem_uuid:ap.error('enroll requires --filesystem-uuid')
        try:
            if a.action=='audit':
                v=invoke(launch.validate(launch.load(a.catalog))['nodes'][OWNER],'audit')
            elif a.action=='evidence':v=invoke(launch.validate(launch.load(a.catalog))['nodes'][OWNER],'evidence',registration=launch.load(a.catalog.parent/REGISTRATION))
            elif a.action=='enroll':v=enroll(a.catalog,a.filesystem_uuid,a.apply)
            elif a.action=='cycle':
                need(a.apply,'Cycle requires explicit apply')
                v=cycle(a.catalog)
            else:v=recover(a.catalog,a.apply)
        except OwnerBusy as e:v={'status':'WAIT_OWNER_IDLE','reason':str(e)}
        except ColdUnavailable as e:v={'status':'COLD_UNAVAILABLE','reason':str(e)}
        print(json.dumps(v,sort_keys=True))
