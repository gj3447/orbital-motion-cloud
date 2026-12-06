"""Rehash retained originals and restore named assets without contacting the source."""
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import shutil
import sqlite3
import subprocess
import tarfile
import time
import uuid

from scripts.ailab_import import allowed_path, atomic, digest, now, read, safe_error
from scripts.resource_judgment import verdict
from scripts.ailab_assets import asset_plan
from scripts.ailab_history import FULL_FSCK_TIMEOUT_SECONDS, history_command


def verify_retained_archive(path, sha256, size, *, tick=lambda: None, on_bytes=lambda amount: None):
    """Check the complete tar bytes and every member in one bounded forward read."""
    path = Path(path)
    before = path.stat()
    identity = lambda st: (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)
    if before.st_size != size:
        raise ValueError('STORED_FILE_HASH_OR_SIZE_MISMATCH: '+str(path))
    archive_hash = hashlib.sha256()
    consumed = 0
    members = {}
    with path.open('rb') as raw:
        if identity(os.fstat(raw.fileno())) != identity(before):
            raise ValueError('ARCHIVE_CHANGED_DURING_VERIFICATION')

        class Reader:
            def read(self, amount):
                nonlocal consumed
                tick()
                chunk = raw.read(amount)
                archive_hash.update(chunk)
                consumed += len(chunk)
                on_bytes(len(chunk))
                return chunk

        reader = Reader()
        with tarfile.open(fileobj=reader, mode='r|', bufsize=1024*1024) as tar:
            for member in tar:
                tick()
                if not member.isfile() or not allowed_path(member.name) or member.name in members:
                    raise ValueError('UNSAFE_OR_DUPLICATE_ARCHIVE_MEMBER')
                member_hash = hashlib.sha256()
                with tar.extractfile(member) as stream:
                    for chunk in iter(lambda: stream.read(1024*1024), b''):
                        tick()
                        member_hash.update(chunk)
                members[member.name] = {'sha256': member_hash.hexdigest(), 'bytes': member.size}
        # Tar iteration stops at its end marker. Include all padding/trailing
        # bytes in the outer digest, including bytes already buffered by tar.
        while reader.read(1024*1024):
            pass
        if identity(os.fstat(raw.fileno())) != identity(before) or identity(path.stat()) != identity(before):
            raise ValueError('ARCHIVE_CHANGED_DURING_VERIFICATION')
    if verdict('import', {'size_matches': consumed == size,
                          'digest_matches': archive_hash.hexdigest() == sha256}) != 'ACCEPT_ARCHIVE':
        raise ValueError('STORED_FILE_HASH_OR_SIZE_MISMATCH: '+str(path))
    return members


def expected_files(asset, state=None):
    if set(asset['files']) != {''}: return asset['files']
    # Alternate source locators can spell the same single hashed file differently.
    # Its immutable retained name belongs to the capture, not today's route.
    names=(state or {}).get('verified_files',[])
    name=names[0] if len(names)==1 else PurePosixPath(asset['source']).name
    if not allowed_path(name): raise ValueError('UNSAFE_CAPTURED_ASSET_NAME')
    return {name:asset['files']['']}


def snapshot_signature(importer):
    # Volatile refresh timestamps do not invalidate unchanged content receipts.
    rows = []
    for repo in importer.inventory['repos']:
        c = importer.state(repo)['components']
        rows.append((repo['id'], c.get('history', {}).get('version'),
                     c.get('source', {}).get('commit'),
                     [(k, v.get('sha256'), v.get('status')) for k, v in sorted(c.get('metadata', {}).get('endpoints', {}).items())],
                     c.get('extras', {}).get('discussions', {}).get('sha256'),
                     c.get('extras', {}).get('release_assets', {}).get('files', []),
                     c.get('extras', {}).get('wiki', {}).get('version')))
    for a in asset_plan(importer):
        s = read(importer.root/'asset-state'/(a['key']+'.json'), {})
        rows.append((a['key'], a['version'], s.get('verified_files', []),
                     [(x['path'], x['sha256']) for x in s.get('archives', [])],
                     [(n, x['sha256']) for n, x in sorted(s.get('current_captures', {}).items())]))
    for name in ('lfs/index.json', 'dependencies/index.json'):
        value = read(importer.root/name, {})
        rows.append(value.get('objects', value.get('bindings', [])))
    return hashlib.sha256(json.dumps(rows, sort_keys=True).encode()).hexdigest()


