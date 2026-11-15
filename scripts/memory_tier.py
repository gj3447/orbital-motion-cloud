"""Bounded disk-backed blocks for a pinned, closed artifact.

This data adapter does not allocate host resources or migrate live processes.
The ops entry point requires an existing managed run. Its readback consumes the
disk tier after clearing RAM; a source hash match alone is not a restore proof.
"""
from collections import OrderedDict
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import resource
import stat
import subprocess
import time
import uuid


MAX_INPUT = 1024**3
MAX_JSON = 4 * 1024**2


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def direct(path):
    p = Path(path).absolute()
    require(p.resolve() == p, 'Direct path required')
    return p


def identity(st):
    return [st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns]


def read_regular(path, limit):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        before = os.fstat(fd)
        require(stat.S_ISREG(before.st_mode) and before.st_size <= limit, 'Bounded regular file required')
        with os.fdopen(fd, 'rb', closefd=False) as stream:
            raw = stream.read(limit + 1)
        require(len(raw) <= limit and identity(os.fstat(fd)) == identity(before) and
                identity(os.stat(path, follow_symlinks=False)) == identity(before), 'File changed during read')
        return raw
    finally:
        os.close(fd)


def atomic(path, raw):
    """Publish only complete bytes; an interrupted pending file is never read."""
    temp = path.parent / ('pending-' + uuid.uuid4().hex)
    try:
        fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, 'wb') as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, path)
        fd = os.open(path.parent, os.O_DIRECTORY | os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    finally:
        temp.unlink(missing_ok=True)


class DiskBlocks:
    """Write-through block cache with a strict bound on retained Python bytes."""
    def __init__(self, root, cache_bytes, block_bytes, storage_identity=None):
        require(type(block_bytes) is int and 65536 <= block_bytes <= 4 * 1024**2,
                'Block budget must be 64KiB..4MiB')
        require(type(cache_bytes) is int and block_bytes <= cache_bytes <= 32 * 1024**2,
                'Cache budget must hold one block and be at most 32MiB')
        self.root = direct(root)
        require(self.root.is_dir(), 'Existing disk tier required')
        metadata = self.root.stat()
        self.directory_identity = identity(metadata)[:2]
        self.storage_identity = storage_identity or {'uid_view':os.getuid(), 'gid_view':os.getgid(), 'device':metadata.st_dev}
        require(isinstance(self.storage_identity,dict) and set(self.storage_identity)=={'uid_view','gid_view','device'} and
                all(type(x) is int and x>=0 for x in self.storage_identity.values()), 'Explicit storage identity view required')
        self.check()
        self.cache_bytes, self.block_bytes = cache_bytes, block_bytes
        self.cache = OrderedDict()
        self.current = self.peak = self.written = self.read = self.reused = 0

    def check(self):
        metadata = self.root.stat()
        require(direct(self.root).is_dir() and identity(metadata)[:2] == self.directory_identity,
                'Disk tier identity changed')
        require({'uid_view':metadata.st_uid,'gid_view':metadata.st_gid,'device':metadata.st_dev} == self.storage_identity and
                metadata.st_mode & 0o022 == 0, 'Disk tier storage identity or write permissions changed')

    def path(self, key):
        require(isinstance(key, str) and re.fullmatch('[a-f0-9]{64}', key), 'Invalid block key')
        self.check()
        return self.root / (key + '.block')

    def remember(self, key, data):
        if key in self.cache:
            self.current -= len(self.cache.pop(key))
        while self.cache and self.current + len(data) > self.cache_bytes:
            self.current -= len(self.cache.popitem(last=False)[1])
        self.cache[key] = data
        self.current += len(data)
        self.peak = max(self.peak, self.current)
        require(self.current <= self.cache_bytes, 'RAM cache budget exceeded')

    def get(self, key):
        self.check()
        if key in self.cache:
            data = self.cache.pop(key)
            self.cache[key] = data
            return data
        data = read_regular(self.path(key), self.block_bytes)
        require(hashlib.sha256(data).hexdigest() == key, 'Disk block digest mismatch')
        self.read += len(data)
        self.remember(key, data)
        return data

    def put(self, data):
        require(0 < len(data) <= self.block_bytes, 'Invalid block size')
        key = hashlib.sha256(data).hexdigest()
        path = self.path(key)
        if path.exists() or path.is_symlink():
            existing = read_regular(path, self.block_bytes)
            require(existing == data, 'Existing disk block differs')
            self.reused += len(data)
        else:
            atomic(path, data)
            self.written += len(data)
        self.remember(key, data)
        return key

    def clear_memory(self):
        self.cache.clear()
        self.current = 0


def audit(source, expected_sha256, store, *, source_uid, block_bytes=1024**2,
          cache_bytes=4 * 1024**2, release=True, checkpoint=None, storage_identity=None):
    """Stage and consume one immutable artifact; revalidate on every resume.

    checkpoint is a test/embedding callback, not a retry or authority provider.
    The retained-block bound excludes the current I/O block, hash state, metadata
    and interpreter overhead; the native cgroup enforces total process memory.
    """
    require(isinstance(expected_sha256, str) and re.fullmatch('[a-f0-9]{64}', expected_sha256),
            'Pinned SHA-256 required')
    require(isinstance(source_uid, str) and 0 < len(source_uid) <= 512, 'Source UID required')
    source, store = direct(source), direct(store)
    require(not source.is_relative_to(store), 'Source cannot be inside its cache')
    require(type(release) is bool, 'Explicit release policy required')
    before = source.stat(follow_symlinks=False)
    require(stat.S_ISREG(before.st_mode) and 0 < before.st_size <= MAX_INPUT,
            'Closed artifact must be a regular file of at most 1GiB')
    store.mkdir(mode=0o700, parents=False, exist_ok=True)
    lock_fd = os.open(store / '.lock', os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        lock_stat = os.fstat(lock_fd)
        require(stat.S_ISREG(lock_stat.st_mode) and lock_stat.st_nlink == 1, 'Linked/nonregular cache lock rejected')
        fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return _audit(source, expected_sha256, store, before, source_uid, block_bytes,
                      cache_bytes, release, checkpoint, storage_identity)
    finally:
        os.close(lock_fd)


def _audit(source, expected, store, before, uid, block_bytes, cache_bytes, release, checkpoint, storage_identity):
    blocks = DiskBlocks(store, cache_bytes, block_bytes, storage_identity)
    state_path = store / 'manifest.json'
    binding = {'source_uid': uid, 'source': str(source), 'source_sha256': expected,
               'source_identity': identity(before), 'block_bytes': block_bytes,
               'cache_bytes': cache_bytes, 'directory_identity': blocks.directory_identity,
               'storage_identity': blocks.storage_identity}
    old = json.loads(read_regular(state_path, MAX_JSON)) if state_path.exists() else None
    entries = list(store.iterdir())
    require(len(entries) <= MAX_INPUT//block_bytes+128, 'Cache directory entry bound exceeded')
    if old:
        require(old.get('schema') == 'omc-memory-tier-artifact/2' and old.get('binding') == binding,
                'Cache source/policy identity differs')
    else:
        require(all(p.name == '.lock' or re.fullmatch('pending-[a-f0-9]{32}', p.name)
                    for p in entries), 'Unregistered nonempty cache')
    # A process can die between fsync and rename. These files were never
    # published or consumed. Only exact private temporary names are discarded;
    # published blocks are independently compared with the pinned source below.
    recovered_pending = 0
    for item in entries:
        if re.fullmatch('pending-[a-f0-9]{32}', item.name):
            st = item.lstat()
            require(stat.S_ISREG(st.st_mode) and st.st_nlink == 1 and
                    (st.st_uid,st.st_gid,st.st_dev) == (blocks.storage_identity['uid_view'],blocks.storage_identity['gid_view'],blocks.storage_identity['device'])
                    and st.st_size <= max(MAX_JSON, block_bytes), 'Unsafe pending cache file')
            recovered_pending += st.st_size
            item.unlink()
    state = {'schema': 'omc-memory-tier-artifact/2', 'binding': binding,
             'status': 'STAGING', 'chunks': [], 'source_bytes': before.st_size}
    def save():
        blocks.check()
        raw = json.dumps(state, sort_keys=True, separators=(',', ':')).encode()
        require(len(raw) <= MAX_JSON, 'Manifest budget exceeded')
        atomic(state_path, raw)
    save()
    started = time.monotonic()
    digest = hashlib.sha256()
    staged_bytes = 0
    fd = os.open(source, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        require(identity(os.fstat(fd)) == identity(before), 'Source replaced before staging')
        with os.fdopen(fd, 'rb', closefd=False) as stream:
            while True:
                data = stream.read(block_bytes)
                if not data:
                    break
                staged_bytes += len(data)
                require(staged_bytes <= before.st_size, 'Source grew beyond pinned size')
                digest.update(data)
                state['chunks'].append([blocks.put(data), len(data)])
                if len(state['chunks']) % 16 == 0:
                    save()
                if checkpoint:
                    checkpoint(len(state['chunks']))
        require(identity(os.fstat(fd)) == identity(before) and
                identity(source.stat(follow_symlinks=False)) == identity(before), 'Source changed during staging')
        require(digest.hexdigest() == expected, 'Source digest mismatch')
    except BaseException:
        state['status'] = 'INCOMPLETE'
        save()
        raise
    finally:
        os.close(fd)
    state['status'] = 'RESTORING'
    save()
    blocks.clear_memory()
    restored = hashlib.sha256()
    restored_bytes = 0
    # Clearing RAM for every chunk makes this audit a disk readback even when
    # an artifact contains repeated blocks that would otherwise hit the cache.
    for key, size in state['chunks']:
        blocks.clear_memory()
        data = blocks.get(key)
        require(len(data) == size, 'Restored block size differs')
        restored.update(data)
        restored_bytes += len(data)
    require(restored_bytes == before.st_size and restored.hexdigest() == expected,
            'Restored artifact differs')
    state['status'] = 'VERIFIED'
    result = {'schema': 'omc-memory-tier-result/1', 'status': 'VERIFIED', 'source_uid': uid,
              'source_sha256': expected, 'source_bytes': before.st_size,
              'restored_sha256': restored.hexdigest(), 'restored_bytes': restored_bytes,
              'disk_written_bytes': blocks.written, 'reused_verified_bytes': blocks.reused,
              'disk_readback_bytes': blocks.read, 'peak_cached_payload_bytes': blocks.peak,
              'cache_budget_bytes': cache_bytes, 'process_peak_rss_bytes': resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * 1024,
              'elapsed_seconds': time.monotonic() - started, 'store': str(store),
              'released_payload_bytes': 0, 'recovered_pending_bytes': recovered_pending,
              'storage_identity_view': blocks.storage_identity,
              'scope': 'Closed artifact staging/readback; not arbitrary process RAM or KV offload'}
    state['result'] = result
    save()
    if release:
        release_verified(blocks, state, state_path)
    return result


def release_verified(blocks, state, state_path):
    """Release only this verified representation while its caller holds .lock."""
    require(state['status'] == 'VERIFIED' and
            state['binding']['directory_identity'] == blocks.directory_identity and
            state['binding']['storage_identity'] == blocks.storage_identity,
            'Only a verified, identity-matched representation can be released')
    blocks.clear_memory()
    for key in sorted({x[0] for x in state['chunks']}):
        path = blocks.path(key)
        st = path.lstat()
        require(stat.S_ISREG(st.st_mode) and st.st_nlink == 1 and
                (st.st_uid,st.st_gid,st.st_dev) == (blocks.storage_identity['uid_view'],blocks.storage_identity['gid_view'],blocks.storage_identity['device']),
                'Unsafe payload release')
        path.unlink()
        state['result']['released_payload_bytes'] += st.st_size
    state['status'] = 'RELEASED'
    blocks.check()
    atomic(state_path, json.dumps(state, sort_keys=True, separators=(',', ':')).encode())


def managed_store(value=None):
    """Require the native runner's scope and project tree, not just TMPDIR."""
    temp = direct(os.environ.get('TMPDIR', ''))
    artifacts = direct(os.environ.get('STORAGE_ARTIFACT_DIR', ''))
    cache = direct(os.environ.get('STORAGE_PROJECT_CACHE', ''))
    require(temp.name == 'tmp' and artifacts.name == 'artifacts' and
            temp.parent == artifacts.parent and temp.parent.parent.name == 'runs' and
            temp.parent.parent.parent == cache.parent and cache.name == 'cache',
            'Use proxmox-scratch run; managed paths missing')
    scope = Path('/proc/self/cgroup').read_text()
    match = re.search(r'/omc-managed-([a-f0-9]{32})\.scope(?:/|\n|$)', scope)
    require(match,
            'Native managed workload scope required')
    require(temp.is_dir() and artifacts.is_dir(), 'Managed storage unavailable')
    store = direct(value) if value else temp / 'memory-tier'
    require(store.is_relative_to(cache.parent / 'runs') and store.name == 'memory-tier' and
            store.parent.name == 'tmp', 'Cache must remain in this project managed scratch')
    command = [str(Path.home() / '.local/bin/proxmox-scratch'), 'jobs']
    result = subprocess.run(command, capture_output=True, text=True, timeout=15, check=True)
    require(len(result.stdout) <= MAX_JSON, 'Native lease response too large')
    jobs = json.loads(result.stdout)
    require(jobs.get('schema') == 'storage-jobs/v1' and jobs.get('owner') == 'gj3447/ORCA_SETTING/storage' and
            type(jobs.get('observed_epoch')) in (int,float) and 0 <= time.time()-jobs['observed_epoch'] <= 30,
            'Fresh native storage owner observation required')
    leases = jobs.get('leases', [])
    own = [x for x in leases if x.get('id') == match[1]]
    require(len(own) == 1 and own[0].get('supervisor_state') == 'LIVE' and
            own[0].get('child_pid') and own[0].get('project') == cache.parent.name.split('.lane-')[0] and
            own[0].get('boot_id') == Path('/proc/sys/kernel/random/boot_id').read_text().strip(),
            'Current managed lease not live or project differs')
    require(temp.parent.name.endswith('-'+own[0]['id']), 'Managed run directory differs from current lease')
    previous = store.parent.parent.name.rsplit('-', 1)[-1]
    require(previous == own[0]['id'] or not any(x.get('id') == previous and
            x.get('supervisor_state') == 'LIVE' for x in leases), 'Resume cache still has a live owner')
    return store, artifacts, own[0]


def managed_storage_identity(artifacts, lease):
    """Pin the admitted namespace's stat IDs, separately from process IDs.

    NFSv4 may present the server's squash principal as overflow IDs. These
    values describe the local storage view; the validated native lease is the
    authority. No caller-provided UID override is exposed by the ops CLI.
    """
    artifacts=direct(artifacts);run=artifacts.parent;project=run.parent.parent
    require(run.name.endswith('-'+lease['id']) and project.name.split('.lane-')[0]==lease['project'],
            'Storage identity must come from the admitted run')
    rows=[direct(p).stat() for p in (project,run,run/'tmp',artifacts)]
    expected=(rows[0].st_uid,rows[0].st_gid,rows[0].st_dev)
    require(all(stat.S_ISDIR(s.st_mode) and not s.st_mode & 0o022 and
                (s.st_uid,s.st_gid,s.st_dev)==expected for s in rows),
            'Managed namespace identity or write permissions differ')
    return dict(zip(('uid_view','gid_view','device'),expected))


def audit_installed(install, tool, artifact_index=0, *, store=None, cache_bytes=4 * 1024**2):
    root, artifacts, lease = managed_store(store)
    item = install['tools'][tool]
    require(type(artifact_index) is int and 0 <= artifact_index < len(item.get('artifacts', [])),
            'Registered artifact index required')
    source = item['artifacts'][artifact_index]
    require(source.get('verification') == 'UPSTREAM_SHA256', 'Upstream-verified artifact required')
    require(Path(source['path']).stat().st_size + MAX_JSON <= lease['budget_bytes'],
            'Artifact and metadata exceed managed growth reservation')
    result = audit(source['path'], source['sha256'], root,
                   source_uid=f'omc:tool-artifact:{tool}:{source["sha256"]}', cache_bytes=cache_bytes,
                   storage_identity=managed_storage_identity(artifacts,lease))
    result['managed_lease_id'] = lease['id']
    atomic(artifacts / 'memory-tier-result.json', json.dumps(result, indent=2).encode() + b'\n')
    return result
