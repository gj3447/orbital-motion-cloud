#!/usr/bin/env python3
"""Acquire OMC tools inside proxmox-scratch; never start a cluster or install system packages.

Published release hashes are checked before unpacking. Source-only packages use
exact upstream commits, retained archive digests and bounded extraction. The
local manifest distinguishes binaries, source readiness and acquisition errors.
"""
import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import signal
import urllib.error
import urllib.parse
import urllib.request
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts.ops_catalog import TOOLS

MAX_DOWNLOAD = 768 * 1024**2
MAX_EXPANDED = 3 * 1024**3


def require(ok, message):
    if not ok:
        raise ValueError(message)


def get(url, maximum=8*1024**2):
    require(url.startswith('https://'), 'HTTPS required')
    with urllib.request.urlopen(urllib.request.Request(url, headers={'User-Agent': 'OMC-operations/1'}), timeout=45) as response:
        raw = response.read(maximum + 1)
    require(len(raw) <= maximum, 'metadata exceeds limit')
    return raw


def api(repo, path):
    return json.loads(get('https://api.github.com/repos/' + repo + '/' + path))


def save(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix('.pending')
    temporary.write_text(json.dumps(value, indent=2, ensure_ascii=False) + '\n')
    temporary.replace(path)


def download(url, target, sha256=None):
    require(url.startswith('https://'), 'HTTPS required')
    if target.exists() and sha256 and hashlib.file_digest(target.open('rb'), 'sha256').hexdigest() == sha256:
        return sha256
    partial = target.with_suffix(target.suffix + '.partial')
    h = hashlib.sha256(); count = 0
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers={'User-Agent': 'OMC-operations/1'}), timeout=60) as response, partial.open('wb') as output:
            while chunk := response.read(1024*1024):
                count += len(chunk); require(count <= MAX_DOWNLOAD, 'download exceeds byte limit')
                h.update(chunk); output.write(chunk)
        require(not sha256 or h.hexdigest() == sha256, 'release checksum mismatch')
        partial.replace(target)
        return h.hexdigest()
    finally:
        partial.unlink(missing_ok=True)


def untar(archive, target):
    target.mkdir(parents=True, exist_ok=True)
    with tarfile.open(archive) as tar:
        members = tar.getmembers()
        require(len(members) <= 100000 and sum(m.size for m in members) <= MAX_EXPANDED, 'archive expansion bound')
        # Python data filter rejects traversal, external links and special files.
        tar.extractall(target, members=members, filter='data')


def unzip(archive, target):
    with zipfile.ZipFile(archive) as z:
        require(sum(x.file_size for x in z.infolist()) <= MAX_EXPANDED, 'zip expansion bound')
        for name in z.namelist():
            require((target/name).resolve().is_relative_to(target.resolve()), 'zip path escapes target')
        z.extractall(target)


def grafana_cli_profile(archive, target):
    """Extract CLI/API prerequisites; retain the complete verified UI .deb.

    Reading ar/tar avoids maintainer scripts and thousands of unused browser
    bundles on NFS. This profile deliberately does not claim a complete web UI.
    """
    with archive.open('rb') as stream:
        require(stream.read(8) == b'!<arch>\n', 'Expected Debian ar archive')
        while header := stream.read(60):
            require(len(header) == 60 and header[-2:] == b'`\n', 'Invalid ar header')
            size = int(header[48:58]); name = header[:16].decode().strip().rstrip('/')
            if name.startswith('data.tar'):
                total = 0
                with tarfile.open(fileobj=stream, mode='r|*') as tar:
                    for index, member in enumerate(tar):
                        total += member.size
                        require(index < 100000 and total <= MAX_EXPANDED, 'Grafana expansion bound')
                        relative = member.name.removeprefix('./')
                        base = 'usr/share/grafana/'
                        if relative.startswith(tuple(base+p for p in ('bin/', 'conf/', 'public/views/', 'public/app/plugins/', 'data/plugins-bundled/prometheus/'))) or relative in (base+'VERSION', base+'LICENSE'):
                            tar.extract(member, target, filter='data')
                return
            stream.seek(size+(size % 2), 1)
    raise ValueError('Debian data archive missing')