def verify_local_captures(importer):
    """Recheck the separately acquired worktree and service exports."""
    from scripts.ailab_worktrees import verify_snapshot
    checked=0;errors=[];bytes_hashed=0;git_checked=set();refs_checked=0
    signatures={name:digest(importer.root/name) for name in ('worktrees/index.json','databases/index.json') if (importer.root/name).is_file()}
    for name,field in [('worktrees/index.json','worktrees'),('databases/index.json','captures')]:
        for key,record in read(importer.root/name,{}).get(field,{}).items():
            if record.get('status')!='VERIFIED':continue
            path=record.get('archive') if field=='worktrees' else record.get('path')
            try:
                if field=='worktrees':
                    base=history_command(record)
                    for ref,sha in [(record['git_ref'],record['head']),*([(record['snapshot_git_ref'],record['snapshot_head'])] if record.get('snapshot_git_ref') else [])]:
                        actual=subprocess.run([*base,'rev-parse','--verify',ref],capture_output=True,check=True,timeout=30).stdout.decode().strip()
                        if actual!=sha:raise ValueError('WORKTREE_BASELINE_REF_MISMATCH')
                        refs_checked+=1
                    if record['git_directory'] not in git_checked:
                        subprocess.run([*base,'fsck','--connectivity-only','--no-dangling'],capture_output=True,check=True,timeout=120)
                        git_checked.add(record['git_directory'])
                if path:
                    if Path(path).stat().st_size!=record['bytes'] or digest(path)!=record['sha256']:
                        raise ValueError('LOCAL_CAPTURE_DIGEST_MISMATCH')
                    if field=='worktrees':verify_snapshot(path)
                for key in ('manifest','version_manifest'):
                    if record.get(key) and digest(record[key])!=record[key+'_sha256']:
                        raise ValueError('LOCAL_CAPTURE_MANIFEST_MISMATCH')
                checked+=1;bytes_hashed+=record.get('bytes',0)
            except (OSError,ValueError,tarfile.TarError,subprocess.SubprocessError) as exc:
                errors.append({'capture':key,'error':safe_error(exc)})
    if any(digest(importer.root/name)!=sha for name,sha in signatures.items()):errors.append({'error':'LOCAL_CAPTURE_INDEX_CHANGED_DURING_VERIFICATION'})
    report={'status':'VERIFIED' if not errors else 'FAILED','finished_at':now(),'captures':checked,'git_refs_checked':refs_checked,
            'bytes_hashed':bytes_hashed,'errors':errors,'index_signatures':signatures}
    atomic(importer.root/'local-verification.json',report)
    return report


