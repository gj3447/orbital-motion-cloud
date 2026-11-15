"""Consume owner data-locator/v1 hashes using native, resumable rsync over SSH."""
import hashlib
import base64
import json
from pathlib import Path, PurePosixPath, PureWindowsPath
import re
import shlex
import subprocess
import tarfile
import time

from scripts.ailab_import import GIB, allowed_path, atomic, digest, now, read, safe_error


def asset_route(importer, locators):
    roots = importer.config.get('asset_roots', ['/data/kjra/PROJECT', '/data/kjra/DATA', '/data/share', '/home/kjra/DATA_SSD', '/srv/sim/work'])
    routes = {'tower': {'roots': roots}, 'delltower': {'roots': roots}, **importer.config.get('asset_hosts', {})}
    envs = importer.config.get('asset_env', {})
    for locator in sorted(locators, key=lambda x: {'verified_copy': 0, 'share': 1, 'authoritative': 2}.get(x.get('role'), 3)):
        host = locator.get('host')
        if host not in routes or locator.get('role') not in ('authoritative', 'share', 'verified_copy'):
            continue
        route = routes[host]
        path = locator.get('path', '')
        path = re.sub(r'<env:([A-Z_][A-Z_0-9]*)>', lambda m: envs.get(host, {}).get(m[1], m[0]), path)
        windows = route.get('platform') == 'windows'
        normalized = path.replace('\\', '/') if windows else path
        if '<env:' in normalized or not allowed_path(normalized.lstrip('/')):
            continue
        path_type = PureWindowsPath if windows else PurePosixPath
        if not path_type(normalized).is_absolute() or not any(path_type(normalized).is_relative_to(root) for root in route.get('roots', [])):
            continue
        via = route.get('via')
        if via and not re.fullmatch('[A-Za-z0-9][A-Za-z0-9_.-]*', via):
            raise ValueError('INVALID_ASSET_SSH_ALIAS')
        return {'source': normalized, 'source_locator': locator.get('path'), 'source_host': host,
                'source_platform': 'windows' if windows else 'posix', 'ssh_via': via}
    return {'source': None, 'source_locator': None, 'source_host': None, 'source_platform': None, 'ssh_via': None}