def binary_preference(path):
    # Portable Netdata archives also carry /opt/netdata shell launchers. Prefer
    # their actual ELF executable, which runs from the registered artifact path.
    with path.open('rb') as stream: elf = stream.read(4) == b'\x7fELF'
    return (not elf, len(path.parts))


def command(argv, **kwargs):
    # A timeout must not orphan extraction grandchildren. /proc child identities
    # are sampled immediately before termination; no global name-based kills.
    if kwargs.pop('capture_output', False):
        kwargs['stdout'] = subprocess.PIPE; kwargs['stderr'] = subprocess.PIPE
    process = subprocess.Popen(argv, **kwargs)
    try:
        stdout, stderr = process.communicate(timeout=1800)
    except subprocess.TimeoutExpired:
        def children(pid):
            result = []
            path = Path(f'/proc/{pid}/task/{pid}/children')
            for child in path.read_text().split() if path.exists() else []:
                child = int(child); result.extend(children(child)); result.append(child)
            return result
        for pid in children(process.pid):
            try: os.kill(pid, signal.SIGTERM)
            except ProcessLookupError: pass
        process.kill(); process.wait(); raise
    result = subprocess.CompletedProcess(argv, process.returncode, stdout, stderr)
    result.check_returncode(); return result


def acquire(tool, base):
    repo, binaries, _, docs = TOOLS[tool]
    target = base/tool
    target.mkdir(exist_ok=True)
    entry = {'id': tool, 'repository': 'https://github.com/'+repo, 'docs': docs, 'executables': {}, 'artifacts': []}
    def artifact(url, filename, expected=None):
        path = target/filename
        checksum = download(url, path, expected)
        entry['artifacts'].append({'url': url, 'path': str(path), 'sha256': checksum,
                                  'verification': 'UPSTREAM_SHA256' if expected else 'EXACT_COMMIT_HTTPS_ARCHIVE'})
        return path
    if tool in ('prometheus', 'node-exporter', 'blackbox-exporter', 'cadvisor', 'grafana', 'netdata'):
        release = api(repo, 'releases/latest'); version = release['tag_name']; entry['version'] = version
        if tool == 'grafana':
            candidates = [a for a in release['assets'] if a['name'].startswith('grafana_') and a['name'].endswith('_linux_amd64.deb')]
        elif tool == 'netdata':
            candidates = [a for a in release['assets'] if a['name'] == f'netdata-x86_64-{version}.gz.run']
        elif tool == 'cadvisor':
            candidates = [a for a in release['assets'] if a['name'].endswith('-linux-amd64')]
        else:
            candidates = [a for a in release['assets'] if a['name'].endswith('.linux-amd64.tar.gz')]
        require(len(candidates) == 1, 'unambiguous Linux amd64 asset required')
        a = candidates[0]; checksum = a.get('digest', '')
        require(checksum and re.fullmatch(r'sha256:[0-9a-f]{64}', checksum), 'upstream asset digest missing')
        archive = artifact(a['browser_download_url'], a['name'], checksum[7:])
        if tool == 'grafana':
            grafana_cli_profile(archive, target/'root')
            entry['runtime_profile'] = 'CLI_API; complete browser assets retained in verified Debian archive'
        elif tool == 'netdata':
            # Parse the authenticated makeself archive without running its root
            # installer. Its gzip payload begins after the declared header lines.
            with archive.open('rb') as handle:
                header = handle.read(65536).decode(errors='replace')
                match = re.search(r'^skip="(\d+)"$', header, re.M)
                require(match and 1 <= int(match[1]) <= 4096, 'Bounded makeself header required')
                handle.seek(0)
                for _ in range(int(match[1])): handle.readline(65536)
                require(handle.peek(2)[:2] == b'\x1f\x8b', 'Expected gzip makeself payload')
                total = 0
                omitted = []
                with tarfile.open(fileobj=handle, mode='r|gz') as tar:
                    for index, member in enumerate(tar):
                        total += member.size
                        require(index < 100000 and total <= MAX_EXPANDED, 'Archive expansion bound')
                        if (member.issym() or member.islnk()) and Path(member.linkname).is_absolute():
                            omitted.append({'path': member.name, 'target': member.linkname}); continue
                        if member.name.removeprefix('./') in ('bin/srv/netdata', 'bin/netdatacli'):
                            tar.extract(member, target/'root', filter='data')
                entry['omitted_appliance_links'] = omitted
                entry['runtime_profile'] = 'PORTABLE_CLI; complete appliance and plugins retained in verified archive'
        elif tool == 'cadvisor':
            archive.chmod(0o755); entry['executables']['cadvisor'] = str(archive)
        else:
            untar(archive, target/'root')
    elif tool == 'haproxy':
        # apt download uses the configured authenticated package index; extraction
        # does not execute maintainer scripts or change /usr or systemd.
        command(['apt-get', 'download', 'haproxy', 'liblua5.4-0', 'libopentracing-c-wrapper0t64', 'libopentracing1'], cwd=target, stdout=subprocess.DEVNULL)
        for package in target.glob('*.deb'):
            command(['dpkg-deb', '--extract', str(package), str(target/'root')])
            entry['artifacts'].append({'path': str(package), 'sha256': hashlib.file_digest(package.open('rb'), 'sha256').hexdigest(),
                                      'verification': 'APT_AUTHENTICATED_INDEX'})
        entry['version'] = command(['dpkg-deb', '-f', str(next(target.glob('haproxy_*.deb'))), 'Version'], capture_output=True, text=True).stdout.strip()
    elif tool in ('helm', 'kubernetes', 'nomad'):
        if tool == 'helm':
            version = api(repo, 'releases/latest')['tag_name']; filename = f'helm-{version}-linux-amd64.tar.gz'
            url = 'https://get.helm.sh/' + filename; checksum = get(url+'.sha256sum').decode().split()[0]
        elif tool == 'kubernetes':
            version = get('https://dl.k8s.io/release/stable.txt').decode().strip(); filename = 'kubectl'
            require(re.fullmatch(r'v\d+\.\d+\.\d+', version), 'Kubernetes stable version')
            url = f'https://dl.k8s.io/release/{version}/bin/linux/amd64/kubectl'; checksum = get(url+'.sha256').decode().strip()
        else:
            release = json.loads(get('https://api.releases.hashicorp.com/v1/releases/nomad/latest'))
            version = release['version']; filename = f'nomad_{version}_linux_amd64.zip'
            url = f'https://releases.hashicorp.com/nomad/{version}/{filename}'
            sums = get(f'https://releases.hashicorp.com/nomad/{version}/nomad_{version}_SHA256SUMS').decode().splitlines()
            checksum = next(line.split()[0] for line in sums if line.split()[-1] == filename)
        require(re.fullmatch(r'[0-9a-f]{64}', checksum), 'published checksum required')
        archive = artifact(url, filename, checksum); entry['version'] = version
        if tool == 'helm': untar(archive, target/'root')
        elif tool == 'nomad':
            unzip(archive, target/'root'); (target/'root/nomad').chmod(0o755)
        else: archive.chmod(0o755); entry['executables']['kubectl'] = str(archive)
    elif tool == 'ray':
        version = json.loads(get('https://pypi.org/pypi/ray/json'))['info']['version']; entry['version'] = version
        uv = shutil.which('uv'); require(uv, 'uv is required for isolated Ray installation')
        command([uv, 'venv', '--no-project', '--no-python-downloads', str(target/'venv')])
        command([uv, 'pip', 'install', '--python', str(target/'venv/bin/python'), '--cache-dir', str(base/'uv-cache'), f'ray[default]=={version}'])
        entry['executables']['ray'] = str(target/'venv/bin/ray')
        command([uv, 'pip', 'freeze', '--python', str(target/'venv/bin/python')], stdout=(target/'requirements.lock').open('w'))
        entry['dependency_lock'] = str(target/'requirements.lock')
    else:
        # GPU/cluster components remain source/chart ready on this CPU gateway.
        # Exact commits are fetched without clone hooks, submodules or execution.
        try:
            release = api(repo, 'releases/latest'); ref = release['tag_name']
        except urllib.error.HTTPError as error:
            if error.code != 404: raise
            ref = api(repo, 'tags?per_page=1')[0]['name']
        commit = api(repo, 'commits/'+urllib.parse.quote(ref, safe=''))['sha']
        require(re.fullmatch(r'[0-9a-f]{40}', commit), 'exact upstream commit required')
        entry.update(version=ref, commit=commit)
        archive = artifact(f'https://codeload.github.com/{repo}/tar.gz/{commit}', commit+'.tar.gz')
        # GPU/cluster owners can expand this complete archive in their build
        # environment; unused vendor files need not be unpacked on this gateway.
        entry['source'] = str(archive); entry['source_kind'] = 'PINNED_SOURCE_ARCHIVE'
    if not entry['executables']:
        for binary in binaries:
            candidates = [p for p in (target/'root').rglob(binary) if p.is_file() and os.access(p, os.X_OK)] if (target/'root').exists() else []
            if candidates:
                entry['executables'][binary] = str(sorted(candidates, key=binary_preference)[0])
    require(entry['executables'] or entry.get('source'), 'No usable executable or source tree acquired')
    entry['status'] = 'BINARIES_READY' if entry['executables'] else 'SOURCE_READY'
    if (target/'root/usr/lib/x86_64-linux-gnu').exists():
        entry['library_path'] = str(target/'root/usr/lib/x86_64-linux-gnu')
    entry['binary_sha256'] = {name: hashlib.file_digest(Path(path).open('rb'), 'sha256').hexdigest()
                              for name, path in entry['executables'].items()}
    for path in entry['executables'].values():
        with Path(path).open('rb') as stream: elf = stream.read(4) == b'\x7fELF'
        if elf:
            env = os.environ.copy()
            if entry.get('library_path'): env['LD_LIBRARY_PATH'] = entry['library_path']
            result = subprocess.run(['ldd', path], capture_output=True, text=True, timeout=15, env=env)
            require('not found' not in result.stdout, 'Missing shared libraries: '+result.stdout[-1500:])
    return entry


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--only', nargs='+', choices=sorted(TOOLS))
    p.add_argument('--state', default=str(ROOT/'.local/ops/install.json'))
    p.add_argument('--tools-dir', help='Reuse this retained artifact tools directory for an interrupted acquisition')
    p.add_argument('--refresh', action='store_true', help='Reacquire selected entries; keep existing release archives')
    args = p.parse_args(argv)
    require(os.uname().machine == 'x86_64' and sys.platform == 'linux', 'installer currently supports Linux x86_64 gateway')
    artifact_root = os.environ.get('STORAGE_ARTIFACT_DIR')
    require(artifact_root, 'Use proxmox-scratch run ... -- python3 deploy/install_ops_tools.py')
    state = Path(args.state).resolve(); state.parent.mkdir(parents=True, exist_ok=True)
    with state.with_suffix('.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        data = json.loads(state.read_text()) if state.exists() else {'schema': 'omc-ops-install/1', 'tools': {}}
        require(data['schema'] == 'omc-ops-install/1', 'installation state schema')
        base = Path(args.tools_dir).resolve() if args.tools_dir else Path(artifact_root)/'tools'; base.mkdir(exist_ok=True)
        failed = []
        for tool in args.only or TOOLS:
            previous = data['tools'].get(tool, {})
            ready = previous.get('status') in ('BINARIES_READY', 'SOURCE_READY')
            paths = list(previous.get('executables', {}).values()) or [previous.get('source', '')]
            if ready and previous.get('executables'):
                for name, path in previous['executables'].items():
                    if not Path(path).is_file(): ready = False; break
                    with Path(path).open('rb') as stream:
                        if hashlib.file_digest(stream, 'sha256').hexdigest() != previous.get('binary_sha256', {}).get(name):
                            ready = False; break
            if not args.refresh and ready and paths and all(path and Path(path).exists() for path in paths):
                print(json.dumps({'tool': tool, 'status': 'REUSED'}), flush=True); continue
            try:
                print(json.dumps({'tool': tool, 'status': 'ACQUIRING'}), flush=True)
                entry = acquire(tool, base)
            except Exception as error:
                entry = {'id': tool, 'status': 'ACQUISITION_FAILED', 'error': str(error)[:800]}; failed.append(tool)
            data['tools'][tool] = entry; data['updated_at_epoch'] = time.time(); save(state, data)
            print(json.dumps({'tool': tool, 'status': entry['status'], 'error': entry.get('error')}), flush=True)
        return bool(failed)


if __name__ == '__main__':
    raise SystemExit(main())
