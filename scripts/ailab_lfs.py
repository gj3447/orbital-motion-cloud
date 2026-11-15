"""Discover all captured LFS history and hydrate exact objects through Dell's native Git LFS."""
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
from scripts.ailab_import import GIB, allowed_path, atomic, digest, now, read, safe_error
from scripts.ailab_history import history_command


def inventory(importer):
    native_lfs = importer.config.get('git_lfs') or shutil.which('git-lfs') or str(Path.home() / '.local/bin/git-lfs')
    if not Path(native_lfs).is_file():
        raise ValueError('GIT_LFS_RUNTIME_MISSING')
    environment = {**os.environ, 'PATH': str(Path(native_lfs).parent) + os.pathsep + os.environ.get('PATH', '/usr/bin:/bin')}
    cached = read(importer.root / 'lfs/index.json', {})
    old = cached.get('repositories', {})
    repos, objects = {}, {}
    for repo in importer.inventory['repos']:
        h = importer.state(repo)['components'].get('history', {})
        if h.get('status') != 'VERIFIED':
            continue
        key = str(repo['id'])
        entry = old.get(key, {})
        if entry.get('history_version') != h['version']:
            result = subprocess.run([*history_command(h), 'lfs', 'ls-files', '--all', '--long', '--json'],
                                    capture_output=True, text=True, check=True, timeout=120, env=environment)
            files = json.loads(result.stdout).get('files') or []
            entry = {'repository': repo['full_name'], 'history_version': h['version'],
                     'files': [{k: f[k] for k in ('name', 'oid', 'size', 'oid_type')} for f in files]}
        repos[key] = entry
        for f in entry['files']:
            if f['oid_type'] != 'sha256' or not re.fullmatch('[0-9a-f]{64}', f['oid']) or not isinstance(f['size'], int) or f['size'] < 0:
                raise ValueError('INVALID_NATIVE_LFS_OBJECT')
            if f['oid'] in objects and objects[f['oid']]['bytes'] != f['size']:
                raise ValueError('LFS_SIZE_CONFLICT')
            path = importer.root / 'lfs/objects' / f['oid'][:2] / f['oid'][2:4] / f['oid']
            previous = cached.get('objects', {}).get(f['oid'], {})
            good = previous.get('status') == 'VERIFIED' and path.is_file() and path.stat().st_size == f['size']
            unavailable = previous.get('status') == 'UNAVAILABLE' and old.get(key, {}).get('history_version') == h['version']
            objects[f['oid']] = {**previous, 'oid': f['oid'], 'bytes': f['size'], 'path': str(path), 'status': 'VERIFIED' if good else 'UNAVAILABLE' if unavailable else 'PENDING'}
    return {'schema': 'omc-ailab-lfs/1', 'observed_at': now(), 'scope': 'ALL_OBJECTS_REACHABLE_FROM_ALL_CAPTURED_GIT_REFS',
            'repositories': repos, 'objects': objects}


