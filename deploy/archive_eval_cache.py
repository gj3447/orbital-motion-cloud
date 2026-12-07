"""Offload reconstructible cache entries on the idle HOH evaluation owner to CT307's private HDD."""
import argparse
import fcntl
import gzip
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from scripts import cluster_owner, program_launch as launch
from deploy.relocate_cold_tree import COLD, mount_binding
from scripts.resource_judgment import recovery_decision, retained_shortfall

OWNER = 'inspect-eval-01'
# The two source reads use an identical, stable tar format, including an inventory of names.
REMOTE = r"""
import os,sys,json,pathlib,hashlib,fcntl,re,subprocess,shutil,stat,time
from contextlib import ExitStack
def check(ok,msg):
    if not ok: raise ValueError(msg)
r=json.loads(sys.argv[1])
root=pathlib.Path('/var/lib/omc-hoh-worker')
cache=root/'workspace/cache/hoh-acceptance'
with ExitStack() as stack:
    locks=[stack.enter_context((root/n).open('a')) for n in ('owner.lock','stage.lock')]
    deadline=time.monotonic()+180
    while True:
        try:
            for f in locks: fcntl.flock(f,fcntl.LOCK_EX|fcntl.LOCK_NB)
            break
        except BlockingIOError:
            for f in locks: fcntl.flock(f,fcntl.LOCK_UN)
            check(time.monotonic()<deadline,'Owner storage operation still active')
            time.sleep(2)
    data=(root/'owner.json').read_bytes()
    p=json.loads(data)
    check(hashlib.sha256(data).hexdigest()==r['policy'] and p['root']==str(root) and p['enabled'] is True
          and p['host_uid']=='host:inspect-eval-01' and p['cache_root']==str(cache.parent)
          and hashlib.sha256(pathlib.Path(p['runner']).read_bytes()).hexdigest()==r['runner']
          and hashlib.sha256(pathlib.Path('/proc/self/exe').read_bytes()).hexdigest()==p['python_sha256'],
          'Owner changed')
    check(all(json.loads(f.read_bytes())['status'] in ('SUCCEEDED','FAILED','CANCELLED')
              for f in (root/'runs').glob('*/run.json')),'Busy owner')
    check(cache.resolve()==cache, 'Indirect cache')
    def sync_directory(path):
        fd=os.open(path,os.O_DIRECTORY)
        try: os.fsync(fd)
        finally: os.close(fd)
    def allowed(name):
        return re.fullmatch(r'runtime-[0-9a-f]{20}|browser-[0-9.]+-axe-[0-9.]+/(apt|debs)|npm/_cacache|cache/(?:npm|native-npm|npm-native)/_cacache',name)
    if r['mode']=='staged':
        import runpy,tarfile
        native=runpy.run_path(p['runner'])
        digest=r['archive_sha256']
        check(re.fullmatch('[0-9a-f]{64}',digest),'Invalid stage digest')
        path=native['archive_path'](p,digest)
        check(path.is_file() and not path.is_symlink() and
              native['archive_identity'](path,p['max_archive_bytes'])[0]==digest,'Staged input differs')
        with tarfile.open(path,'r|*') as stream:
            matches=[]
            for member in stream:
                if member.name=='hoh-acceptance.json':
                    check(not matches and member.isfile() and member.size<=256*1024,'Invalid HOH descriptor')
                    matches.append(json.load(stream.extractfile(member)))
            check(len(matches)==1 and matches[0].get('schema')=='hoh/cluster-acceptance@1' and
                  matches[0].get('applicationCommit')==r['revision'],'Application revision or schema differs')
        print(json.dumps({'verified':True,'archive_sha256':digest,'revision':r['revision']}))
    elif r['mode']=='retirement-intent':
        sha=r['sha256'];name=r['name']
        check(allowed(name) and re.fullmatch('[0-9a-f]{64}',sha),'Invalid archive identity')
        journal=root/('cold-cache-'+sha+'.json')
        if journal.exists():
            entry=json.loads(journal.read_bytes())
            check(entry['entry']==name and entry['sha256']==sha,'Retirement receipt differs')
        if not journal.exists():
            check(not os.path.lexists(cache/('.omc-archive-'+sha)), 'Unaccounted retirement directory')
        print(json.dumps({'entry':name,'sha256':sha,'intent':journal.exists()}))
    elif r['mode']=='measure':
        import runpy
        used=runpy.run_path(p['runner'])['retained_bytes'](p)
        print(json.dumps({'retained':used,'limit':p['max_retained_bytes']}))
    elif r['mode']=='list':
        choices=[p for p in cache.glob('runtime-*') if p.is_dir() and p.resolve()==p and allowed(p.name)]
        for p in cache.glob('browser-*-axe-*'):
            if not (p/'complete.json').is_file():continue
            choices.extend(q for q in (p/'apt',p/'debs') if q.is_dir() and q.resolve()==q)
        ids=[(str(path.relative_to(cache)),path) for path in choices]
        for name in ('npm/_cacache','cache/npm/_cacache','cache/native-npm/_cacache','cache/npm-native/_cacache'):
            base=cache.parent.parent if name.startswith('cache/') else cache
            downloads=base/name
            if (downloads.resolve()==downloads and (downloads/'content-v2').is_dir() and
                    (downloads/'index-v5').is_dir()):
                ids.append((name,downloads))
        ids.sort(key=lambda item:(item[1].name.startswith('runtime-'),item[1].stat().st_mtime,item[0]))
        print(json.dumps([name for name,_ in ids]))
    else:
        name=r['name']
        check(allowed(name),'Unknown cache entry')
        base=cache.parent.parent if name.startswith('cache/') else cache
        path=base/name
        replay=False
        if r['mode'] in ('retire','resume-retire'):
            sha=r['sha256']
            check(re.fullmatch('[0-9a-f]{64}',sha),'Invalid archive hash')
            parked=cache/('.omc-archive-'+sha)
            journal=root/('cold-cache-'+sha+'.json')
            if r['mode']=='resume-retire':check(journal.is_file(),'Native retirement intent is missing')
            if journal.exists():
                entry=json.loads(journal.read_bytes())
                check(entry['entry']==name and entry['sha256']==sha,'Retirement receipt differs')
                complete=entry.get('status')=='ARCHIVED'
                check(not complete or not os.path.lexists(parked),'Completed retirement still has a parked directory')
                if complete:
                    print(json.dumps({'status':'ARCHIVED','entry':name,'sha256':sha}))
                    sys.exit(0)
                replay=(parked.exists() or not path.exists() or
                        (path.lstat().st_dev,path.lstat().st_ino)!=(entry['device'],entry['inode']))
                if not replay and r['mode']=='resume-retire':
                    check(entry.get('source_ctime_ns')==path.lstat().st_ctime_ns,'Unconfirmed original cache generation')
                if parked.exists():
                    check(parked.lstat().st_ino==entry['inode'] and parked.stat().st_dev==entry['device'],
                          'Retirement directory changed')
            else: check(not parked.exists(),'Unverified retirement directory')
        if not replay:
            check(path.is_dir() and path.resolve()==path and path.stat().st_dev==cache.stat().st_dev,
                  'Cache binding differs')
            if name.endswith('/_cacache'):
                check((path/'content-v2').is_dir() and (path/'index-v5').is_dir(),'Unknown npm download cache')
            elif '/' in name: check((path.parent/'complete.json').is_file(),'Browser installation unfinished')
            else: check((path/'bundle.json').is_file(),'Missing sealed runtime manifest')
        argv=['tar','--sort=name','--format=pax','--pax-option=exthdr.name=%d/PaxHeaders/%f,delete=atime,delete=ctime',
              '--acls','--xattrs','--numeric-owner','--one-file-system','-C',str(base),'-cf','-',name]
        if r['mode']=='copy':
            subprocess.run(argv,check=True)
        elif r['mode'] in ('retire','resume-retire'):
            if not replay:
                with subprocess.Popen(argv,stdout=subprocess.PIPE) as child:
                    found=hashlib.file_digest(child.stdout,'sha256').hexdigest()
                    check(child.wait()==0 and found==sha,'Source changed since verified archive')
                meta=path.stat()
                if not journal.exists():
                    import tempfile
                    entry={'entry':name,'sha256':sha,'device':meta.st_dev,'inode':meta.st_ino,
                           'source_ctime_ns':meta.st_ctime_ns,'status':'INTENT'}
                    with tempfile.NamedTemporaryFile(dir=root) as f:
                        f.write(json.dumps(entry).encode());f.flush();os.fsync(f.fileno())
                        os.link(f.name,journal)
                sync_directory(root)
                path.rename(parked)
            # The original name and the parked name can be in different directories.
            sync_directory(path.parent)
            sync_directory(cache)
            if parked.exists(): shutil.rmtree(parked)
            sync_directory(cache)
            if entry.get('status')!='ARCHIVED':
                import tempfile
                with tempfile.NamedTemporaryFile(dir=root,delete=False) as f:
                    temp=pathlib.Path(f.name)
                    f.write(json.dumps({**entry,'status':'ARCHIVED'}).encode());f.flush();os.fsync(f.fileno())
                try:
                    os.replace(temp,journal)
                    sync_directory(root)
                finally: temp.unlink(missing_ok=True)
            # This enrolled runner invalidates the same cached sample after native compaction.
            # Its next admission still measures and enforces the entire retained workspace.
            (root/'storage-accounting.json').unlink(missing_ok=True)
            print(json.dumps({'status':'ARCHIVED','entry':name,'sha256':sha}))
        else:raise ValueError('Unknown archive operation')
"""