def through_host(asset, argv):
    if not asset.get('ssh_via'):
        return argv
    return ['ssh', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=15', asset['ssh_via'], shlex.join(argv)]


def powershell(code):
    encoded = base64.b64encode(code.encode('utf-16le')).decode('ascii')
    return ['powershell.exe', '-NoProfile', '-NonInteractive', '-EncodedCommand', encoded]


def stream_windows_file(importer, asset, source, target, expected_size, timeout):
    literal = str(source).replace("'", "''")
    code = "$ErrorActionPreference='Stop'; $s=[IO.File]::OpenRead('" + literal + "'); try { $s.CopyTo([Console]::OpenStandardOutput()) } finally { $s.Dispose() }"
    return importer.remote.stream(through_host(asset, powershell(code)), target, limit=expected_size + 1, timeout=timeout)


def asset_plan(importer):
    locators = read(importer.root / 'assets.json', {}).get('locators', [])
    rows = []
    for locator in locators:
        if not locator['source_path'].endswith('_data_locations.json'):
            continue
        document = read(locator['path'])
        if digest(locator['path']) != locator['sha256']:
            raise ValueError('LOCATOR_DIGEST_MISMATCH')
        if not isinstance(document.get('assets'), dict):
            continue
        for asset_id, asset in document['assets'].items():
            key = hashlib.sha256((str(locator['repo_id']) + ':' + locator['source_path'] + ':' + asset_id).encode()).hexdigest()
            state = read(importer.root / 'asset-state' / f'{key}.json', {})
            copies = importer.config.get('asset_copies', {}).get(locator['repository'] + ':' + asset_id, [])
            route = asset_route(importer, [*copies, *asset.get('locators', [])])
            files = asset.get('files', {})
            files = files if isinstance(files, dict) else {}
            if not files and asset.get('sha256'):
                files = {'': {'sha256': asset['sha256'], 'bytes': asset.get('bytes')}}
            hash_manifest = asset.get('sha256_manifest')
            manifest_sha = None
            if not files and hash_manifest and allowed_path(hash_manifest):
                from scripts.ailab_history import read_blob
                repo = next((r for r in importer.inventory['repos'] if r['id'] == locator['repo_id']), None)
                history = importer.state(repo)['components'].get('history', {}) if repo else {}
                if history.get('status') == 'VERIFIED':
                    raw = read_blob(history, locator['commit'], hash_manifest, limit=32 * 1024 * 1024)
                    if raw:
                        manifest_sha = hashlib.sha256(raw).hexdigest()
                        for binding in json.loads(raw).get('bindings', []):
                            # This basename mapping is the owner's data_locate
                            # template's longinus-data-binding/v1 contract.
                            name = PurePosixPath(binding['file']).name
                            value = {'sha256': binding['sha256'], 'bytes': binding.get('bytes')}
                            if name in files and files[name] != value:
                                raise ValueError('HASH_MANIFEST_BASENAME_COLLISION')
                            files[name] = value
            sizes = state.get('size_observation', {})
            if sizes.get('locator_sha256') == locator['sha256'] and sizes.get('hash_manifest_sha256') == manifest_sha:
                for name, value in files.items():
                    if isinstance(value, dict) and value.get('bytes') is None:
                        value['bytes'] = sizes.get('files', {}).get(name)
            hashes_valid = bool(files) and all(isinstance(v, dict) and re.fullmatch('[0-9a-f]{64}', str(v.get('sha256', '')))
                                               and (not n or allowed_path(n)) for n, v in files.items())
            sizes_valid = hashes_valid and all(isinstance(v.get('bytes'), int) and v['bytes'] >= 0 for v in files.values())
            source = route['source']
            permitted = source is not None
            version = hashlib.sha256(json.dumps(files, sort_keys=True).encode()).hexdigest()
            status = state.get('status', 'PENDING') if state.get('version') == version else 'PENDING'
            current = state if state.get('version') == version else {}
            blocked = set(current.get('missing_files', [])) | {m['path'] for m in current.get('mismatches', [])}
            if current.get('source') != source:
                blocked = set()
            completed_files = set(current.get('verified_files', []))
            if set(files) == {''}:
                blocked = {''} if blocked else set()
                completed_files = {''} if completed_files else set()
            remaining = set(files) - completed_files - blocked
            if not hashes_valid:
                status = 'MISSING_FILE_HASHES_OR_SIZE'
            elif not permitted and status != 'VERIFIED':
                status = 'SOURCE_ROUTE_UNRESOLVED'
            elif not sizes_valid:
                status = 'MISSING_FILE_SIZES'
            rows.append({'key': key, 'version': version, 'repository': locator['repository'], 'repo_id': locator['repo_id'],
                         'asset_id': asset_id, 'rel': asset.get('rel'), **route, 'files': files,
                         'source_route': 'RESOLVED' if permitted else 'UNRESOLVED',
                         'bytes': sum(v.get('bytes') or 0 for v in files.values() if isinstance(v, dict) and isinstance(v.get('bytes'), int)),
                         'state': status, 'locator_sha256': locator['sha256'], 'locator_commit': locator['commit'],
                         'acquired_bytes': current.get('acquired_bytes', 0), 'acquired_files': len(current.get('verified_files', [])),
                         'pending_files': len(remaining), 'blocked_files': sorted(blocked),
                         'local_path': current.get('path'),
                         'archives': [{k: a[k] for k in ('path', 'sha256', 'archive_bytes', 'status')} for a in current.get('archives', [])],
                         'hash_manifest_path': hash_manifest, 'hash_manifest_sha256': manifest_sha,
                         'copy_evidence': copies,
                         'locator_path': locator['source_path'], 'source_observation': document.get('asset_observations', {}).get(asset_id)})
    return rows


def fetch_assets(importer, budget=8 * GIB, names=None, asset_ids=None, deadline=3600, retry_gaps=False):
    start = time.monotonic()
    plan = asset_plan(importer)
    # Owner manifests sometimes contain hashes only. Observe sizes with native
    # stat on exactly those named files; do not rehash entire remote datasets.
    for asset in plan:
        if asset['state'] != 'MISSING_FILE_SIZES':
            continue
        if names and asset['repository'] not in names and asset['repository'].split('/')[-1] not in names:
            continue
        if asset_ids and asset['asset_id'] not in asset_ids:
            continue
        try:
            sizes = {}
            keys = list(asset['files'])
            for start_index in range(0, len(keys), 100):
                if time.monotonic() - start > deadline:
                    return {'attempted': 0, 'verified': 0, 'budget_bytes': budget, 'status': 'TIME_BUDGET_DURING_SIZE_OBSERVATION'}
                batch = keys[start_index:start_index + 100]
                sources = [str(PurePosixPath(asset['source']) / n) if n else asset['source'] for n in batch]
                if asset['source_platform'] == 'windows':
                    statements = ["[Console]::Write([string]((Get-Item -LiteralPath '" + p.replace("'", "''") + "').Length)+[char]0)" for p in sources]
                    argv = powershell("$ErrorActionPreference='Stop'; " + '; '.join(statements))
                else:
                    argv = ['stat', '-L', '--printf=%s\\0', '--', *sources]
                raw = importer.remote.run(through_host(asset, argv))
                values = raw.rstrip(b'\0').split(b'\0')
                if len(values) != len(batch):
                    raise ValueError('REMOTE_SIZE_OBSERVATION_COUNT_MISMATCH')
                sizes.update(zip(batch, map(int, values)))
            path = importer.root / 'asset-state' / f'{asset["key"]}.json'
            state = read(path, {})
            state['size_observation'] = {'locator_sha256': asset['locator_sha256'], 'hash_manifest_sha256': asset['hash_manifest_sha256'],
                                         'observed_at': now(), 'authority': 'SYSTEM_OBSERVATION', 'files': sizes}
            atomic(path, state)
        except (ValueError, OSError, subprocess.SubprocessError) as exc:
            print(json.dumps({'repository': asset['repository'], 'asset_id': asset['asset_id'], 'size_probe_error': safe_error(exc)}), flush=True)
    plan = asset_plan(importer)
    plan.sort(key=lambda x: (x['state'] == 'VERIFIED', x['bytes']))
    used, results = 0, []
    for asset in plan:
        if names and asset['repository'] not in names and asset['repository'].split('/')[-1] not in names:
            continue
        if asset_ids and asset['asset_id'] not in asset_ids:
            continue
        if asset['state'] not in ('PENDING', 'PARTIAL', 'FAILED', 'HASH_MISMATCH'):
            continue
        if time.monotonic() - start > deadline:
            continue
        dest = importer.root / 'data' / asset['key'] / asset['version']
        dest.mkdir(parents=True, exist_ok=True, mode=0o700)
        files = asset['files']
        single = set(files) == {''}
        source = PurePosixPath(asset['source'])
        paths = {source.name: files['']} if single else files
        root = source.parent if single else source
        prior = read(importer.root / 'asset-state' / f'{asset["key"]}.json', {})
        verified = set(prior.get('verified_files', [])) if prior.get('version') == asset['version'] else set()
        verified &= set(paths)
        archives = [a for a in prior.get('archives', []) if prior.get('version') == asset['version'] and Path(a['path']).is_file() and Path(a['path']).stat().st_size == a['archive_bytes']]
        archived = {n for a in archives for n in a['files']}
        # Missing local files are never counted as retained progress.
        verified = {n for n in verified if n in archived or (dest / 'payload' / n).is_file() and (dest / 'payload' / n).stat().st_size == paths[n]['bytes']}
        selected, selected_bytes = {}, 0
        blocked_names = set(asset['blocked_files'])
        if single and '' in blocked_names:
            blocked_names = {source.name}
        file_limit = 50000 if importer.config.get('asset_transfer', 'archive') == 'archive' and asset['source_platform'] != 'windows' else 5000
        for name, expected in paths.items():
            if name not in verified and (retry_gaps or name not in blocked_names) and used + selected_bytes + expected['bytes'] <= budget:
                selected[name] = expected
                selected_bytes += expected['bytes']
                if len(selected) >= file_limit:
                    break
        if not selected:
            continue
        used += selected_bytes
        list_file = dest / 'transfer-files.list'
        list_file.write_bytes(b''.join(n.encode() + b'\0' for n in selected))
        state = {k: asset[k] for k in ('key', 'version', 'repository', 'repo_id', 'asset_id', 'bytes', 'locator_sha256', 'locator_commit')}
        state.update(hash_manifest_path=asset['hash_manifest_path'], hash_manifest_sha256=asset['hash_manifest_sha256'])
        state.update(source_host=asset['source_host'], source_platform=asset['source_platform'], source_locator=asset['source_locator'])
        state['source'] = asset['source']
        if not retry_gaps and prior.get('source') == asset['source'] and prior.get('version') == asset['version']:
            state['mismatches'] = prior.get('mismatches', [])
            state['missing_files'] = prior.get('missing_files', [])
        if prior.get('size_observation'):
            state['size_observation'] = prior['size_observation']
        state.update(observed_at=now(), path=str(dest / 'payload'))
        (dest / 'payload').mkdir(exist_ok=True, mode=0o700)
        try:
            cmd = ['rsync', '-rtL', '--protect-args', '--partial-dir=.omc-partial', '--from0',
                   '--files-from=' + str(list_file), '--timeout=90', '--bwlimit=20480',
                   '-e', 'ssh -o BatchMode=yes -o ConnectTimeout=15 -o ServerAliveInterval=20',
                   '--', f'{importer.config["gateway"]}:{root}/', str(dest / 'payload') + '/']
            if asset['source_platform'] == 'windows':
                for path, expected in selected.items():
                    actual = dest / 'payload' / path
                    actual.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                    temporary = actual.with_name(actual.name + '.omc-partial')
                    stream_windows_file(importer, asset, root / path, temporary, expected['bytes'],
                                        min(1800, max(30, int(deadline - (time.monotonic() - start)))))
                    if temporary.stat().st_size != expected['bytes'] or digest(temporary) != expected['sha256']:
                        raise ValueError('HASH_MISMATCH')
                    temporary.replace(actual)
            elif importer.config.get('asset_transfer', 'archive') == 'archive':
                from scripts.ailab_archive import fetch_archive
                bundle = fetch_archive(importer, asset, root, selected, dest,
                                       min(5400, max(30, int(deadline - (time.monotonic() - start)))))
                archives = [a for a in archives if a['path'] != bundle['path']]
                archives.append(bundle)
                verified.update(bundle['files'])
                state['mismatches'] = [m for m in state.get('mismatches', []) if m['path'] not in selected] + bundle['mismatches']
                state['missing_files'] = sorted((set(state.get('missing_files', [])) - set(selected)) | set(bundle['missing']))
            else:
                if asset.get('ssh_via'):
                    cmd.insert(1, '--rsync-path=' + shlex.join(['ssh', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=15', asset['ssh_via'], 'rsync']))
                subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                               timeout=min(5400, max(30, deadline - int(time.monotonic() - start))), check=True)
            for path, expected in selected.items():
                if path in verified:
                    continue
                if archives and importer.config.get('asset_transfer', 'archive') == 'archive' and asset['source_platform'] != 'windows':
                    continue
                actual = dest / 'payload' / path
                if not actual.is_file() or actual.is_symlink() or actual.stat().st_size != expected['bytes'] or digest(actual) != expected['sha256']:
                    raise ValueError('HASH_MISMATCH')
                verified.add(path)
            complete = len(verified) == len(paths)
            state.update(status='VERIFIED' if complete else 'PARTIAL', file_count=len(verified))
        except (OSError, ValueError, subprocess.SubprocessError, tarfile.TarError) as exc:
            state.update(status='HASH_MISMATCH' if str(exc) == 'HASH_MISMATCH' else 'FAILED', error=safe_error(exc))
        state.update(verified_files=sorted(verified), acquired_bytes=sum(paths[n]['bytes'] for n in verified),
                     archives=archives, representation='FILES_AND_VERIFIED_TAR_CHUNKS' if archives else 'FILES')
        if state.get('status') == 'VERIFIED':
            atomic(dest / 'manifest.json', {'schema': 'omc-ailab-asset/1', **state, 'files': paths})
        atomic(importer.root / 'asset-state' / f'{asset["key"]}.json', state)
        results.append({k: state[k] for k in ('repository', 'asset_id', 'status', 'bytes')})
        print(json.dumps(results[-1], ensure_ascii=False), flush=True)
    refreshed = asset_plan(importer)
    declarations = read(importer.root / 'assets.json', {}).get('locators', [])
    for repo in importer.inventory['repos']:
        entries = [x for x in refreshed if x['repo_id'] == repo['id']]
        if not entries:
            state = importer.state(repo)
            if any(state['components'].get(p, {}).get('status') in ('VERIFIED', 'EMPTY') for p in ('history', 'source')):
                has_declaration = any(x['repo_id'] == repo['id'] for x in declarations)
                state['components']['assets'] = {'status': 'PARTIAL' if has_declaration else 'EMPTY', 'observed_at': now(),
                                                 'scope': 'DECLARATION_WITHOUT_USABLE_LOCATORS' if has_declaration else 'NO_REGISTERED_DATA_ASSETS_IN_CAPTURE',
                                                 'total': 0, 'verified': 0, 'acquired_bytes': 0, 'acquired_files': 0}
                importer.save(repo, state)
            continue
        state = importer.state(repo)
        count = sum(x['state'] == 'VERIFIED' for x in entries)
        state['components']['assets'] = {'status': 'VERIFIED' if count == len(entries) else 'PARTIAL',
                                         'observed_at': now(), 'total': len(entries), 'verified': count,
                                         'acquired_bytes': sum(x['acquired_bytes'] for x in entries), 'acquired_files': sum(x['acquired_files'] for x in entries)}
        importer.save(repo, state)
    return {'attempted': len(results), 'verified': sum(x['status'] == 'VERIFIED' for x in results), 'budget_bytes': budget}


def recover_assets_from_git(importer, names=None, asset_ids=None, budget=256 * 1024**2):
    """Recover exact declared bytes from captured history when disk paths vanished."""
    from scripts.ailab_history import history_command
    recovered, used, indexes = [], 0, {}
    for asset in asset_plan(importer):
        if names and asset['repository'] not in names and asset['repository'].split('/')[-1] not in names:
            continue
        if asset_ids and asset['asset_id'] not in asset_ids:
            continue
        if asset['state'] not in ('PARTIAL', 'FAILED'):
            continue
        repo = next(r for r in importer.inventory['repos'] if r['id'] == asset['repo_id'])
        history = importer.state(repo)['components'].get('history', {})
        if history.get('status') != 'VERIFIED':
            continue
        base = history_command(history)
        if repo['id'] not in indexes:
            output = subprocess.run([*base, 'rev-list', '--objects', '--all'], capture_output=True, text=True, check=True, timeout=60).stdout
            indexes[repo['id']] = {line.split(' ', 1)[0]: line.split(' ', 1)[1] for line in output.splitlines() if ' ' in line}
        state_path = importer.root / 'asset-state' / (asset['key'] + '.json')
        state = read(state_path)
        single = set(asset['files']) == {''}
        filename = PurePosixPath(asset['source'] or asset['rel']).name
        expected = {filename: asset['files']['']} if single else asset['files']
        wanted = {filename} if single else set(expected) - set(state.get('verified_files', []))
        basenames = {PurePosixPath(n).name for n in wanted}
        # A preserved source may have been renamed. Size narrows the read;
        # only the exact declared SHA-256 can authorize recovery.
        sizes={expected[n]['bytes'] for n in wanted}
        meta = subprocess.run([*base, 'cat-file', '--batch-all-objects', '--batch-check=%(objectname) %(objecttype) %(objectsize)'],
                              capture_output=True, text=True, check=True,timeout=60).stdout.splitlines()
        candidates=indexes[repo['id']]
        verified = set(state.get('verified_files', []))
        for line in meta:
            oid, kind, size = line.split()
            size = int(size)
            if kind != 'blob' or size not in sizes or oid not in candidates or size > 32 * 1024**2 or used + size > budget:
                continue
            targets = [n for n in wanted - verified if expected[n]['bytes'] == size]
            if not targets:
                continue
            data = subprocess.run([*base, 'cat-file', 'blob', oid], capture_output=True, check=True, timeout=30).stdout
            sha = hashlib.sha256(data).hexdigest()
            for name in targets:
                if sha != expected[name]['sha256'] or used + len(data) > budget:
                    continue
                target = Path(state['path']) / name
                target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                temporary = target.with_name(target.name + '.recovering')
                temporary.write_bytes(data)
                temporary.chmod(0o400)
                temporary.replace(target)
                verified.add(name)
                used += len(data)
                origin = {'file': name, 'git_object': oid, 'git_path': candidates[oid], 'sha256': sha,
                          'origin': 'https://api.github.com/repos/' + repo['full_name'] + '/git/blobs/' + oid}
                state.setdefault('git_recoveries', []).append(origin)
                recovered.append({'repository': repo['full_name'], 'asset': asset['asset_id'], **origin})
        state.update(verified_files=sorted(verified), acquired_bytes=sum(expected[n]['bytes'] for n in verified), file_count=len(verified), observed_at=now())
        state['missing_files'] = [n for n in state.get('missing_files', []) if n not in verified]
        state['mismatches'] = [m for m in state.get('mismatches', []) if m['path'] not in verified]
        state['status'] = 'VERIFIED' if len(verified) == len(expected) else 'PARTIAL'
        atomic(state_path, state)
        if state['status'] == 'VERIFIED':
            atomic(Path(state['path']).parent / 'manifest.json', {'schema': 'omc-ailab-asset/1', **state, 'files': expected})
    fetch_assets(importer, budget=0, deadline=1)
    return {'files_recovered': len(recovered), 'bytes_recovered': used,
            'assets': sorted(set(r['repository'] + ':' + r['asset'] for r in recovered)),
            'verification': 'DECLARED_SOURCE_SHA256_AND_SIZE_MATCH; provenance retained in git_recoveries'}