def verify_store(importer, deadline=6600, retry_failures=False):
    start = time.monotonic()
    receipt = {'schema': 'omc-ailab-verification/1', 'started_at': now(), 'status': 'RUNNING',
               'signature': snapshot_signature(importer), 'checks': {}, 'errors': [], 'bytes_hashed': 0}
    retry=None
    if retry_failures:
        previous=read(importer.root/'verification.json',{})
        if previous.get('status')!='FAILED' or previous.get('signature')!=receipt['signature'] or any(x['kind']=='run' for x in previous.get('errors',[])):
            raise ValueError('NO_MATCHING_COMPLETED_VERIFICATION_TO_RETRY')
        retry={(e['kind'],e['name']) for e in previous['errors']}
        receipt.update(checks=previous['checks'],bytes_hashed=previous['bytes_hashed'],
                       previous_receipt_sha256=digest(importer.root/'verification.json'),
                       previous_completed_at=previous['finished_at'],mode='RECHECK_FAILED_UNITS_OF_UNCHANGED_CAPTURE')
        atomic(importer.root/'verification-previous.json',previous)
    atomic(importer.root/'verification.json', receipt)
    file_cache, git_cache, archive_cache = {}, set(), {}

    def tick():
        if time.monotonic()-start > deadline:
            raise TimeoutError('VERIFICATION_DEADLINE')

    def account_bytes(amount):
        receipt['bytes_hashed'] += amount

    def check_file(path, sha, length=None):
        tick(); path = Path(path)
        st = path.stat()
        # Physical identity also deduplicates blob links without repeatedly
        # resolving every NFS path component. ctime detects same-mtime rewrites.
        identity = lambda value: (value.st_dev, value.st_ino, value.st_size, value.st_mtime_ns, value.st_ctime_ns)
        key = identity(st)
        if key not in file_cache:
            value = digest(path)
            if identity(path.stat()) != key:
                raise ValueError('STORED_FILE_CHANGED_DURING_VERIFICATION: '+str(path))
            file_cache[key] = value; receipt['bytes_hashed'] += st.st_size
        if file_cache[key] != sha or length is not None and st.st_size != length:
            raise ValueError('STORED_FILE_HASH_OR_SIZE_MISMATCH: '+str(path))

    def check_git(history):
        tick(); base = history_command(history); path = history['git_directory']
        if path not in git_cache:
            subprocess.run([*base, 'fsck', '--full', '--no-dangling'], capture_output=True,
                           check=True, timeout=max(1, min(FULL_FSCK_TIMEOUT_SECONDS, deadline-(time.monotonic()-start))))
            git_cache.add(path)
        if history.get('manifest'):
            m = read(history['manifest'])
            if history.get('manifest_sha256'): check_file(history['manifest'], history['manifest_sha256'])
            if m.get('namespace'):
                raw = subprocess.run([*base, 'for-each-ref', '--format=%(objectname) %(refname)', m['namespace']],
                                     capture_output=True, check=True, text=True, timeout=30).stdout
                actual = {r.removeprefix(m['namespace']): sha for sha, r in (x.split(' ', 1) for x in raw.splitlines())}
                if actual != {r.removeprefix('refs/'): sha for r, sha in m['refs'].items()}:
                    raise ValueError('RETAINED_GIT_REFS_MISMATCH')
        if history.get('commit'):
            subprocess.run([*base, 'cat-file', '-e', history['commit']+'^{commit}'], capture_output=True, check=True, timeout=30)

    def unit(kind, name, fn):
        if retry is not None and (kind,name) not in retry: return
        tick()
        prior_errors = len(receipt['errors'])
        try:
            fn(); receipt['checks'][kind] = receipt['checks'].get(kind, 0)+1
        except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError, tarfile.TarError) as exc:
            receipt['errors'].append({'kind': kind, 'name': name, 'error': safe_error(exc)})
        # Small durable receipt makes interruption visible and permits diagnosis.
        if len(receipt['errors']) != prior_errors or sum(receipt['checks'].values()) % 100 == 0:
            atomic(importer.root/'verification.json', receipt)

    try:
        for repo in importer.inventory['repos']:
            c = importer.state(repo)['components']; name = repo['full_name']
            if c.get('history', {}).get('status') == 'VERIFIED':
                unit('git', name, lambda: check_git(c['history']))
            for key, item in c.get('metadata', {}).get('endpoints', {}).items():
                unit('metadata', name+':'+key, lambda: check_file(item['path'], item['sha256']))
            extra = c.get('extras', {})
            for item in [extra.get('discussions', {}), *extra.get('release_assets', {}).get('files', [])]:
                if item.get('path') and item.get('sha256'):
                    unit('extras', name, lambda: check_file(item['path'], item['sha256']))
            if extra.get('wiki', {}).get('status') == 'VERIFIED':
                unit('wiki', name, lambda: check_git(extra['wiki']))
            source = c.get('source', {})
            if source.get('status') == 'VERIFIED':
                manifest = Path(source['manifest'])
                for item in read(manifest)['files']:
                    unit('materialized_sources', name+':'+item['path'],
                         lambda: check_file(manifest.parent/'tree'/item['path'], item['sha256'], item['bytes']))
        for oid, item in read(importer.root/'lfs/index.json', {}).get('objects', {}).items():
            unit('lfs', oid, lambda: check_file(item['path'], oid, item['bytes']))
        for item in read(importer.root/'dependencies/index.json', {}).get('bindings', []):
            unit('dependencies', item['path'], lambda: check_git(item))
        print(json.dumps({'verification': 'git_and_metadata_checked', 'checks': receipt['checks']}), flush=True)
        for asset in asset_plan(importer):
            def check_asset():
                state = read(importer.root/'asset-state'/(asset['key']+'.json'), {})
                if not state.get('path') and not state.get('archives') and not state.get('current_captures'):
                    raise ValueError('ASSET_NOT_CAPTURED: '+asset.get('state','UNAVAILABLE'))
                expected = expected_files(asset,state); observed = {}
                for archive in state.get('archives', []):
                    key = (archive['path'], archive['sha256'], archive['archive_bytes'])
                    if key not in archive_cache:
                        archive_cache[key] = verify_retained_archive(
                            archive['path'], archive['sha256'], archive['archive_bytes'],
                            tick=tick, on_bytes=account_bytes)
                    for n in archive['files']:
                        if archive_cache[key].get(n) != expected.get(n):
                            raise ValueError('ARCHIVE_MEMBER_HASH_OR_SIZE_MISMATCH: '+n)
                        observed[n] = expected[n]
                for name, spec in expected.items():
                    current = state.get('current_captures', {}).get(name)
                    if current:
                        check_file(current['path'], current['sha256'], current['bytes'])
                        if Path(current['path']).suffix.lower() in ('.sqlite', '.sqlite3', '.db'):
                            with sqlite3.connect(Path(current['path']).resolve().as_uri()+'?mode=ro&immutable=1', uri=True) as db:
                                if db.execute('PRAGMA quick_check').fetchall() != [('ok',)]:
                                    raise ValueError('RETAINED_SQLITE_CHECK_FAILED')
                    elif name not in observed:
                        if not state.get('path'):
                            raise ValueError('ASSET_NOT_CAPTURED: '+asset.get('state','UNAVAILABLE'))
                        check_file(Path(state['path'])/name, spec['sha256'], spec['bytes'])
                receipt['checks']['data_files'] = receipt['checks'].get('data_files', 0)+len(expected)
            unit('assets', asset['repository']+':'+asset['asset_id'], check_asset)
            print(json.dumps({'verification': 'asset', 'asset': asset['asset_id'], 'checked': receipt['checks'].get('assets',0), 'errors': len(receipt['errors'])}), flush=True)
        if snapshot_signature(importer) != receipt['signature']:
            raise ValueError('COLLECTION_CHANGED_DURING_VERIFICATION')
        receipt.update(status='VERIFIED' if not receipt['errors'] else 'FAILED', finished_at=now())
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as exc:
        receipt.update(status='FAILED', finished_at=now())
        receipt['errors'].append({'kind': 'run', 'error': safe_error(exc)})
    atomic(importer.root/'verification.json', receipt)
    return receipt