def remote(node, mode, **fields):
    request={'mode':mode,'policy':node['policy_sha256'],'runner':node['runner_sha256'],**fields}
    return launch.remote(node,['sudo','-n','/usr/bin/python3','-I','-c',REMOTE,json.dumps(request)])


def save_entry(node, name, folder):
    launch.require(shutil.disk_usage(folder).free >= 4*1024**3,'Cold disk reserve')
    fd,tmp=tempfile.mkstemp(dir=folder)
    try:
        digest=hashlib.sha256();size=0
        with os.fdopen(fd,'wb') as out, gzip.GzipFile(fileobj=out,mode='wb',compresslevel=1,mtime=0) as zipped:
            with subprocess.Popen(remote(node,'copy',name=name),stdout=subprocess.PIPE) as child:
                try:
                    while chunk:=child.stdout.read(1024**2):
                        size+=len(chunk)
                        launch.require(size<=2*1024**3,'Cache archive bound')
                        digest.update(chunk);zipped.write(chunk)
                finally:
                    child.stdout.close()
                launch.require(child.wait()==0,'Remote archive failed')
        sha=digest.hexdigest(); dest=folder/(sha+'.tar.gz')
        with gzip.open(tmp,'rb') as stream:
            launch.require(hashlib.file_digest(stream,'sha256').hexdigest()==sha,'Archive readback differs')
        with open(tmp,'rb') as stream:os.fsync(stream.fileno())
        os.replace(tmp,dest)
        record={'node':OWNER,'entry':name,'sha256':sha,'bytes':size,'archive':dest.name,
                'policy_sha256':node['policy_sha256'],'status':'VERIFIED_COPY'}
        receipt=folder/(sha+'.json')
        launch.atomic(receipt,record)
        result=json.loads(subprocess.check_output(remote(node,'retire',name=name,sha256=sha),timeout=360))
        launch.require(result=={'status':'ARCHIVED','entry':name,'sha256':sha},'Retirement readback differs')
        launch.atomic(receipt,{**record,'status':'ARCHIVED'})
        return record
    finally:Path(tmp).unlink(missing_ok=True)


