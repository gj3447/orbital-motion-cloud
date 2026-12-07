"""Relocate one enrolled, closed CT307 tree onto its private HDD mount."""
import argparse
import ctypes
from contextlib import closing
import fcntl
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import sqlite3
import stat
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from deploy import guest_backup
from scripts.placement import atomic, load, require
from scripts.resource_judgment import pool_data_shortfall, recovery_decision
def audit_open(paths):
    sys.path.insert(0, str(ROOT.parent/'ORCA_SETTING/scripts'))
    try:
        from storage_relocation import audit_open as owner_audit
    finally:
        sys.path.pop(0)
    return owner_audit(paths)

COLD = Path('/srv/omc-cold')
LEGACY = Path('/var/tmp/orca')
SYSTEM_ROOT = Path('/')
MOUNT = 'mp8: data20tb-backup:307/vm-307-disk-0.raw,mp=/srv/omc-cold,backup=1,size=80G'
TERMINAL = 'RELOCATED'
LIMIT = 16 * 1024**3


def mount_binding():
    conf = subprocess.check_output(['ssh','-o','BatchMode=yes','-o','StrictHostKeyChecking=yes','proxmox',
                                    'pct config 307 --current 1'], text=True, timeout=15).splitlines()
    require(MOUNT in conf and 'hostname: dev-01' in conf, 'Unexpected CT307 mount registration')
    require(COLD.is_mount() and COLD.stat().st_dev != SYSTEM_ROOT.stat().st_dev, 'HDD mount unavailable')
    dev = os.stat(COLD).st_dev
    backing = Path('/sys/dev/block')/f'{os.major(dev)}:{os.minor(dev)}'/'loop/backing_file'
    require(backing.read_text().strip() == '/mnt/pve/data20tb-backup/images/307/vm-307-disk-0.raw',
            'Actual mounted image differs')
    parent = COLD/'recovery-1000'
    require(parent.resolve() == parent and parent.stat().st_uid == os.getuid() == 1000 and
            stat.S_IMODE(parent.stat().st_mode) == 0o700, 'Private destination required')
    return parent


def inventory(root, *, content, with_allocation=False):
    digest = hashlib.sha256()
    total = count = allocated = 0
    root_stat = root.lstat()
    pending = [root]
    while pending:
        path = pending.pop()
        st = path.lstat()
        allocated += st.st_blocks*512
        rel = path.relative_to(root).as_posix()
        require(st.st_dev == root_stat.st_dev and st.st_uid == os.getuid() and
                (stat.S_ISDIR(st.st_mode) or (stat.S_ISREG(st.st_mode) and st.st_nlink == 1)),
                'Foreign, linked or special entry')
        item = [rel, st.st_uid, st.st_gid, st.st_mode, st.st_mtime_ns]
        if stat.S_ISDIR(st.st_mode):
            pending.extend(sorted(path.iterdir(), reverse=True))
        else:
            total += st.st_size
            count += 1
            require(total <= LIMIT and count <= 100000, 'Tree budget exceeded')
            item.append(st.st_size)
            if content:
                with path.open('rb') as stream:
                    actual = os.fstat(stream.fileno())
                    require((st.st_dev, st.st_ino) == (actual.st_dev, actual.st_ino), 'File changed during open')
                    item.append(hashlib.file_digest(stream, 'sha256').hexdigest())
                after = path.stat()
                require(st.st_ctime_ns == after.st_ctime_ns and st.st_ino == after.st_ino, 'File changed during read')
        digest.update(json.dumps(item, ensure_ascii=True).encode()+b'\n')
    return {'sha256':digest.hexdigest(), 'bytes':total, 'files':count,
            **({'allocated_bytes':allocated} if with_allocation else {})}


def exchange(left, right):
    fn=ctypes.CDLL(None,use_errno=True).renameat2
    if fn(-100,os.fsencode(left),-100,os.fsencode(right),2):
        raise OSError(ctypes.get_errno(), 'Atomic exchange failed')


