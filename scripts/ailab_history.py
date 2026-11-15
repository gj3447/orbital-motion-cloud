"""Native Git history acquisition. Credentials and original checkouts stay on Dell."""
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
from urllib.parse import quote

from scripts.ailab_import import atomic, now, validate_name

FULL_FSCK_TIMEOUT_SECONDS = 1800


def history_command(history):
    bare = Path(history['git_directory']).resolve()
    return ['git', '-c', 'safe.directory=' + str(bare), '-C', str(bare)]


def read_blob(history, commit, path, limit=2 * 1024 * 1024):
    from scripts.ailab_import import allowed_path
    if not allowed_path(path) or not re.fullmatch('[0-9a-f]{40}', commit):
        raise ValueError('UNSAFE_GIT_CONTENT_REFERENCE')
    base = history_command(history)
    header = subprocess.run([*base, 'cat-file', '--batch-check=%(objectname) %(objecttype) %(objectsize)'],
                            input=(commit + ':' + path + '\n').encode(), capture_output=True, check=True, timeout=15).stdout.decode().strip().split()
    if len(header) != 3 or header[1] != 'blob' or int(header[2]) > limit:
        return None
    oid, _, length = header
    data = subprocess.run([*base, 'cat-file', 'blob', oid], capture_output=True, check=True, timeout=15).stdout
    if len(data) != int(length) or hashlib.sha1(f'blob {len(data)}\0'.encode() + data).hexdigest() != oid:
        raise ValueError('GIT_SEARCH_BLOB_MISMATCH')
    return data


def search_history(importer, repo, history, text, limit):
    from scripts.ailab_import import TEXT_SUFFIXES, allowed_path, read
    manifest = read(history['manifest'])
    commit = manifest['refs'].get('refs/heads/' + repo['default_branch'])
    if not commit:
        return []
    command = ['timeout', '--kill-after=5', '30', *history_command(history), 'grep', '--no-textconv', '--no-color',
               '--threads=1', '-n', '-z', '-I', '-F', '-i', '-m', str(limit), '-e', text, commit, '--',
               *['*' + suffix for suffix in sorted(TEXT_SUFFIXES)]]
    proc = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    hits, cache = [], {}
    def field():
        data = bytearray()
        for _ in range(8192):
            byte = proc.stdout.read(1)
            if not byte:
                return None
            if byte == b'\0':
                return bytes(data)
            data += byte
        raise ValueError('GIT_GREP_FIELD_LIMIT')
    try:
        while (raw := field()) is not None:
            number = field()
            line = proc.stdout.readline(2 * 1024 * 1024 + 1)
            if not line.endswith(b'\n'):
                while line and not line.endswith(b'\n'):
                    line = proc.stdout.readline(2 * 1024 * 1024 + 1)
                continue
            path = raw.decode('utf-8').removeprefix(commit + ':')
            if not allowed_path(path) or '\n' in path or '\r' in path:
                continue
            if path not in cache:
                data = read_blob(history, commit, path)
                cache[path] = hashlib.sha256(data).hexdigest() if data is not None else None
            if cache[path] is None:
                continue
            line_number = int(number)
            hits.append({'repository': repo['full_name'], 'commit': commit, 'path': path, 'line': line_number,
                         'text': line.decode('utf-8', errors='replace').rstrip('\n')[:500], 'sha256': cache[path],
                         'url': f'https://github.com/{repo["full_name"]}/blob/{commit}/{quote(path)}#L{line_number}',
                         'authority': 'SOURCE_DOCUMENT', 'storage': 'VERIFIED_GIT_OBJECT'})
            if len(hits) >= limit:
                break
    finally:
        if proc.poll() is None:
            proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
        proc.stdout.close()
    if len(hits) < limit and proc.returncode not in (0, 1):
        raise ValueError('GIT_SEARCH_FAILED_OR_TIME_BUDGET')
    return hits


def parse_refs(raw):
    refs = {}
    for line in raw.decode().splitlines():
        sha, ref = line.split('\t', 1)
        if ref.endswith('^{}'):
            continue
        if not re.fullmatch('[0-9a-f]{40}', sha) or not ref.startswith(('refs/heads/', 'refs/tags/')):
            raise ValueError('INVALID_ADVERTISED_GIT_REF')
        if any(c in ref for c in (' ', '\n', '\r', ':', '\\')) or '..' in ref:
            raise ValueError('UNSAFE_GIT_REF')
        refs[ref] = sha
    return refs