def collect(importer, budget=8 * GIB, retry_failed=True):
    result = inventory(importer)
    destination = importer.root / 'lfs'
    (destination / 'objects').mkdir(parents=True, exist_ok=True, mode=0o700)
    used, failures = 0, []
    remote_root = '/var/tmp/kjra-scratch/omc-ailab-lfs'
    for repo_id, entry in result['repositories'].items():
        pending = [result['objects'][oid] for oid in {f['oid'] for f in entry['files']} if result['objects'][oid]['status'] != 'VERIFIED' and (retry_failed or result['objects'][oid]['status'] != 'UNAVAILABLE')]
        if not pending:
            continue
        if used + sum(x['bytes'] for x in pending) > budget:
            continue
        pressure = json.loads(importer.remote.run(['/data/kjra/.local/bin/ailab-rebalance', 'status', '--json']))
        if pressure['host']['available'] < 20 * GIB or pressure['host']['memory']['some'] > 20:
            raise ValueError('DELL_OWNER_MEMORY_PRESSURE')
        url = 'https://github.com/' + entry['repository'] + '.git'
        gitdir = '/var/tmp/kjra-scratch/omc-ailab-export/' + str(int(repo_id)) + '.git'
        importer.remote.run(['install', '-d', '-m', '700', remote_root])
        command = ['timeout', '--kill-after=15', '1800', '/data/kjra/.local/bin/ailab-batch', '--mem', '1G', '--name', 'omc-lfs', '--',
                   'env', 'PATH=/data/kjra/.local/bin:/usr/local/bin:/usr/bin:/bin', 'GIT_TERMINAL_PROMPT=0', 'GIT_TRACE=0', 'GIT_CURL_VERBOSE=0',
                   'git', '-C', gitdir, '-c', 'credential.helper=', '-c', 'credential.helper=!' + importer.config['gh'] + ' auth git-credential',
                   '-c', 'remote.origin.url=' + url, '-c', 'lfs.url=' + url + '/info/lfs', '-c', 'lfs.storage=' + remote_root,
                   '-c', 'lfs.concurrenttransfers=1', 'lfs', 'fetch', '--all', 'origin']
        fetch_error = None
        try:
            importer.remote.run(command, timeout=1830)
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            fetch_error = safe_error(exc)
        for item in pending:
            try:
                oid = item['oid']
                target = Path(item['path'])
                target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                temporary = target.with_suffix('.partial')
                source = remote_root + '/objects/' + oid[:2] + '/' + oid[2:4] + '/' + oid
                origin = {'host': importer.config['gateway'], 'kind': 'NATIVE_LFS_CACHE', 'repository': entry['repository']}
                try:
                    importer.remote.run(['test', '-f', source])
                except subprocess.CalledProcessError:
                    binding = importer.config.get('lfs_worktrees', {}).get(entry['repository'], {})
                    root = binding.get('root')
                    source = None
                    if root and root.startswith('/data/kjra/PROJECT/'):
                        for f in entry['files']:
                            if f['oid'] != oid or not allowed_path(f['name']):
                                continue
                            candidate = root.rstrip('/') + '/' + f['name']
                            try:
                                if int(importer.remote.run(['stat', '-Lc', '%s', candidate])) == item['bytes']:
                                    source = candidate
                                    break
                            except (ValueError, subprocess.CalledProcessError):
                                pass
                    if source is None:
                        raise ValueError('LFS_OBJECT_UNAVAILABLE')
                    origin.update(kind='OWNER_WORKTREE', path=source, binding_evidence=binding)
                importer.remote.stream(['cat', source], temporary, limit=item['bytes'] + 1, timeout=900)
                if temporary.stat().st_size != item['bytes'] or digest(temporary) != oid:
                    raise ValueError('LFS_OBJECT_HASH_MISMATCH')
                temporary.chmod(0o400)
                temporary.replace(target)
                item['status'] = 'VERIFIED'
                item['origin'] = origin
                item['verified_at'] = now()
                if fetch_error:
                    item['upstream_fetch_error'] = fetch_error
                used += item['bytes']
            except (OSError, ValueError, subprocess.SubprocessError) as exc:
                item['status'] = 'UNAVAILABLE'
                failures.append({'repository': entry['repository'], 'oid': item['oid'], 'error': safe_error(exc)})
        atomic(destination / 'index.json', result)
        print(json.dumps({'repository': entry['repository'], 'lfs_verified': sum(result['objects'][f['oid']]['status'] == 'VERIFIED' for f in entry['files']), 'objects': len(entry['files'])}), flush=True)
    result['failures'] = failures
    atomic(destination / 'index.json', result)
    return {'objects': len(result['objects']), 'verified': sum(x['status'] == 'VERIFIED' for x in result['objects'].values()),
            'bytes': sum(x['bytes'] for x in result['objects'].values() if x['status'] == 'VERIFIED'), 'failures': failures, 'failed': len(failures), 'downloaded_bytes': used}