def restore_asset(importer, repository, asset_id, filename=None, budget=1024**3, version='current'):
    assets = [a for a in asset_plan(importer) if a['repository'] in (repository, 'airobotics-ailab/'+repository) and a['asset_id'] == asset_id]
    if len(assets) != 1: raise ValueError('ASSET_NOT_UNIQUE_OR_NOT_FOUND')
    asset = assets[0]
    state = read(importer.root/'asset-state'/(asset['key']+'.json'), {})
    expected = expected_files(asset,state)
    names = [filename] if filename is not None else sorted(expected)
    if not names or any(n not in expected or not allowed_path(n) for n in names):
        raise ValueError('ASSET_FILE_NOT_FOUND_OR_UNSAFE')
    captures = state.get('current_captures', {}) if version == 'current' else {}
    total = sum(captures.get(n, expected[n])['bytes'] for n in names)
    if total > budget: raise ValueError('RESTORE_BYTE_BUDGET')
    # A new directory under native admission only. Never overwrite a user's tree.
    root = Path(os.environ['STORAGE_ARTIFACT_DIR'])/'restored'/uuid.uuid4().hex
    root.mkdir(parents=True, mode=0o700); files = []; handles = {}
    try:
        for name in names:
            spec = captures.get(name, expected[name]); target = root/name
            target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            if name in captures:
                source = open(spec['path'], 'rb'); origin = 'CURRENT_CAPTURE'
            elif name in state.get('verified_files', []) and (Path(state['path'])/name).is_file():
                source = open(Path(state['path'])/name, 'rb'); origin = 'DECLARED_FILE'
            else:
                archive = next((a for a in state.get('archives', []) if name in a['files']), None)
                if archive is None: raise ValueError('DECLARED_BYTES_UNAVAILABLE: '+name)
                if archive['path'] not in handles: handles[archive['path']] = tarfile.open(archive['path'], 'r:')
                tar = handles[archive['path']]; member = tar.getmember(name)
                if not member.isfile(): raise ValueError('RESTORE_NON_REGULAR_MEMBER')
                source = tar.extractfile(member); origin = 'DECLARED_ARCHIVE_MEMBER'
            h = hashlib.sha256(); length = 0
            with source, target.open('xb') as out:
                os.chmod(target, 0o600)
                for chunk in iter(lambda: source.read(1024*1024), b''):
                    length += len(chunk)
                    if length > spec['bytes']: raise ValueError('RESTORE_SIZE_OVERFLOW')
                    h.update(chunk); out.write(chunk)
            if length != spec['bytes'] or h.hexdigest() != spec['sha256']:
                raise ValueError('RESTORE_HASH_OR_SIZE_MISMATCH: '+name)
            files.append({'file': name, 'sha256': h.hexdigest(), 'bytes': length, 'origin': origin,
                          'declared_sha256': expected[name]['sha256']})
        result = {'status': 'VERIFIED', 'repository': asset['repository'], 'asset': asset_id,
                  'version': version, 'path': str(root), 'files': files, 'bytes': total, 'restored_at': now()}
        atomic(root.with_suffix('.receipt.json'), result)
        atomic(importer.root/'last-restore.json', result)
        return result
    except Exception:
        # This invocation owns this new UUID directory; original data is untouched.
        shutil.rmtree(root)
        raise
    finally:
        for handle in handles.values(): handle.close()