def pending_copies(folder):
    pending=[]
    for receipt in sorted(folder.glob('*.json')):
        record=launch.load(receipt)
        phase=record.get('status')
        launch.require(phase in ('COPY_ONLY','ARCHIVED','VERIFIED_COPY'), 'Unknown archive receipt phase')
        if phase=='VERIFIED_COPY':
            sha=record.get('sha256')
            launch.require(isinstance(sha,str) and re.fullmatch('[0-9a-f]{64}',sha) and receipt.name==sha+'.json'
                           and record.get('archive')==sha+'.tar.gz' and record.get('node')==OWNER,
                           'Invalid archive receipt')
            pending.append((receipt,record))
    return pending


def reconcile_copy(node, folder, receipt, record):
    """Close the old intent under the caller's archive lock; a verified copy alone preserves the source."""
    sha=record['sha256']
    launch.require(record['policy_sha256']==node['policy_sha256'], 'Pending archive owner policy changed')
    payload=folder/record['archive']
    launch.require(payload.resolve()==payload and payload.is_file(), 'Indirect or missing verified archive')
    with gzip.open(payload,'rb') as stream:
        launch.require(hashlib.file_digest(stream,'sha256').hexdigest()==sha,'Stored archive changed')
    key={'name':record['entry'],'sha256':sha}
    original={'entry':record['entry'],'sha256':sha}
    intent=json.loads(subprocess.check_output(remote(node,'retirement-intent',**key),timeout=240))
    launch.require(type(intent.get('intent')) is bool and intent=={**original,'intent':intent['intent']},
                   'Native retirement identity differs')
    status='COPY_ONLY'
    if intent['intent']:
        result=json.loads(subprocess.check_output(remote(node,'resume-retire',**key),timeout=360))
        launch.require(result=={**original,'status':'ARCHIVED'},'Retirement readback differs')
        status='ARCHIVED'
    launch.atomic(receipt,{**record,'status':status})
    return status


