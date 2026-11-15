"""Capture changing source files separately from their historical declared hashes."""
import hashlib
from pathlib import Path, PurePosixPath
import subprocess
import time
import uuid
from urllib.parse import quote

from scripts.ailab_import import atomic, digest, now, read, safe_error
from scripts.ailab_assets import asset_plan, through_host

SQLITE_BACKUP = r'''
import json,sqlite3,sys,time
source=sqlite3.connect(sys.argv[1],uri=True,timeout=5)
size=source.execute('PRAGMA page_size').fetchone()[0]
limit=int(sys.argv[3]); end=time.monotonic()+60
if source.execute('PRAGMA page_count').fetchone()[0]*size>limit:
    raise RuntimeError('SNAPSHOT_BYTE_LIMIT')
destination=sqlite3.connect(sys.argv[2])
def progress(status,remaining,total):
    if time.monotonic()>end or total*size>limit:
        raise RuntimeError('SNAPSHOT_BUDGET')
try:
    source.backup(destination,pages=128,progress=progress,sleep=0.01)
    destination.execute('PRAGMA journal_mode=DELETE')
    if destination.execute('PRAGMA quick_check').fetchall()!=[('ok',)]:
        raise RuntimeError('SQLITE_SNAPSHOT_CHECK_FAILED')
finally:
    destination.close();source.close()
print(json.dumps({'consistency':'SQLITE_ONLINE_BACKUP_AND_QUICK_CHECK','source_open_mode':'ro'}))
'''


def capture_current(importer, names=None, asset_ids=None, budget=256 * 1024**2):
    used, captured, failures = 0, [], []
    for asset in asset_plan(importer):
        if names and asset['repository'] not in names and asset['repository'].split('/')[-1] not in names:
            continue
        if asset_ids and asset['asset_id'] not in asset_ids:
            continue
        state_path=importer.root/'asset-state'/(asset['key']+'.json')
        state=read(state_path,{})
        mismatches=state.get('mismatches',[])
        if not mismatches or not asset['source'] or asset['source_platform']!='posix':
            continue
        for item in mismatches:
            name=item['path']; source=asset['source'] if set(asset['files'])=={''} else str(PurePosixPath(asset['source'])/name)
            directory=importer.root/'data'/asset['key']/asset['version']/'current'
            directory.mkdir(parents=True,exist_ok=True,mode=0o700)
            temporary=directory/(uuid.uuid4().hex+'.partial')
            remote_export=None
            try:
                if PurePosixPath(source).suffix.lower() in ('.sqlite','.sqlite3','.db'):
                    remote_dir='/var/tmp/kjra-scratch/omc-ailab-current'
                    importer.remote.run(through_host(asset,['install','-d','-m','700',remote_dir]))
                    remote_export=remote_dir+'/'+uuid.uuid4().hex+'.sqlite'
                    uri='file:'+quote(source,safe='/')+'?mode=ro'
                    importer.remote.run(through_host(asset,['python3','-c',SQLITE_BACKUP,uri,remote_export,str(budget-used)]),timeout=90)
                    length=int(importer.remote.run(through_host(asset,['stat','-Lc','%s',remote_export])))
                    copy_source=remote_export
                    proof='SQLITE_ONLINE_BACKUP_AND_QUICK_CHECK'
                    before=importer.remote.run(through_host(asset,['sha256sum','--',remote_export])).decode().split()[0]
                else:
                    before=importer.remote.run(through_host(asset,['sha256sum','--',source])).decode().split()[0]
                    length=int(importer.remote.run(through_host(asset,['stat','-Lc','%s',source])))
                    copy_source=source;proof='SOURCE_SHA256_BEFORE_COPY_AFTER'
                if used+length>budget:
                    raise ValueError('CURRENT_CAPTURE_BYTE_BUDGET')
                importer.remote.stream(through_host(asset,['cat','--',copy_source]),temporary,limit=length+1,timeout=180)
                sha=digest(temporary)
                if temporary.stat().st_size!=length:
                    raise ValueError('CURRENT_CAPTURE_SIZE_MISMATCH')
                if before:
                    after=importer.remote.run(through_host(asset,['sha256sum','--',copy_source])).decode().split()[0]
                    if before!=sha or after!=sha:
                        raise ValueError('SOURCE_CHANGED_DURING_CAPTURE')
                target=directory/(sha+PurePosixPath(source).suffix)
                if target.exists():temporary.unlink()
                else:temporary.chmod(0o400);temporary.replace(target)
                record={'file':name,'path':str(target),'sha256':sha,'bytes':length,'source':source,'source_host':asset['source_host'],
                        'observed_at':now(),'consistency':proof,'authority':'SYSTEM_OBSERVATION',
                        'declared_sha256':item['expected_sha256'],'declared_version':asset['version'],
                        'comparison':'MATCH' if sha==item['expected_sha256'] else 'DIFFERENT_FROM_DECLARATION'}
                state.setdefault('current_captures',{})[name]=record
                atomic(state_path,state)
                captured.append({'repository':asset['repository'],'asset':asset['asset_id'],**record});used+=length
            except (OSError,ValueError,subprocess.SubprocessError) as exc:
                failures.append({'asset':asset['asset_id'],'file':name,'error':safe_error(exc)})
            finally:
                if remote_export:
                    # Only this invocation's new export is removed; the live DB is read-only.
                    importer.remote.run(through_host(asset,['rm','-f','--',remote_export]))
    return {'files_captured':len(captured),'bytes_captured':used,'files':captured,'failures':failures}