def fsync_dir(path):
    fd=os.open(path, os.O_DIRECTORY)
    try: os.fsync(fd)
    finally: os.close(fd)


def scratch_scope(path):
    require(path.parent == LEGACY and re.fullmatch(r'tmp[a-zA-Z0-9_]{8}',path.name),
            'Expected one legacy temp tree')
    entries = list(path.iterdir())
    require(entries and len(entries) <= 50000, 'Unknown scratch layout')
    newest = path.lstat().st_mtime
    witness = None
    for sub in entries:
        require(sub.is_dir() and not sub.is_symlink() and re.fullmatch(r'tmp[a-zA-Z0-9_]{8}',sub.name),
                'Unknown HSWM scratch directory')
        files = list(sub.iterdir())
        require({f.name for f in files} <= {'s.sqlite', 's.sqlite.lock'} and
                all(f.is_file() and not f.is_symlink() for f in files), 'Unknown scratch file')
        if witness is None and (sub/'s.sqlite').is_file(): witness=sub/'s.sqlite'
        newest = max(newest, sub.stat().st_mtime, *(f.stat().st_mtime for f in files))
    require(time.time()-newest >= 86400 and witness is not None, 'Scratch tree is recent or empty')
    with closing(sqlite3.connect(witness.as_uri()+'?mode=ro&immutable=1',uri=True)) as db:
        tables={r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table' LIMIT 32")}
    require({'adaptive_atoms','adaptive_events','adaptive_heads','adaptive_graphs'} <= tables, 'Unknown HSWM scratch witness')


def relocate(source, apply, *, pool_before=None):
    try:
        if apply:guest_backup.require_clear('proxmox',*guest_backup.CT307)
        return _relocate(source,apply,pool_before=pool_before)
    except guest_backup.GuestHeld as hold:
        step=recovery_decision(None,guest_state=hold.evidence['status'])
        return {'status':step,'recovery_step':step,'guest_guard':hold.evidence}


def _relocate(source, apply, *, pool_before=None):
    require(source.parent == LEGACY and re.fullmatch(r'tmp[a-zA-Z0-9_]{8}',source.name)
            and source.parent.resolve() == source.parent, 'Unexpected source path')
    dest_root = mount_binding()
    key=hashlib.sha256(os.fsencode(source)).hexdigest()
    area=dest_root/key
    if not apply and not source.is_symlink():
        receipt=area/'receipt.json'
        if receipt.exists():
            record=load(receipt)
            st=source.stat()
            require(record.get('status')=='VERIFIED' and record.get('source')==str(source) and
                    record.get('destination')==str(area/'payload') and
                    (record.get('source_dev'),record.get('source_inode'))==(st.st_dev,st.st_ino),
                    'Unpublished relocation no longer matches the original source')
            return record
        require(source.resolve()==source and source.stat().st_dev == SYSTEM_ROOT.stat().st_dev,
                'Source is not on the CT root')
        scratch_scope(source)
        sample=inventory(source,content=False)
        require(shutil.disk_usage(dest_root).free >= sample['bytes'] + 4*1024**3, 'Destination reserve')
        audit_open([source])
        return {'status':'ELIGIBLE','source':str(source),**sample}
    if apply: area.mkdir(exist_ok=True,mode=0o700)
    require(area.resolve() == area and area.is_dir(), 'Indirect or missing destination')
    target=area/'payload'
    receipt=area/'receipt.json'
    parked=source.parent/('.omc-cold-'+key)
    with (area/'lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        if source.is_symlink():
            require(source.readlink() == target and receipt.is_file(), 'Unrecognized source redirect')
            record=json.loads(receipt.read_bytes())
            require(record['source'] == str(source) and record['destination'] == str(target),
                    'Receipt routes differ')
            if record['status']==TERMINAL:
                require(target.is_dir() and not parked.exists(), 'Completed relocation differs')
                return record
            require(record['status'] in ('VERIFIED','RETIRING'), 'Unknown transfer receipt')
            if not apply:return record
        else:
            require(source.resolve()==source and source.stat().st_dev == SYSTEM_ROOT.stat().st_dev,
                    'Source is not on the CT root')
            scratch_scope(source)
            before=inventory(source,content=False)
            require(shutil.disk_usage(area).free >= before['bytes'] + 4*1024**3, 'Destination reserve')
            audit_open([source])
            require((not parked.exists() and not parked.is_symlink()) or
                    (parked.is_symlink() and parked.readlink()==target), 'Existing quarantine differs')
            if receipt.exists():
                record=json.loads(receipt.read_bytes())
                st=source.stat()
                require(record.get('schema')=='omc-cold-tree/1' and record.get('status')=='VERIFIED' and
                        record.get('source')==str(source) and record.get('destination')==str(target) and
                        (record.get('source_dev'),record.get('source_inode'))==(st.st_dev,st.st_ino),
                        'Unpublished relocation no longer matches the original source')
                require(target.resolve()==target and target.stat().st_dev==area.stat().st_dev and
                        before==record['metadata'] and inventory(source,content=True)==record['verified'] and
                        inventory(target,content=True)==record['verified'], 'Pending relocation bytes differ')
                changes=subprocess.check_output(['rsync','-aAXxni','--delete','--',str(source)+'/',str(target)+'/'])
                require(not changes,'Pending relocation attributes differ')
                audit_open([source])
            else:
                target.mkdir(exist_ok=True, mode=0o700)
                require(target.resolve()==target and target.stat().st_dev==area.stat().st_dev, 'Indirect payload')
                subprocess.run(['rsync','-aAXSx','--bwlimit=49152','--',str(source)+'/',str(target)+'/'],check=True)
                # Compare contents, mode, owner, names and timestamps; rsync also checks ACL/xattr differences.
                verified=inventory(source,content=True)
                require(verified==inventory(target,content=True),'Destination content differs')
                changes=subprocess.check_output(['rsync','-aAXxni','--delete','--',str(source)+'/',str(target)+'/'])
                require(not changes and before==inventory(source,content=False),'Source or metadata changed')
                audit_open([source])
                subprocess.run(['sync','-f',str(target)],check=True)
                identity=source.stat()
                record={'schema':'omc-cold-tree/1','status':'VERIFIED','source':str(source),'destination':str(target),
                        'source_inode':identity.st_ino,'source_dev':identity.st_dev,'verified':verified,
                        'metadata':before,'verified_at':time.time()}
                if pool_before is not None:record['pool_before']=pool_before
                atomic(receipt,record)
            with guest_backup.mutation_guard('proxmox',*guest_backup.CT307):
                if not parked.is_symlink(): parked.symlink_to(target,target_is_directory=True)
                exchange(parked,source)
                fsync_dir(source.parent)
        if parked.exists():
            st=parked.lstat()
            require(stat.S_ISDIR(st.st_mode) and st.st_dev==record['source_dev'] and st.st_ino==record['source_inode'],
                    'Quarantine identity changed')
            audit_open([parked])
            require(inventory(target,content=True) == record['verified'], 'Published data differs')
            if record['status']=='VERIFIED':
                require(inventory(parked,content=True)==record['verified'] and
                        inventory(target,content=False)==record['metadata'],'Post-switch evidence changed')
                record['status']='RETIRING'
                atomic(receipt,record)
            # Yield the configuration mutex between batches so a new backup can take priority.
            children=iter(parked.iterdir())
            while parked.exists():
                with guest_backup.mutation_guard('proxmox',*guest_backup.CT307):
                    current=parked.lstat()
                    require(current.st_dev==record['source_dev'] and current.st_ino==record['source_inode']
                            and stat.S_ISDIR(current.st_mode),'Quarantine identity changed')
                    start=time.monotonic()
                    for child in children:
                        require(child.parent==parked and not child.is_symlink(),'Unexpected parked subtree')
                        shutil.rmtree(child)
                        if time.monotonic()-start>=1:break
                    else:
                        parked.rmdir()
                        fsync_dir(source.parent)
        else:
            require(record['status']=='RETIRING','Unaccounted source tree')
        record.update(status=TERMINAL,finished_at=time.time())
        atomic(receipt,record)
        return record


def pending_relocations(area):
    pending=[]
    for receipt in sorted(area.glob('*/receipt.json')):
        require(receipt.resolve()==receipt, 'Indirect cold receipt')
        record=load(receipt)
        if record.get('schema')!='omc-cold-tree/1':continue
        require(record.get('status') in ('VERIFIED','RETIRING',TERMINAL),'Unknown cold receipt phase')
        if record['status']==TERMINAL:continue
        source=Path(record['source'])
        key=hashlib.sha256(os.fsencode(source)).hexdigest()
        require(source.parent==LEGACY and re.fullmatch(r'tmp[a-zA-Z0-9_]{8}',source.name) and
                receipt==area/key/'receipt.json' and receipt.resolve()==receipt and
                record['destination']==str(area/key/'payload'), 'Cold receipt routes differ')
        pending.append((source,record))
    return pending


def physical_sample(uid, sample):
    observed=sample.get('observed_at')
    size=sample.get('capacity_bytes')
    usage=sample.get('used_bytes_estimate')
    if (sample.get('pool_uuid')!=uid or type(observed) not in (int,float) or not math.isfinite(observed)
            or type(size) is not int or size<=0 or type(usage) is not int or usage<0):
        return None
    return {'pool_uuid':uid,'observed_at':observed,'capacity_bytes':size,'used_bytes_estimate':usage}


def effect_readback(area, uid, sample, apply):
    """Attribute only net change between two comparable pool samples to the measurement interval."""
    for receipt in sorted(area.glob('*/receipt.json')):
        require(receipt.resolve()==receipt, 'Indirect cold receipt')
        record=load(receipt)
        if (record.get('schema')!='omc-cold-tree/1' or record.get('status')!=TERMINAL or
                'pool_before' not in record or 'pool_readback' in record):continue
        with (receipt.parent/'lock').open('rb') as lock:
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
            record=load(receipt)
            if record.get('status')!=TERMINAL or 'pool_readback' in record:continue
            source=Path(record['source'])
            key=hashlib.sha256(os.fsencode(source)).hexdigest()
            require(source.parent==LEGACY and receipt==area/key/'receipt.json' and receipt.resolve()==receipt
                    and record['destination']==str(receipt.parent/'payload'), 'Physical readback route differs')
            before=physical_sample(uid,record['pool_before'])
            after=physical_sample(uid,sample) if sample.get('status') in ('OBSERVED','PRESSURE') else None
            require(before is not None,'Physical baseline binding differs')
            if after is None or after['observed_at']<=max(before['observed_at'],record['finished_at']):
                return {'status':'AWAITING_PHYSICAL_SAMPLE','pool':uid,'recovery_step':'HOLD_UNOBSERVED'}
            if before['capacity_bytes']!=after['capacity_bytes']:
                outcome={'status':'CAPACITY_CHANGED','recovery_step':'HOLD_UNOBSERVED'}
            else:
                net=before['used_bytes_estimate']-after['used_bytes_estimate']
                outcome={'status':'PHYSICAL_EFFECT_OBSERVED','net_pool_bytes_released':net,
                         'recovery_step':recovery_decision(pool_data_shortfall(sample),stalled=net<=0)}
            evidence={**outcome,'operation':key,'before':before,'after':after}
            if apply:atomic(receipt,{**record,'pool_readback':evidence})
            return evidence
    return None


def cycle(catalog_path, apply):
    from scripts import program_launch, launch_pool
    catalog=program_launch.validate(program_launch.load(catalog_path))
    pools=launch_pool.status(catalog)['pools']
    registered=catalog['nodes']['pve']['observed_pool']['pool_uuid']
    sample=pools[registered]
    shortfall=pool_data_shortfall(sample)
    area=mount_binding() if COLD.is_mount() else None
    pending=pending_relocations(area) if area is not None else []
    guard=guest_backup.probe('proxmox',*guest_backup.CT307) if shortfall or pending else {'status':'CLEAR'}
    step=recovery_decision(shortfall,pending=bool(pending),guest_state=guard['status'])
    if guard['status']!='CLEAR':
        return {'status':step,'recovery_step':step,'pool':registered,'guest_guard':guard}
    if step=='RECONCILE_SAME_OPERATION':
        # An unpublished copy must not start a new switch after the pressure has passed.
        # Prefer published switches so an idle unpublished copy cannot starve them.
        source,record=next(((p,r) for p,r in pending if p.is_symlink()),pending[0])
        if not source.is_symlink():
            require(record['status']=='VERIFIED','Published retirement lost its source redirect')
            st=source.stat()
            require((st.st_dev,st.st_ino)==(record['source_dev'],record['source_inode']),
                    'Unpublished relocation source identity changed')
            if shortfall is not True:
                return {'status':'HOLD_BEFORE_SWITCH','recovery_step':step,'pool':registered,'source':str(source)}
        if not apply:return {'status':record['status'],'recovery_step':step,'pool':registered,'source':str(source)}
        return relocate(source,True)
    if area is not None:
        effect=effect_readback(area,registered,sample,apply)
        if effect is not None:return effect
    if step!='EVALUATE_OWNER_STEP':
        return {'status':'NO_DATA_PRESSURE' if step=='TARGET_SATISFIED' else step,
                'pool':registered,'recovery_step':step}
    parent=LEGACY
    require(parent.resolve()==parent and parent.stat().st_uid==os.getuid(),'Unexpected legacy temp owner')
    candidates=[]
    for path in parent.iterdir():
        if re.fullmatch(r'tmp[a-zA-Z0-9_]{8}',path.name):
            info=path.lstat()
            if stat.S_ISDIR(info.st_mode) and info.st_nlink>2 and time.time()-info.st_mtime>=86400:
                candidates.append((info.st_nlink,path))
    if area is None:area=mount_binding()
    state_path=area/'scratch-scan.json'
    cursor=json.loads(state_path.read_bytes()) if state_path.exists() else None
    ordered=sorted(candidates,key=lambda row:(-row[0],row[1].name))
    if cursor is not None:
        key=cursor['sort_key']
        require(isinstance(key,list) and len(key)==2 and type(key[0]) is int and isinstance(key[1],str),
                'Unexpected scan cursor')
        after=[r for r in ordered if (-r[0],r[1].name)>tuple(key)]
        ordered=after+ordered[:len(ordered)-len(after)]
    examined=0
    for links,path in ordered[:16]:
        examined+=1
        if apply: atomic(state_path,{'sort_key':[-links,path.name]})
        try: scratch_scope(path)
        except (ValueError,sqlite3.Error): continue
        if inventory(path,content=False)['bytes'] >= 16*1024**2:
            before=physical_sample(registered,sample)
            if before is None:return {'status':'HOLD_UNOBSERVED','pool':registered}
            return relocate(path,apply,pool_before=before)
    return {'status':'NO_ELIGIBLE_DATA_IN_SAMPLE' if len(candidates)>examined else 'NO_ELIGIBLE_DATA',
            'pool':registered,'candidates_examined':examined,'candidates_total':len(candidates)}



if __name__=='__main__':
    from scripts.program_launch import DEFAULT
    parser=argparse.ArgumentParser(description=__doc__)
    group=parser.add_mutually_exclusive_group(required=True)
    group.add_argument('source',type=Path,nargs='?')
    group.add_argument('--cycle',action='store_true')
    parser.add_argument('--catalog',type=Path,default=DEFAULT)
    parser.add_argument('--apply',action='store_true')
    args=parser.parse_args()
    print(json.dumps(cycle(args.catalog,args.apply) if args.cycle else relocate(args.source,args.apply)),flush=True)