def collect_history(importer, repo, state, local_root=None, wiki=False):
    remote = importer.remote
    name = validate_name(repo['full_name']) + ('.wiki' if wiki else '')
    url = 'https://github.com/' + name + '.git'
    git = ['git', '-c', 'credential.helper=', '-c', 'credential.helper=!' + importer.config['gh'] + ' auth git-credential',
           '-c', 'gc.auto=0', '-c', 'fetch.unpackLimit=1', '-c', 'pack.threads=2', '-c', 'pack.windowMemory=64m']
    refs = parse_refs(remote.run(['env', 'GIT_TERMINAL_PROMPT=0', *git, 'ls-remote', '--heads', '--tags', url]))
    if not refs:
        return {'status': 'EMPTY', 'observed_at': now(), 'refs': 0}
    version = hashlib.sha256(json.dumps(refs, sort_keys=True).encode()).hexdigest()
    previous = state['components'].get('extras', {}).get('wiki', {}) if wiki else state['components'].get('history', {})
    if previous.get('version') == version and previous.get('status') == 'VERIFIED' and Path(previous['manifest']).is_file():
        return {**{k: v for k, v in previous.items() if k not in ('last_refresh_error', 'last_refresh_at')}, 'checked_at': now()}
    pressure = json.loads(remote.run(['/data/kjra/.local/bin/ailab-rebalance', 'status', '--json']))
    if pressure['host']['available'] < 20 * 1024**3 or pressure['host']['memory']['some'] > 20:
        raise ValueError('DELL_OWNER_MEMORY_PRESSURE')
    base = '/var/tmp/kjra-scratch/omc-ailab-export'
    path = f'{base}/{int(repo["id"])}' + ('.wiki.git' if wiki else '.git')
    # Only our export cache is written; no company working tree/ref is changed.
    remote.run(['install', '-d', '-m', '700', base, path])
    remote.run(['git', 'init', '--bare', '--quiet', path])
    prefix = 'refs/omc/' + version + '/'
    refspecs = [sha + ':' + prefix + ref.removeprefix('refs/') for ref, sha in refs.items()]
    batch = ['/data/kjra/.local/bin/ailab-batch', '--mem', '1G', '--name', 'omc-history', '--']
    remote.run(['timeout', '--kill-after=15', '1800', *batch, 'env', 'GIT_TERMINAL_PROMPT=0',
                *git, '-C', path, 'fetch', '--quiet', '--atomic', '--no-tags', '--no-auto-maintenance',
                '--no-write-fetch-head', url, *refspecs], timeout=1830)
    destination = Path(local_root) if local_root else importer.root / ('wiki' if wiki else 'history') / str(repo['id'])
    destination.mkdir(parents=True, exist_ok=True, mode=0o700)
    bare = destination / 'repository.git'
    if not bare.exists():
        subprocess.run(['git', 'init', '--bare', '--quiet', '--template=', str(bare)], check=True)
    # Exact private directory, not a global safe.directory wildcard. NFS maps UID.
    local = ['git', '-c', 'safe.directory=' + str(bare.resolve()), '-c', 'gc.auto=0', '-c', 'fetch.unpackLimit=1', '-C', str(bare)]
    env = {**os.environ, 'GIT_SSH_COMMAND': 'ssh -o BatchMode=yes -o ConnectTimeout=15 -o ServerAliveInterval=20 -o ServerAliveCountMax=3',
           'GIT_TERMINAL_PROMPT': '0'}
    upload = shlex.join([*batch, 'git-upload-pack'])
    subprocess.run([*local, 'fetch', '--quiet', '--atomic', '--no-tags', '--no-auto-maintenance', '--no-write-fetch-head',
                    '--upload-pack=' + upload, importer.config['gateway'] + ':' + path, prefix + '*:' + prefix + '*'],
                   env=env, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=1800, check=True)
    subprocess.run([*local, 'fsck', '--full', '--no-dangling'], stdout=subprocess.DEVNULL,
                   stderr=subprocess.PIPE, timeout=FULL_FSCK_TIMEOUT_SECONDS, check=True)
    output = subprocess.run([*local, 'for-each-ref', '--format=%(objectname) %(refname)', prefix],
                            check=True, capture_output=True, text=True).stdout
    actual = {ref.removeprefix(prefix): sha for sha, ref in (line.split(' ', 1) for line in output.splitlines())}
    expected = {ref.removeprefix('refs/'): sha for ref, sha in refs.items()}
    if actual != expected:
        raise ValueError('GIT_HISTORY_REF_MISMATCH')
    manifest = destination / f'{version}.json'
    atomic(manifest, {'schema': 'omc-ailab-history/1', 'repository': name, 'repo_id': repo['id'], 'origin': url,
                      'observed_at': now(), 'refs': refs, 'namespace': prefix, 'git_directory': str(bare),
                      'verification': 'GIT_FSCK_FULL_AND_EXACT_ADVERTISED_HEADS_TAGS', 'authority': 'SOURCE_DOCUMENT'})
    return {'status': 'VERIFIED', 'observed_at': now(), 'version': version, 'manifest': str(manifest),
            'refs': len(refs), 'git_directory': str(bare)}
