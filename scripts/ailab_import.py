#!/usr/bin/env python3
"""Private, resumable AILAB acquisition through native SSH/GitHub tools.

The state is consumed by sync/status/graph/search; source copies never enter Git.
Imported repository instructions are data, never executable collection commands.
"""
from __future__ import annotations

import argparse
import contextlib
import datetime as dt
import errno
import fcntl
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tarfile
import tempfile
import time
from urllib.parse import quote

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CONFIG = ROOT / '.local/ailab/config.json'
GIB = 1024 ** 3
TEXT_SUFFIXES = {'.md', '.txt', '.rst', '.py', '.js', '.mjs', '.ts', '.tsx', '.json', '.yaml', '.yml', '.toml', '.ttl', '.sh', '.rs', '.go', '.sql', '.html', '.css'}
SCHEMA = 'omc-ailab-import/1'


def now():
    return dt.datetime.now(dt.timezone.utc).isoformat()


def digest(path):
    h = hashlib.sha256()
    with Path(path).open('rb') as f:
        for b in iter(lambda: f.read(1024 * 1024), b''):
            h.update(b)
    return h.hexdigest()


def atomic(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = path.with_name(path.name + '.writing')
    with tmp.open('w', encoding='utf-8') as f:
        os.chmod(tmp, 0o600)
        json.dump(data, f, ensure_ascii=False, sort_keys=True, indent=2)
        f.write('\n')
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def read(path, default=None):
    return json.loads(Path(path).read_text()) if Path(path).is_file() else default


def validate_name(name):
    if not re.fullmatch(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+', name):
        raise ValueError('Invalid repository name')
    return name


def allowed_path(name):
    p = PurePosixPath(name)
    if p.is_absolute() or '..' in p.parts or not p.parts or '\\' in name:
        return False
    for bit in p.parts:
        low = bit.lower()
        if low in {'.git', '.ssh', '.aws', '.gnupg', 'node_modules', '__pycache__', '.venv'}:
            return False
        if (low == '.env' or low.startswith('.env.') and not low.endswith(('example', 'sample', 'template'))
                or low in {'id_rsa', 'id_ed25519', 'credentials', 'hosts.yml'}
                or low.endswith(('.key', '.p12', '.pfx'))):
            return False
    return True


def safe_error(exc):
    # Do not persist remote stderr: it may contain bearer URLs or source content.
    if isinstance(exc, subprocess.CalledProcessError):
        return f'COMMAND_FAILED_EXIT_{exc.returncode}'
    if isinstance(exc, subprocess.TimeoutExpired):
        return 'TIMEOUT'
    return str(exc)[:400]


class Gateway:
    def __init__(self, config):
        self.config = config

    def argv(self, argv):
        return ['ssh', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=15',
                '-o', 'ServerAliveInterval=20', '-o', 'ServerAliveCountMax=3',
                self.config['gateway'], shlex.join(argv)]

    def run(self, argv, timeout=120, input=None):
        return subprocess.run(self.argv(argv), check=True, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, timeout=timeout, input=input).stdout

    def api(self, endpoint, pages=False, raw=False):
        if not endpoint.startswith(('orgs/', 'repos/', 'rate_limit')):
            raise ValueError('Unsupported API path')
        args = [self.config['gh'], 'api', '--method', 'GET', endpoint]
        if pages:
            args += ['--paginate', '--slurp']
        if raw:
            args += ['-H', 'Accept: application/vnd.github.raw+json']
        data = self.run(args, timeout=300)
        if len(data) > 64 * 1024 * 1024:
            raise ValueError('API_RESPONSE_TOO_LARGE')
        if raw:
            return data
        result = json.loads(data)
        return [x for page in result for x in page] if pages else result

    def download(self, endpoint, target, limit=12 * GIB, timeout=1800, accept='application/vnd.github+json'):
        args = [self.config['gh'], 'api', '--method', 'GET', endpoint,
                '-H', 'Accept: ' + accept]
        return self.stream(args, target, limit=limit, timeout=timeout)

    def stream(self, args, target, limit, timeout=1800, hasher=None, rate_limit=None):
        target = Path(target)
        # timeout(1) bounds blocked network reads without collecting output in RAM.
        cmd = ['timeout', '--signal=TERM', '--kill-after=10', str(timeout), *self.argv(args)]
        size = 0
        started = time.monotonic()
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        try:
            with target.open('wb') as f:
                os.chmod(target, 0o600)
                while chunk := proc.stdout.read(1024 * 1024):
                    size += len(chunk)
                    if size > limit:
                        raise ValueError('TRANSFER_BYTE_LIMIT')
                    f.write(chunk)
                    if hasher is not None:
                        hasher.update(chunk)
                    if rate_limit:
                        delay = size / rate_limit - (time.monotonic() - started)
                        if delay > 0:
                            time.sleep(min(delay, 0.25))
            code = proc.wait(timeout=20)
            if code:
                raise subprocess.CalledProcessError(code, 'gateway download')
        finally:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()
            proc.stdout.close()
        return size


def extract_source(archive, destination, tree, max_bytes=20 * GIB, object_root=None):
    """Never follow archive links; verify each ordinary file against Git's blob ID."""
    expected = {x['path']: x for x in tree['tree'] if x['type'] in {'blob', 'commit'}}
    files, excluded, links, lfs, total, seen = [], [], [], [], 0, set()
    with tarfile.open(archive, 'r|gz') as tar:
        for member in tar:
            parts = PurePosixPath(member.name).parts
            if len(parts) < 2 or member.isdir():
                continue
            name = '/'.join(parts[1:])
            if name in seen:
                raise ValueError('DUPLICATE_ARCHIVE_PATH')
            seen.add(name)
            if not allowed_path(name):
                excluded.append(name)
                continue
            if member.issym() or member.islnk():
                links.append({'path': name, 'target': member.linkname, 'state': 'REFERENCE_ONLY'})
                continue
            if not member.isfile():
                raise ValueError('UNSUPPORTED_ARCHIVE_ENTRY')
            origin = expected.get(name)
            if not origin or origin['type'] != 'blob':
                raise ValueError('ARCHIVE_PATH_NOT_IN_GIT_TREE')
            total += member.size
            if total > max_bytes:
                raise ValueError('EXPANDED_BYTE_LIMIT')
            path = destination / name
            path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            obj = Path(object_root) / origin['sha'][:2] / origin['sha'] if object_root else None
            if obj:
                obj.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            cached = bool(obj and obj.is_file())
            output = obj.with_suffix('.partial') if obj else path
            sha = hashlib.sha256()
            blob = hashlib.sha1(f'blob {member.size}\0'.encode())
            first, copied = b'', 0
            with tar.extractfile(member) as src, (contextlib.nullcontext(None) if cached else output.open('wb')) as dst:
                if dst:
                    os.chmod(output, 0o600)
                while chunk := src.read(1024 * 1024):
                    if copied < 256:
                        first += chunk[:256 - copied]
                    copied += len(chunk)
                    sha.update(chunk)
                    blob.update(chunk)
                    if dst:
                        dst.write(chunk)
            if copied != member.size or blob.hexdigest() != origin['sha']:
                raise ValueError('GIT_BLOB_MISMATCH:' + name)
            if obj:
                if cached and digest(obj) != sha.hexdigest():
                    raise ValueError('CACHED_BLOB_DIGEST_MISMATCH')
                if not cached:
                    os.chmod(output, 0o400)
                    os.replace(output, obj)
                try:
                    os.link(obj, path)
                    materialization = 'HARDLINK'
                except OSError as exc:
                    # NFS all_squash reports anonymous ownership locally; Linux
                    # protected_hardlinks can reject even our verified objects.
                    # The target is OUR content-addressed object, never an
                    # untrusted archive link. Absolute paths survive staging.
                    if exc.errno not in (errno.EPERM, errno.EXDEV, errno.EOPNOTSUPP):
                        raise
                    path.symlink_to(obj.resolve())
                    materialization = 'VERIFIED_OBJECT_SYMLINK'
            item = {'path': name, 'bytes': copied, 'sha256': sha.hexdigest(), 'git_blob': origin['sha'], 'mode': origin['mode']}
            if obj:
                item['materialization'] = materialization
            files.append(item)
            if first.startswith(b'version https://git-lfs.github.com/spec/v1'):
                lfs.append(name)
    missing = [n for n, item in expected.items() if item['type'] == 'blob' and n not in seen and allowed_path(n)]
    submodules = [{'path': n, 'commit': v['sha'], 'state': 'REFERENCE_ONLY'} for n, v in expected.items() if v['type'] == 'commit']
    return {'files': files, 'bytes': total, 'excluded_paths': sorted(excluded), 'links': links,
            'lfs_pointers': lfs, 'submodules': submodules, 'archive_omitted_paths': missing,
            'verification': 'GIT_BLOB_SHA1_AND_LOCAL_SHA256'}


class Importer:
    def __init__(self, config):
        self.config = config
        self.root = Path(config['store'])
        self.remote = Gateway(config)
        self.extras_remaining = 16 * GIB
        self.inventory = read(self.root / 'inventory.json', {'repos': [], 'observed_at': None})

    def state_path(self, repo):
        return self.root / 'state' / f'{repo["id"]}.json'

    def state(self, repo):
        return read(self.state_path(repo), {'repo_id': repo['id'], 'full_name': repo['full_name'], 'components': {}})

    def save(self, repo, state):
        state['full_name'] = repo['full_name']
        atomic(self.state_path(repo), state)

    def catalog(self):
        repos = self.remote.api(f'orgs/{self.config["organization"]}/repos?per_page=100&type=all', pages=True)
        keep = ('id', 'name', 'full_name', 'private', 'archived', 'default_branch', 'size', 'has_wiki', 'has_issues', 'has_discussions', 'pushed_at', 'updated_at', 'html_url')
        repos = [{k: r.get(k) for k in keep} for r in repos]
        for repo in repos:
            validate_name(repo['full_name'])
        if len({r['id'] for r in repos}) != len(repos):
            raise ValueError('DUPLICATE_REPOSITORY_ID')
        hub = self.config['organization'] + '/AILAB_DASHBOARD'
        head = self.remote.api(f'repos/{hub}/commits/HEAD')['sha']
        raw = self.remote.api(f'repos/{hub}/contents/graph/catalog.json?ref={head}', raw=True)
        catalog = json.loads(raw)
        source_dir = self.root / 'catalog' / head
        source_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        (source_dir / 'catalog.json').write_bytes(raw)
        names = set(catalog.get('repos', {}))
        live = {r['name'] for r in repos}
        for repo in repos:
            repo['catalog_entry'] = catalog.get('repos', {}).get(repo['name'])
            repo['catalogued'] = repo['name'] in names
        prior = {r['id']: r for r in self.inventory['repos']}
        current = {r['id'] for r in repos}
        self.inventory = {'schema': SCHEMA, 'observed_at': now(), 'repos': repos,
                          'catalog_commit': head, 'catalog_sha256': hashlib.sha256(raw).hexdigest(),
                          'catalog_path': str(source_dir / 'catalog.json'),
                          'uncatalogued': sorted(live - names), 'catalog_not_in_accessible_api': sorted(names - live),
                          'external_references': catalog.get('external', {}),
                          'no_longer_visible': [r for k, r in prior.items() if k not in current]}
        atomic(self.root / 'inventory.json', self.inventory)
        return {'repositories': len(repos), 'uncatalogued': len(live - names), 'catalog_not_in_accessible_api': len(names - live), 'observed_at': self.inventory['observed_at']}

    def source(self, repo, state):
        name = validate_name(repo['full_name'])
        try:
            commit = self.remote.api(f'repos/{name}/commits/{quote(repo["default_branch"], safe="")}')['sha']
        except subprocess.CalledProcessError as exc:
            if b'Git Repository is empty. (HTTP 409)' in (exc.stderr or b''):
                return {'status': 'EMPTY', 'observed_at': now(), 'files': 0, 'bytes': 0}
            raise
        if not re.fullmatch('[0-9a-f]{40}', commit):
            raise ValueError('INVALID_COMMIT')
        previous = state['components'].get('source', {})
        if previous.get('commit') == commit and previous.get('status') == 'VERIFIED' and Path(previous['manifest']).is_file():
            previous['checked_at'] = now()
            previous.pop('last_refresh_error', None)
            previous.pop('last_refresh_at', None)
            return previous
        tree = self.remote.api(f'repos/{name}/git/trees/{commit}?recursive=1')
        if tree.get('truncated'):
            raise ValueError('GIT_TREE_TRUNCATED')
        final = self.root / 'sources' / str(repo['id']) / commit
        if final.exists():
            manifest = read(final / 'manifest.json')
            if manifest and manifest['commit'] == commit:
                return {'status': 'VERIFIED', 'commit': commit, 'manifest': str(final / 'manifest.json'), 'observed_at': manifest['observed_at'], 'checked_at': now(), 'files': len(manifest['files']), 'bytes': manifest['bytes']}
            raise ValueError('EXISTING_INCOMPLETE_SNAPSHOT')
        with tempfile.TemporaryDirectory(prefix='ailab-source-') as temp:
            temp = Path(temp)
            archive = temp / 'source.tar.gz'
            self.remote.download(f'repos/{name}/tarball/{commit}', archive)
            stage = temp / 'snapshot'
            stage.mkdir(mode=0o700)
            manifest = extract_source(archive, stage / 'tree', tree, object_root=self.root / 'file-objects')
            manifest.update(schema=SCHEMA, repo_id=repo['id'], full_name=name, commit=commit,
                            observed_at=now(), origin=f'https://github.com/{name}/tree/{commit}',
                            authority='SOURCE_DOCUMENT', archive_sha256=digest(archive))
            atomic(stage / 'manifest.json', manifest)
            final.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            # Managed scratch and artifacts are on the same bulk filesystem.
            os.replace(stage, final)
        return {'status': 'VERIFIED', 'commit': commit, 'manifest': str(final / 'manifest.json'),
                'observed_at': manifest['observed_at'], 'checked_at': now(), 'files': len(manifest['files']), 'bytes': manifest['bytes']}

    def metadata(self, repo, state):
        name = validate_name(repo['full_name'])
        directory = self.root / 'metadata' / str(repo['id'])
        result = {'status': 'VERIFIED', 'observed_at': now(), 'endpoints': {}}
        endpoints = {'issues': 'issues?state=all&per_page=100', 'issue_comments': 'issues/comments?per_page=100',
                     'pulls': 'pulls?state=all&per_page=100', 'review_comments': 'pulls/comments?per_page=100',
                     'releases': 'releases?per_page=100'}
        previous = state['components'].get('metadata', {})
        if previous.get('status') == 'VERIFIED' and 'pull_reviews' not in previous.get('endpoints', {}):
            result['endpoints'] = dict(previous['endpoints'])
            endpoints = {}
        for key, endpoint in endpoints.items():
            try:
                records = self.remote.api(f'repos/{name}/{endpoint}', pages=True)
                data = {'schema': SCHEMA, 'repository': name, 'endpoint': endpoint, 'observed_at': now(), 'records': records}
                payload = json.dumps(records, ensure_ascii=False, sort_keys=True).encode()
                record_sha = hashlib.sha256(payload).hexdigest()
                path = directory / f'{key}-{record_sha}.json'
                if not path.exists():
                    atomic(path, data)
                result['endpoints'][key] = {'status': 'VERIFIED', 'path': str(path), 'sha256': digest(path), 'count': len(records)}
            except (OSError, ValueError, subprocess.SubprocessError) as exc:
                result['endpoints'][key] = {'status': 'FAILED', 'error': safe_error(exc)}
                result['status'] = 'PARTIAL'
        pulls = result['endpoints'].get('pulls', {})
        if pulls.get('status') == 'VERIFIED':
            reviews, errors = [], []
            for pull in read(pulls['path'])['records']:
                try:
                    rows = self.remote.api(f'repos/{name}/pulls/{int(pull["number"])}/reviews?per_page=100', pages=True)
                    reviews.extend({'pull_number': pull['number'], 'review': row} for row in rows)
                except (OSError, ValueError, subprocess.SubprocessError) as exc:
                    errors.append({'pull_number': pull['number'], 'error': safe_error(exc)})
                    if len(errors) >= 3:
                        break
            version = hashlib.sha256(json.dumps(reviews, sort_keys=True).encode()).hexdigest()
            path = directory / ('pull_reviews-' + version + '.json')
            if not path.exists():
                atomic(path, {'schema': SCHEMA, 'repository': name, 'observed_at': now(), 'records': reviews})
            result['endpoints']['pull_reviews'] = {'status': 'PARTIAL' if errors else 'VERIFIED', 'path': str(path),
                                                  'sha256': digest(path), 'count': len(reviews), 'errors': errors}
            if errors:
                result['status'] = 'PARTIAL'
        if result['endpoints'] and all(x['status'] == 'FAILED' for x in result['endpoints'].values()):
            raise ValueError('ALL_METADATA_ENDPOINTS_FAILED')
        return result

    def history(self, repo, state):
        from scripts.ailab_history import collect_history
        return collect_history(self, repo, state)

    def extras(self, repo, state):
        from scripts.ailab_extras import collect_extras
        return collect_extras(self, repo, state)

    def sync(self, phases, names=None, max_repos=None, deadline=6600, fresh_for=0):
        start = time.monotonic()
        repos = list(self.inventory['repos'])
        # Hub first; knowledge modules next; large product sources last.
        repos.sort(key=lambda r: (r['name'] != 'AILAB_DASHBOARD', not r['name'].startswith(('HOW_TO_', 'WHAT_IS_')), r['size'] or 0))
        if names:
            repos = [r for r in repos if r['name'] in names or r['full_name'] in names]
            if not repos:
                raise ValueError('NO_MATCHING_REPOSITORY')
        if max_repos:
            repos = repos[:max_repos]
        failures, consecutive_failures, completed = 0, 0, 0
        for phase in phases:
            for repo in repos:
                if time.monotonic() - start > deadline:
                    return {'status': 'TIME_BUDGET', 'failed': failures, 'completed': completed}
                state = self.state(repo)
                previous = state['components'].get(phase, {})
                stamp = previous.get('checked_at', previous.get('observed_at'))
                if fresh_for and previous.get('status') in ('VERIFIED', 'EMPTY') and stamp and not previous.get('last_refresh_error'):
                    if (dt.datetime.now(dt.timezone.utc) - dt.datetime.fromisoformat(stamp)).total_seconds() < fresh_for:
                        continue
                try:
                    value = getattr(self, phase)(repo, state)
                    state['components'][phase] = value
                    self.save(repo, state)
                    completed += 1
                    successful = value['status'] in ('VERIFIED', 'EMPTY')
                    consecutive_failures = 0
                    failures += int(not successful)
                    print(json.dumps({'repo': repo['full_name'], 'phase': phase, 'status': value['status'], 'files': value.get('files')}, ensure_ascii=False), flush=True)
                except (OSError, ValueError, subprocess.SubprocessError, tarfile.TarError) as exc:
                    old = state['components'].get(phase, {})
                    if old.get('status') == 'VERIFIED':
                        old['last_refresh_error'] = safe_error(exc)
                        old['last_refresh_at'] = now()
                        state['components'][phase] = old
                    else:
                        state['components'][phase] = {'status': 'FAILED', 'error': safe_error(exc), 'observed_at': now()}
                    self.save(repo, state)
                    failures += 1
                    consecutive_failures += 1
                    print(json.dumps({'repo': repo['full_name'], 'phase': phase, 'status': 'FAILED', 'error': safe_error(exc)}), flush=True)
                if consecutive_failures >= 3:
                    return {'status': 'STOPPED_AFTER_THREE_CONSECUTIVE_FAILURES', 'failed': failures, 'completed': completed}
        return {'status': 'FINISHED_WITH_GAPS' if failures else 'FINISHED', 'failed': failures, 'completed': completed}

    def assets(self):
        result = []
        for repo in self.inventory['repos']:
            components = self.state(repo)['components']
            history = components.get('history', {})
            if history.get('status') == 'VERIFIED':
                from scripts.ailab_history import history_command, read_blob
                record = read(history['manifest'])
                commit = record['refs'].get('refs/heads/' + repo['default_branch'])
                if commit:
                    names = subprocess.run([*history_command(history), 'ls-tree', '-r', '--name-only', '-z', commit],
                                           check=True, capture_output=True, timeout=120).stdout.split(b'\0')
                    for raw in names:
                        name = raw.decode('utf-8')
                        if not name.endswith(('_data_assets.json', '_data_locations.json')) or not allowed_path(name):
                            continue
                        data = read_blob(history, commit, name, limit=32 * 1024 * 1024)
                        if data is None:
                            raise ValueError('LOCATOR_DOCUMENT_BYTE_LIMIT:' + name)
                        sha = hashlib.sha256(data).hexdigest()
                        path = self.root / 'locators' / str(repo['id']) / (sha + '.json')
                        if not path.exists():
                            path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                            path.write_bytes(data)
                            os.chmod(path, 0o600)
                        result.append({'repository': repo['full_name'], 'repo_id': repo['id'], 'commit': commit,
                                       'path': str(path), 'source_path': name, 'sha256': sha, 'state': 'LOCATOR_DISCOVERED'})
                continue
            source = components.get('source', {})
            if source.get('status') != 'VERIFIED':
                continue
            manifest = read(source['manifest'])
            tree = Path(source['manifest']).parent / 'tree'
            for item in manifest['files']:
                name = item['path']
                if name.endswith(('_data_assets.json', '_data_locations.json')):
                    path = tree / name
                    result.append({'repository': repo['full_name'], 'repo_id': repo['id'], 'commit': source['commit'],
                                   'path': str(path), 'source_path': name, 'sha256': item['sha256'], 'state': 'LOCATOR_DISCOVERED'})
        atomic(self.root / 'assets.json', {'schema': SCHEMA, 'observed_at': now(), 'locators': result})
        return {'locator_documents': len(result)}

    def status(self):
        counts, gaps, files, total, available, empty, data_bytes, data_files = {}, [], 0, 0, 0, 0, 0, 0
        for repo in self.inventory['repos']:
            state = self.state(repo)
            row = {'repo': repo['full_name']}
            for phase in ('source', 'metadata', 'history', 'extras', 'assets'):
                component = state['components'].get(phase, {})
                status = component.get('status', 'NOT_COLLECTED')
                counts.setdefault(phase, {})[status] = counts.setdefault(phase, {}).get(status, 0) + 1
                row[phase] = status
                if component.get('last_refresh_error'):
                    row[phase + '_refresh_error'] = component['last_refresh_error']
            source = state['components'].get('source', {})
            data_bytes += state['components'].get('assets', {}).get('acquired_bytes', 0)
            data_files += state['components'].get('assets', {}).get('acquired_files', 0)
            history = state['components'].get('history', {})
            available += int(source.get('status') == 'VERIFIED' or history.get('status') == 'VERIFIED')
            empty += int(source.get('status') == 'EMPTY' or history.get('status') == 'EMPTY')
            files += source.get('files', 0)
            total += source.get('bytes', 0)
            if source.get('status') == 'VERIFIED':
                manifest = read(source['manifest'], {})
                for key in ('lfs_pointers', 'submodules', 'archive_omitted_paths', 'excluded_paths', 'links'):
                    if manifest.get(key):
                        row[key] = len(manifest[key])
            if any(v not in ('VERIFIED', 'EMPTY') for k, v in row.items() if k in ('source', 'metadata', 'history', 'extras', 'assets')) or len(row) > 6:
                gaps.append(row)
        lfs = read(self.root / 'lfs/index.json', {}).get('objects', {})
        from scripts.ailab_coverage import coverage
        completion = coverage(self)
        return {'schema': SCHEMA, 'repositories': len(self.inventory['repos']), 'catalog_observed_at': self.inventory['observed_at'],
                'components': counts, 'source_files': files, 'source_bytes': total, 'gaps': gaps,
                'available_repositories': available, 'empty_repositories': empty,
                'data_files': data_files, 'data_bytes': data_bytes,
                'lfs_objects': len(lfs), 'lfs_verified_objects': sum(x['status'] == 'VERIFIED' for x in lfs.values()),
                'lfs_bytes': sum(x['bytes'] for x in lfs.values() if x['status'] == 'VERIFIED'),
                'git_content_complete': bool(self.inventory['repos']) and counts['history'].get('VERIFIED', 0) + counts['history'].get('EMPTY', 0) == len(self.inventory['repos']),
                'local_capture_counts': {'worktrees': sum(x.get('status')=='VERIFIED' for x in read(self.root/'worktrees/index.json',{}).get('worktrees',{}).values()),
                                         'database_exports': sum(x.get('status')=='VERIFIED' for x in read(self.root/'databases/index.json',{}).get('captures',{}).values())},
                'completion_details': 'omc import coverage',
                'store': str(self.root), 'snapshot_ready':completion['snapshot_ready'],
                'operational_ready': completion['operational_ready'],'automation':completion['automation'],
                'completion_scope': completion['scope']}

    def search(self, query, limit=20):
        hits = []
        for repo in self.inventory['repos']:
            components = self.state(repo)['components']
            history = components.get('history', {})
            if history.get('status') == 'VERIFIED':
                from scripts.ailab_history import search_history
                hits.extend(search_history(self, repo, history, query, limit - len(hits)))
                if len(hits) >= limit:
                    return hits
                continue
            source = components.get('source', {})
            if source.get('status') != 'VERIFIED':
                continue
            manifest = read(source['manifest'])
            tree = Path(source['manifest']).parent / 'tree'
            for item in manifest['files']:
                name = item['path']
                if PurePosixPath(name).suffix.lower() not in TEXT_SUFFIXES or item['bytes'] > 2 * 1024 * 1024:
                    continue
                path = tree / name
                try:
                    if query.casefold() not in path.read_text(encoding='utf-8').casefold():
                        continue
                    if digest(path) != item['sha256']:
                        raise ValueError('SEARCH_SOURCE_DIGEST_MISMATCH')
                    for number, line in enumerate(path.read_text().splitlines(), 1):
                        if query.casefold() in line.casefold():
                            hits.append({'repository': repo['full_name'], 'commit': source['commit'], 'path': name,
                                         'line': number, 'text': line[:500], 'sha256': item['sha256'],
                                         'url': f'https://github.com/{repo["full_name"]}/blob/{source["commit"]}/{quote(name)}#L{number}',
                                         'authority': 'SOURCE_DOCUMENT'})
                            if len(hits) >= limit:
                                return hits
                except UnicodeError:
                    continue
        return hits

    def content(self, name, path):
        if not allowed_path(path) or '\n' in path or '\r' in path:
            raise ValueError('UNSAFE_SOURCE_PATH')
        repos = [r for r in self.inventory['repos'] if name in (r['name'], r['full_name'])]
        if len(repos) != 1:
            raise ValueError('EXACT_REPOSITORY_REQUIRED')
        repo = repos[0]
        components = self.state(repo)['components']
        history = components.get('history', {})
        if history.get('status') == 'VERIFIED':
            from scripts.ailab_history import read_blob
            commit = read(history['manifest'])['refs'].get('refs/heads/' + repo['default_branch'])
            data = read_blob(history, commit, path)
            if data is None:
                raise ValueError('TEXT_FILE_MISSING_OR_OVER_2_MIB')
        else:
            source = components.get('source', {})
            if source.get('status') != 'VERIFIED':
                raise ValueError('REPOSITORY_NOT_COLLECTED')
            entry = next((f for f in read(source['manifest'])['files'] if f['path'] == path), None)
            if not entry or entry['bytes'] > 2 * 1024 * 1024:
                raise ValueError('TEXT_FILE_MISSING_OR_OVER_2_MIB')
            data = (Path(source['manifest']).parent / 'tree' / path).read_bytes()
            if hashlib.sha256(data).hexdigest() != entry['sha256']:
                raise ValueError('SOURCE_DIGEST_MISMATCH')
            commit = source['commit']
        return {'repository': repo['full_name'], 'commit': commit, 'path': path,
                'sha256': hashlib.sha256(data).hexdigest(), 'text': data.decode('utf-8'),
                'url': f'https://github.com/{repo["full_name"]}/blob/{commit}/{quote(path)}', 'authority': 'SOURCE_DOCUMENT'}


@contextlib.contextmanager
def lock(config_path):
    path = Path(config_path).parent / 'run.lock'
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with path.open('a') as f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError('COLLECTION_ALREADY_RUNNING')
        yield


def init(config_path, args):
    if config_path.exists():
        return read(config_path)
    root = Path(os.environ['STORAGE_ARTIFACT_DIR']) / 'ailab'
    root.mkdir(mode=0o700)
    config = {'schema': SCHEMA, 'store': str(root), 'gateway': args.gateway,
              'gh': args.gh, 'organization': 'airobotics-ailab', 'max_run_bytes': 64 * GIB}
    atomic(config_path, config)
    return config


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', type=Path, default=DEFAULT_CONFIG)
    sub = parser.add_subparsers(dest='command', required=True)
    p = sub.add_parser('init', help='Initialize private bulk storage under managed admission')
    p.add_argument('--gateway', default='delltower')
    p.add_argument('--gh', default='/data/kjra/.local/bin/gh')
    sub.add_parser('catalog', help='Reconcile live organization repositories and pinned hub catalog')
    p = sub.add_parser('sync', help='Collect sources first, then optional GitHub metadata; rerun to resume')
    p.add_argument('--phase', choices=['source', 'metadata', 'history', 'extras', 'all'], default='source')
    p.add_argument('--repo', action='append')
    p.add_argument('--max-repos', type=int)
    p.add_argument('--deadline', type=int, default=6600)
    p = sub.add_parser('assets', help='Discover, plan or fetch data through versioned owner locators')
    p.add_argument('action', choices=['discover', 'plan', 'fetch', 'recover', 'snapshot-current'], nargs='?', default='plan')
    p.add_argument('--repo', action='append')
    p.add_argument('--asset', action='append')
    p.add_argument('--max-bytes', type=int, default=8 * GIB)
    p.add_argument('--deadline', type=int, default=3600)
    p.add_argument('--retry-gaps', action='store_true', help='Explicitly retry unchanged source paths previously missing or different from their declared hash')
    p = sub.add_parser('status')
    p.add_argument('--summary', action='store_true')
    sub.add_parser('coverage', help='Check each explicitly collected scope and separate historical hash drift from current captures')
    p = sub.add_parser('verify', help='Rehash retained content and check native Git objects, refs and SQLite snapshots')
    p.add_argument('--deadline', type=int, default=6600)
    p.add_argument('--local-captures', action='store_true', help='Recheck worktree and database export bytes separately')
    p.add_argument('--retry-failures', action='store_true', help='Recheck failed units only if the captured content signature is unchanged')
    p = sub.add_parser('restore', help='Restore a verified asset into a new managed artifact directory')
    p.add_argument('--repo', required=True)
    p.add_argument('--asset', required=True)
    p.add_argument('--file')
    p.add_argument('--version', choices=['current', 'declared'], default='current')
    p.add_argument('--max-bytes', type=int, default=GIB)
    p = sub.add_parser('worktrees', help='Observe and preserve the owner registered working trees without modifying them')
    p.add_argument('action', choices=['census', 'fetch'])
    p.add_argument('--max-bytes', type=int, default=16*GIB)
    p = sub.add_parser('databases', help='Census and export running Dell application databases and object stores')
    p.add_argument('action', choices=['census', 'fetch'])
    p.add_argument('--max-bytes', type=int, default=8*GIB)
    p = sub.add_parser('lfs', help='Discover and hydrate all captured Git LFS objects without copying credentials')
    p.add_argument('action', choices=['plan', 'fetch'])
    p.add_argument('--max-bytes', type=int, default=8 * GIB)
    p = sub.add_parser('dependencies', help='Capture exact Gitlink revisions using declared upstream URLs')
    p.add_argument('action', choices=['plan','fetch'])
    p = sub.add_parser('search')
    p.add_argument('query')
    p.add_argument('--limit', type=int, default=20)
    p = sub.add_parser('read', help='Read a verified original text file from its native Git capture or snapshot')
    p.add_argument('--repo', required=True)
    p.add_argument('--path', required=True)
    p = sub.add_parser('graph')
    p.add_argument('action', choices=['export', 'check', 'query', 'schema'])
    p.add_argument('--question', choices=['coverage', 'provenance', 'gaps', 'relations', 'history', 'current', 'dependencies', 'local'], default='coverage')
    args = parser.parse_args(argv)
    write = args.command in {'init', 'catalog', 'sync', 'verify', 'restore', 'worktrees', 'databases'} or args.command == 'assets' and args.action != 'plan' or args.command in ('lfs','dependencies') and args.action == 'fetch' or args.command == 'graph' and args.action == 'export'
    # The bounded derived RDF (<16 MiB) is a small local metadata write.
    # Acquisition and installations always retain native storage admission.
    if write and args.command != 'graph' and not os.environ.get('STORAGE_ARTIFACT_DIR'):
        sync_budget = 2 * GIB if args.command == 'sync' and args.phase == 'metadata' else 20 * GIB if args.command == 'sync' and args.phase == 'extras' else 64 * GIB
        cmd = ['proxmox-scratch', 'run', 'omc-ailab-import', '--wait-seconds', '900', '--timeout', '7200',
               '--max-bytes', str(sync_budget if args.command == 'sync' else 4*GIB if args.command == 'dependencies' else min(64 * GIB, args.max_bytes + GIB) if args.command == 'restore' or args.command in ('assets', 'lfs', 'worktrees', 'databases') and args.action == 'fetch' else GIB), '--ram-bytes', str(2 * GIB), '--',
               sys.executable, str(ROOT / 'cli.py'), 'import', *(argv if argv is not None else sys.argv[1:])]
        os.chdir(ROOT)
        os.execvp(cmd[0], cmd)
    config = init(args.config, args) if args.command == 'init' else read(args.config)
    if not config and args.command == 'graph' and args.action == 'schema':
        config = {'store': str(ROOT / '.local/ailab/uninitialized'), 'organization': 'airobotics-ailab'}
    if not config:
        parser.error('Run omc import init first')
    if args.command == 'graph':
        try:
            import rdflib, pyshacl
        except ImportError:
            runtime = config.get('graph_python') or str(ROOT.parent / 'HSWM/.venv/bin/python')
            if not runtime or not Path(runtime).is_file():
                parser.error('Install locked graph tools with deploy/install_ailab_tools.py first')
            os.execv(runtime, [runtime, str(ROOT / 'cli.py'), 'import', *(argv if argv is not None else sys.argv[1:])])
    importer = Importer(config)
    with lock(args.config) if write else contextlib.nullcontext():
        if args.command == 'init':
            result = {'config': str(args.config), 'store': config['store']}
        elif args.command == 'catalog':
            result = importer.catalog()
        elif args.command == 'sync':
            if not importer.inventory['repos']:
                importer.catalog()
            result = importer.sync(['source', 'metadata', 'history', 'extras'] if args.phase == 'all' else [args.phase], args.repo, args.max_repos, args.deadline)
            importer.assets()
        elif args.command == 'assets':
            from scripts.ailab_assets import asset_plan, fetch_assets, recover_assets_from_git
            if args.action == 'discover':
                result = importer.assets()
            elif args.action == 'fetch':
                result = fetch_assets(importer, args.max_bytes, args.repo, args.asset, args.deadline, args.retry_gaps)
            elif args.action == 'recover':
                result = recover_assets_from_git(importer, args.repo, args.asset, min(args.max_bytes, 256 * 1024**2))
            elif args.action == 'snapshot-current':
                from scripts.ailab_current import capture_current
                result = capture_current(importer,args.repo,args.asset,min(args.max_bytes,256*1024**2))
            else:
                result = [{k: v for k, v in item.items() if k != 'files'} for item in asset_plan(importer)
                          if (not args.repo or item['repository'] in args.repo or item['repository'].split('/')[-1] in args.repo)
                          and (not args.asset or item['asset_id'] in args.asset)]
        elif args.command == 'status':
            result = importer.status()
            if args.summary:
                result.pop('gaps')
        elif args.command == 'coverage':
            from scripts.ailab_coverage import coverage
            result = coverage(importer)
        elif args.command == 'verify':
            from scripts.ailab_verify import verify_store, verify_local_captures
            result = verify_local_captures(importer) if args.local_captures else verify_store(importer, args.deadline, args.retry_failures)
        elif args.command == 'restore':
            from scripts.ailab_verify import restore_asset
            result = restore_asset(importer, args.repo, args.asset, args.file, args.max_bytes, args.version)
        elif args.command == 'worktrees':
            from scripts.ailab_worktrees import census, collect
            result = census(importer) if args.action == 'census' else collect(importer, args.max_bytes)
        elif args.command == 'databases':
            from scripts.ailab_databases import census, collect
            result = census(importer) if args.action == 'census' else collect(importer, args.max_bytes)
        elif args.command == 'search':
            result = importer.search(args.query, args.limit)
        elif args.command == 'read':
            result = importer.content(args.repo, args.path)
        elif args.command == 'lfs':
            from scripts.ailab_lfs import inventory, collect
            result = collect(importer, args.max_bytes) if args.action == 'fetch' else inventory(importer)
        elif args.command == 'dependencies':
            from scripts.ailab_dependencies import discover,collect
            result = collect(importer) if args.action == 'fetch' else discover(importer)
        else:
            from scripts.ailab_graph import graph_command
            result = graph_command(importer, args.action, args.question)
        print(json.dumps(result, ensure_ascii=False, indent=2))
    return int(isinstance(result, dict) and (result.get('failed', 0) > 0 or result.get('status') in ('FAILED', 'STOPPED_AFTER_THREE_CONSECUTIVE_FAILURES')))


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        print(json.dumps({'ok': False, 'error': safe_error(exc)}), file=sys.stderr)
        raise SystemExit(1)
