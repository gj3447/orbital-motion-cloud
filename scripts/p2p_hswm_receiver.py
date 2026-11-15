#!/usr/bin/env python3
"""Select, revoke and read a research snapshot through a current-use gate.

The private selection directory belongs to the local OS user. V2 selections
require fresh decisions from a pinned remote query owner. Neither selection nor
query permission grants canonical publication or workload execution.
Received files and cached validation receipts never supply authority.
"""
import argparse
from contextlib import contextmanager
import fcntl
import json
import math
import os
from pathlib import Path
import stat
import subprocess
import tempfile
import time
import zipfile

try:
    from . import p2p_hswm_probe as snapshot, p2p_transfer as transport
    from .placement import Refused, atomic, require
    from .rebalance_corpus import read_bytes
    from .rebalance_canonical import _bounded_run
except ImportError:
    import p2p_hswm_probe as snapshot, p2p_transfer as transport
    from placement import Refused, atomic, require
    from rebalance_corpus import read_bytes
    from rebalance_canonical import _bounded_run

SCHEMA = 'omc-local-snapshot-selection/1'
OWNER_SCHEMA = 'omc-local-snapshot-selection/2'
SCOPE = 'LOCAL_RESEARCH_QUERY_ONLY'
FIELDS = {'schema', 'scope', 'revision', 'status', 'archive_sha256', 'size_bytes',
          'model_sha256', 'peer_id', 'expires_at'}


def _private(info, directory=False):
    require((stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode)) and
            info.st_uid == os.geteuid() and info.st_mode & 0o077 == 0,
            'Selection must be private and owned by the current OS user')
    if not directory:
        require(info.st_nlink == 1, 'Selection hard links are forbidden')