def settle_pending(node, apply):
    # Healthy admission can use its own native counter while cold storage is offline.
    if not COLD.is_mount():
        return {'store':'OFFLINE','pending':[]}
    folder=mount_binding()/'eval-ci-cache'
    launch.require(folder.resolve()==folder,'Indirect archive root')
    pending=pending_copies(folder)
    if pending and apply:
        with (folder/'lock').open('a') as lock:
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
            for receipt,record in pending_copies(folder):
                reconcile_copy(node,folder,receipt,record)
        pending=pending_copies(folder)
    return {'store':'OBSERVED','pending':[record['sha256'] for _,record in pending]}


def archive(catalog_path, apply, required_bytes=None):
    registry=launch.validate(launch.load(catalog_path))
    node=registry['nodes'][OWNER]
    launch.require(node['ssh']==[OWNER] and node['uid']=='host:inspect-eval-01' and node['authority']=='Dimension Walker',
                   'Private evaluation owner required')
    cluster_owner.query(node)
    needed=registry['programs']['hoh-ci-acceptance']['max_disk_bytes']
    if required_bytes is not None:
        launch.require(type(required_bytes) is int and 0 <= required_bytes <= needed, 'Invalid archive target')
        needed=required_bytes
    def measured():
        return json.loads(subprocess.check_output(remote(node,'measure'),timeout=270))
    def decide(sample, **evidence):
        return recovery_decision(retained_shortfall(sample,needed),**evidence)
    pending=settle_pending(node,False)
    if recovery_decision(None,pending=bool(pending['pending']))=='RECONCILE_SAME_OPERATION':
        if not apply:return {'status':'RECONCILE_SAME_OPERATION',**pending}
        settle_pending(node,True)
    before=measured()
    first=decide(before)
    if first=='TARGET_SATISFIED':return {'status':'CAPACITY_AVAILABLE',**before}
    if first=='HOLD_UNOBSERVED':return {'status':first}
    if apply and catalog_path is not None and (Path(catalog_path).parent/'eval-checkout-tier.json').exists():
        from deploy import eval_checkout_tier as tier
        try:
            moved=tier.recover(Path(catalog_path),True,requested=required_bytes)
        except tier.OwnerBusy:
            return {'status':'WAIT_OWNER_IDLE'}
        except tier.ColdUnavailable:
            moved={'status':'COLD_UNAVAILABLE'}
        if moved['status']=='CAPACITY_AVAILABLE':
            return {'status':'CAPACITY_AVAILABLE','before':before,'after':moved['after'],
                    'tiered_checkouts':len(moved['checkouts']),'sealed_input_aliases':len(moved['input_aliases'])}
    if apply:
        from deploy import share_eval_browsers
        shared=share_eval_browsers.execute(node,True)
        if shared:
            sample=measured()
            if decide(sample)=='TARGET_SATISFIED':return {'status':'CAPACITY_AVAILABLE','shared':shared,'before':before,'after':sample}
    folder=mount_binding()/'eval-ci-cache'
    if apply: folder.mkdir(exist_ok=True,mode=0o700)
    launch.require(folder.resolve()==folder,'Indirect archive root')
    entries=json.loads(subprocess.check_output(remote(node,'list'),timeout=210))
    if not apply:
        return {'status':'ARCHIVE_REQUIRED','eligible':entries,**before}
    with (folder/'lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        for receipt,record in pending_copies(folder):
            reconcile_copy(node,folder,receipt,record)
        sample=measured()
        completed=[]
        entries=json.loads(subprocess.check_output(remote(node,'list'),timeout=210))
        for name in entries[:16]:
            decision=decide(sample)
            if decision=='TARGET_SATISFIED':break
            if decision=='HOLD_UNOBSERVED':return {'status':decision,'archives':len(completed)}
            launch.require(sum(r['bytes'] for r in completed) < 8*1024**3,'Archive round budget reached')
            completed.append(save_entry(node,name,folder))
            previous=sample
            sample=measured()
            lack=retained_shortfall(sample,needed)
            stalled=lack is True and sample['limit']-sample['retained']<=previous['limit']-previous['retained']
            decision=recovery_decision(lack,stalled=stalled)
            if decision in ('HOLD_UNOBSERVED','HOLD_NO_PROGRESS'):
                return {'status':decision,'archives':len(completed),'before':before,'after':sample}
        return {'status':'CAPACITY_AVAILABLE' if decide(sample)=='TARGET_SATISFIED' else 'NO_ELIGIBLE_CAPACITY',
                'archives':len(completed),'before':before,'after':sample}


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--catalog',type=Path,default=launch.DEFAULT)
    parser.add_argument('--apply',action='store_true')
    args=parser.parse_args()
    print(json.dumps(archive(args.catalog,args.apply)))