@contextmanager
def _locked(directory, *, write=False, create=False):
    root = Path(directory).absolute()
    require(root.resolve() == root and not root.is_symlink(), 'Direct selection directory required')
    if create:
        root.mkdir(mode=0o700, exist_ok=True)
    _private(root.stat(), directory=True)
    fd = os.open(root / '.lock', os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        _private(os.fstat(fd))
        try:
            fcntl.flock(fd, (fcntl.LOCK_EX if write else fcntl.LOCK_SH) | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise Refused('Selection busy; retry the same expected revision') from error
        yield root / 'selection.json'
    finally:
        os.close(fd)


def _now(clock):
    value = clock()
    require(type(value) in (int, float) and math.isfinite(value), 'Invalid clock')
    return value


def _revision(value, *, initial=False):
    require(type(value) is int and (0 if initial else 1) <= value < 2**53 - 1,
            'Explicit bounded selection revision required')


def _validate(value):
    require(type(value) is dict and ((set(value) == FIELDS and value['schema'] == SCHEMA) or
            (set(value) == FIELDS | {'owner_registration'} and value['schema'] == OWNER_SCHEMA)) and
            value['scope'] == SCOPE and value['status'] in ('SELECTED', 'REVOKED'), 'Invalid local selection')
    if value['schema'] == OWNER_SCHEMA:
        binding = value['owner_registration']
        require(type(binding) is dict and set(binding) == {'path', 'sha256'} and type(binding['path']) is str,
                'Owner registration required for version 2 selection')
        transport.pin(binding['sha256'], 1)
    _revision(value['revision'])
    transport.pin(value['archive_sha256'], value['size_bytes'])
    transport.pin(value['model_sha256'], 1)
    require(type(value['peer_id']) is str and 1 <= len(value['peer_id']) <= 128 and
            value['peer_id'].isascii() and value['peer_id'].isalnum(), 'Invalid selected peer ID')
    require(type(value['expires_at']) is int and 0 < value['expires_at'] < 2**53, 'Invalid selection expiry')
    return value


def _load(path):
    _private(path.lstat())
    return _validate(json.loads(read_bytes(path, limit=4096)))


def _active(value, revision, clock):
    _revision(revision)
    require(value['revision'] == revision, 'Selection revision changed')
    require(value['status'] == 'SELECTED', 'Selection revoked')
    require(_now(clock) < value['expires_at'], 'Selection expired')


def select(directory, *, expected_revision, archive_sha256, size_bytes, model_sha256,
           peer_id, ttl_seconds=900, owner_registration=None, clock=time.time):
    """Explicit local selection; pins must come from the caller's trusted channel."""
    _revision(expected_revision, initial=True)
    require(type(ttl_seconds) is int and 1 <= ttl_seconds <= 3600, 'Selection TTL must be 1..3600 seconds')
    value = _validate({'schema': SCHEMA, 'scope': SCOPE, 'revision': expected_revision + 1,
                       'status': 'SELECTED', 'archive_sha256': archive_sha256, 'size_bytes': size_bytes,
                       'model_sha256': model_sha256, 'peer_id': peer_id,
                       'expires_at': int(_now(clock)) + ttl_seconds})
    if owner_registration is not None:
        try:
            from .p2p_snapshot_authority import registration
        except ImportError:
            from p2p_snapshot_authority import registration
        value.update(schema=OWNER_SCHEMA, owner_registration=registration(owner_registration)[0])
        _validate(value)
    with _locked(directory, write=True, create=True) as path:
        previous = _load(path) if path.exists() or path.is_symlink() else None
        require(previous is None or previous['schema'] != OWNER_SCHEMA or value['schema'] == OWNER_SCHEMA,
                'Owner-bound selection cannot downgrade to local-only')
        current = previous['revision'] if previous else 0
        require(current == expected_revision, 'Selection revision changed')
        atomic(path, value)
    return value


def revoke(directory, *, expected_revision):
    _revision(expected_revision)
    with _locked(directory, write=True) as path:
        value = _load(path)
        require(value['revision'] == expected_revision, 'Selection revision changed')
        value.update(revision=expected_revision + 1, status='REVOKED')
        _validate(value)
        atomic(path, value)
    return value


def _runtime_pins():
    paths = ('scripts/agent_cloud_research.mjs', 'scripts/continuous_tool_graph.mjs',
             'scripts/p2p_hswm_read.mjs', 'graph/agent-cloud-research.shacl.ttl')
    return {'native': snapshot.native_pins(),
            'reader': {p: snapshot.sha(read_bytes(snapshot.ROOT / p)) for p in paths}}


def native_read(receiver, question):
    result = _bounded_run(['node', '--max-old-space-size=512',
                          str(snapshot.ROOT / 'scripts/p2p_hswm_read.mjs'), str(receiver), question],
                         cwd=snapshot.ROOT, timeout=90, env=dict(os.environ))
    require(result.returncode == 0, 'Snapshot replay/query rejected: ' + result.stderr[:2000].decode(errors='replace'))
    value = json.loads(result.stdout)
    require(value.get('status') == 'PASS' and value.get('question') == question and
            isinstance(value.get('rows'), list) and value.get('replay', {}).get('persistedReplay') == 'PASS' and
            value['replay'].get('writeBack') == 'FORBIDDEN' and value['replay'].get('liveHswmPublished') is False,
            'Invalid native read result')
    return value


def read(directory, *, expected_revision, archive, question, identity=None, address=None,
         binary=transport.DEFAULT_BINARY, timeout=30, clock=time.time):
    """Recheck the current selection before I/O and before releasing query rows.

    Validation runs outside the short selection lock so revoke can interrupt an
    in-flight read. Final comparison is the read's linearization point. Revoking
    later cannot retract results already released or erase cached source bytes.
    """
    require(type(question) is str and 0 < len(question) <= 256, 'Selected question required')
    require((identity is None) == (address is None), 'Identity and address must be supplied together')
    with _locked(directory) as path:
        selection = _load(path)
        _active(selection, expected_revision, clock)
    authority = None
    if selection['schema'] == OWNER_SCHEMA:
        try:
            from .p2p_snapshot_authority import Authority
        except ImportError:
            from p2p_snapshot_authority import Authority
        authority = Authority(selection['owner_registration'])
        before = authority.check(selection, question, 'BEFORE_READ')
    archive = transport.destination(archive)
    require(not archive.is_relative_to(Path(directory).absolute()), 'Cache must be outside the selection directory')
    if not archive.exists():
        require(identity is not None, 'Snapshot is not cached; identity and address required')
    transfer = transport.fetch(binary=binary, identity=identity, peer=selection['peer_id'], address=address,
                               sha256=selection['archive_sha256'], size=selection['size_bytes'],
                               output=archive, timeout=timeout)
    raw = read_bytes(archive)
    transport.verify(raw, selection['archive_sha256'], selection['size_bytes'])
    runtime = _runtime_pins()
    with tempfile.TemporaryDirectory(prefix='omc-snapshot-read-') as temporary:
        receiver = Path(temporary) / 'receiver'
        snapshot.unpack(raw, receiver, selection['model_sha256'])
        result = native_read(receiver, question)
        require(_runtime_pins() == runtime, 'Local snapshot validator changed during read')
    # Cleanup can be slow on NFS; finish it before the final current-use check.
    if authority is not None:
        after = authority.check(selection, question, 'BEFORE_RELEASE')
        authority.same_policy(before, after)
    with _locked(directory) as path:
        current = _load(path)
        _active(current, expected_revision, clock)
        require(current == selection, 'Selection changed during read')
        if authority is not None:
            authority.unchanged()
        return {'status': 'READ_VERIFIED', 'scope': SCOPE, 'selection_revision': current['revision'],
                'archive_sha256': current['archive_sha256'], 'model_sha256': current['model_sha256'],
                'execution_authority': 'NOT_CONNECTED',
                'remote_use_authority': 'CHECKED_OWNER_QUERY_ONLY' if authority else 'NOT_CONNECTED',
                **({'owner_decision': after} if authority else {}),
                'transfer': transfer, 'native': result}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    for name in ('select', 'revoke', 'read'):
        p = commands.add_parser(name)
        p.add_argument('--selection-dir', required=True)
        p.add_argument('--expected-revision', type=int, required=True)
        if name == 'select':
            for field in ('archive-sha256', 'model-sha256', 'peer-id'):
                p.add_argument('--' + field, required=True)
            p.add_argument('--size-bytes', type=int, required=True)
            p.add_argument('--ttl-seconds', type=int, default=900)
            p.add_argument('--owner-registration', help='Private pinned SSH owner registration; makes checks mandatory on every read')
        elif name == 'read':
            p.add_argument('--archive', required=True)
            p.add_argument('--question', required=True)
            p.add_argument('--identity')
            p.add_argument('--address')
            p.add_argument('--binary', default=str(transport.DEFAULT_BINARY))
            p.add_argument('--timeout', type=int, default=30)
    args = vars(parser.parse_args(argv))
    command, directory = args.pop('command'), args.pop('selection_dir')
    try:
        result = {'select': select, 'revoke': revoke, 'read': read}[command](directory, **args)
        print(json.dumps(result, ensure_ascii=False, allow_nan=False))
        return 0
    except (Refused, OSError, ValueError, KeyError, TypeError, subprocess.TimeoutExpired, zipfile.BadZipFile) as error:
        print(json.dumps({'status': 'BLOCKED', 'reason': str(error)}, ensure_ascii=False))
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
