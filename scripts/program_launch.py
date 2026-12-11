"""Graph-driven launch through existing owners; no second resource allocator.

The private catalog is a program/route binding, not a host inventory or lease
ledger. Batch commands are owner-registered argv, never supplied by the planner.
Remote profiles run installed programs. Environment and credentials are not
synchronized. Only explicit workload stdin crosses the route; the personal
Windows test task also accepts a bounded, explicitly selected source bundle.
"""
from __future__ import annotations

import argparse
import copy
from datetime import datetime
import fcntl
import hashlib
import json
import math
import os
from pathlib import Path
import re
import selectors
import shlex
import shutil
import signal
import socket
import stat
import subprocess
import sys
import time
from urllib.parse import quote, urlsplit
import uuid
from contextlib import contextmanager

from .resource_judgment import verdict
from .placement import atomic, canonical, load, require
from .execution_observation import observe
from . import launch_pool, launch_phases

from .resource_state import location as resource_state

ROOT = Path(__file__).resolve().parents[1]
DEFAULT = resource_state(ROOT)/'launch/catalog.json'
GIB = 1024**3
SCRATCH_TMPFS_MAX_BYTES = 64 * 1024**2
MAX_TIMING_RUNS = 32
CHU_TIMING_AREA = resource_state(ROOT) / 'chu-ci'
DISPATCH_TIMING_SCHEMA = 'omc-launch-dispatch-timing/1'
RUN_TICKET_SCHEMA = 'omc-launch-ticket/1'
MAX_PLAN_BYTES = 1024**2
MAX_CATALOG_SNAPSHOT_BYTES = 2 * 1024**2
CATALOG_SNAPSHOT_DIRECTORY = 'catalogs'
NAME = re.compile(r'[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}\Z')
SHA = re.compile(r'[a-f0-9]{64}\Z')
SSH = ['ssh', '-T', '-o', 'BatchMode=yes', '-o', 'StrictHostKeyChecking=yes',
       '-o', 'ConnectTimeout=8', '-o', 'ServerAliveInterval=10', '-o', 'ServerAliveCountMax=2']
RELATIONS = {
    'HAS_PROFILE': ('Program', 'ExecutionProfile'),
    'RUNS_ON': ('ExecutionProfile', 'Host'),
    'CONTROLLED_BY': ('ExecutionProfile', 'ExecutionOwner'),
    'CONNECTS_TO': ('Program', 'Endpoint'),
    'HOSTED_ON': ('Endpoint', 'Host'),
    'USES_ROUTE': ('ExecutionProfile', 'AccessRoute'),
    'TARGETS': ('AccessRoute', 'Host'),
    'VIA': ('AccessRoute', 'Host'),
}


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def digest(value):
    return sha(json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False).encode())


def snapshot_state_for_runs(runs, *, create=False):
    """Keep embedded run ledgers' snapshots inside their own storage boundary."""
    if runs.name == 'runs':
        return runs.parent
    state = runs / '.launch-history'
    if create:
        state.mkdir(mode=0o700, exist_ok=True)
    return state


def catalog_snapshot_path(state, catalog_sha256):
    """Return one immutable catalog location beside the local launch ledger."""
    state = Path(state).absolute()
    require(state.is_dir() and not state.is_symlink() and state.resolve() == state,
            'Launch state must be a direct directory')
    require(isinstance(catalog_sha256, str) and SHA.fullmatch(catalog_sha256),
            'Catalog snapshot digest is invalid')
    directory = state / CATALOG_SNAPSHOT_DIRECTORY
    if directory.exists():
        require(directory.is_dir() and not directory.is_symlink() and directory.resolve() == directory,
                'Catalog snapshot directory is invalid')
    return directory / (catalog_sha256 + '.json')


def capture_catalog_snapshot(state, catalog):
    """Store one verified canonical catalog byte sequence, or re-read its prior copy."""
    validate(catalog)
    expected = digest(catalog)
    path = catalog_snapshot_path(state, expected)
    path.parent.mkdir(mode=0o700, exist_ok=True)
    require(path.parent.is_dir() and not path.parent.is_symlink() and path.parent.resolve() == path.parent,
            'Catalog snapshot directory is invalid')
    lock_path = path.parent / '.lock'
    descriptor = os.open(lock_path, os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, 'O_NOFOLLOW', 0), 0o600)
    with os.fdopen(descriptor, 'a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if path.exists():
            require(path.is_file() and not path.is_symlink() and path.stat().st_size <= MAX_CATALOG_SNAPSHOT_BYTES,
                    'Catalog snapshot must be a bounded regular file')
            raw = path.read_bytes()
            stored = load(path)
            validate(stored)
            require(digest(stored) == expected and raw == canonical(catalog) + b'\n',
                    'Catalog snapshot differs from its immutable digest')
            return {'status': 'EXISTING', 'catalog_sha256': expected, 'path': path}
        atomic(path, catalog)
        require(path.is_file() and not path.is_symlink() and path.stat().st_size <= MAX_CATALOG_SNAPSHOT_BYTES,
                'Catalog snapshot write failed')
        raw = path.read_bytes()
        stored = load(path)
        validate(stored)
        require(digest(stored) == expected and raw == canonical(catalog) + b'\n',
                'Catalog snapshot readback differs')
        return {'status': 'CAPTURED', 'catalog_sha256': expected, 'path': path}


def load_catalog_snapshot(state, catalog_sha256):
    """Read a prior catalog only when its immutable bytes match a recorded digest."""
    path = catalog_snapshot_path(state, catalog_sha256)
    require(path.is_file() and not path.is_symlink() and path.stat().st_size <= MAX_CATALOG_SNAPSHOT_BYTES,
            'Recorded catalog snapshot is unavailable')
    raw = path.read_bytes()
    value = load(path)
    validate(value)
    require(digest(value) == catalog_sha256 and raw == canonical(value) + b'\n',
            'Recorded catalog snapshot is corrupted')
    return value, path


def size(value):
    match = re.fullmatch(r'([1-9][0-9]*)([KMG]?)', str(value))
    require(match, 'Size must be bytes or an integer with K/M/G suffix')
    return int(match[1]) * 1024**('KMG'.find(match[2]) + 1 if match[2] else 0)


def token(value):
    require(isinstance(value, str) and NAME.fullmatch(value), 'Invalid name')
    return value


def absolute(value):
    require(isinstance(value, str) and value.startswith('/') and '\x00' not in value
            and '\n' not in value, 'Absolute path required')
    return value


def scratch_tmpfs_bytes(profile):
    """Return the bounded, optional private tmpfs allocation of a scratch profile."""
    value = profile.get('scratch_tmpfs_bytes')
    if value is None:
        return 0
    require(type(value) is int and 0 < value <= SCRATCH_TMPFS_MAX_BYTES,
            'Scratch tmpfs must be positive and at most 64 MiB')
    return value


class AdmissionBlocked(ValueError):
    """Bounded owner admission diagnostic for plan and saved run output."""
    def __init__(self, message, diagnostic):
        super().__init__(message)
        self.diagnostic = diagnostic


def admission_diagnostic(admission, *, label, ram_bytes, storage_profile):
    """Expose capacity and refusal codes without paths, leases, or commands."""
    resources = admission.get('resource_headroom') if isinstance(admission, dict) else None
    submission = admission.get('submission') if isinstance(admission, dict) else None
    ram = admission.get('ram_admission') if isinstance(admission, dict) else None
    def number(value):
        return value if type(value) in {int, float} and math.isfinite(value) and value >= 0 else None
    def codes(value):
        require(isinstance(value, list) and all(isinstance(item, str) and NAME.fullmatch(item) for item in value) and
                len(value) == len(set(value)), 'Native admission blocker codes invalid')
        return sorted(value)
    return {
        'schema': 'omc-scratch-admission-diagnostic/1', 'owner': 'MANAGED_SCRATCH',
        'observed_epoch': number(admission.get('observed_epoch')) if isinstance(admission, dict) else None,
        'label': label, 'requested_ram_bytes': ram_bytes,
        'project': submission.get('project') if isinstance(submission, dict) and
                   isinstance(submission.get('project'), str) else None,
        **({'storage_profile': storage_profile} if storage_profile else {}),
        'slots_available': number(admission.get('available')) if isinstance(admission, dict) else None,
        'cpu_memory_headroom': {
            'load1': number(resources.get('load1')) if isinstance(resources, dict) else None,
            'max_load1': number(resources.get('limits', {}).get('max_load1')) if isinstance(resources, dict) else None,
            'available_memory_bytes': number(resources.get('available_memory_bytes')) if isinstance(resources, dict) else None,
            'min_available_memory_bytes': number(resources.get('limits', {}).get('min_available_memory_bytes')) if isinstance(resources, dict) else None,
            'blockers': codes(resources.get('blockers')) if isinstance(resources, dict) else [],
        },
        'ram_admission': {
            'available_memory_bytes': number(ram.get('available_memory_bytes')) if isinstance(ram, dict) else None,
            'reserve_bytes': number(ram.get('reserve_bytes')) if isinstance(ram, dict) else None,
            'committed_bytes': number(ram.get('committed_bytes')) if isinstance(ram, dict) else None,
            'uncommitted_bytes': number(ram.get('uncommitted_bytes')) if isinstance(ram, dict) else None,
            'maximum_request_bytes': number(ram.get('maximum_request_bytes')) if isinstance(ram, dict) else None,
            'blockers': codes(ram.get('blockers')) if isinstance(ram, dict) else [],
        },
        'submission': {
            'can_attempt_admission': submission.get('can_attempt_admission') if isinstance(submission, dict) and type(submission.get('can_attempt_admission')) is bool else None,
            'blockers': codes(submission.get('blockers')) if isinstance(submission, dict) else [],
            'queued_behind': bool(submission.get('queued_behind')) if isinstance(submission, dict) else False,
        }, 'reservation_created': False,
    }


def validate(c):
    require(c.get('schema') in ('omc-program-catalog/1','omc-program-catalog/2'), 'Catalog schema')
    require(c.get('authority') == 'OWNER_LOCAL_CONFIGURATION', 'Catalog authority')
    require(set(c) == {'schema', 'authority', 'nodes', 'programs', 'source_refs'}, 'Catalog fields')
    require(c['source_refs'] and all(isinstance(x, str) and x for x in c['source_refs']), 'Source references required')
    require(0 < len(c['nodes']) <= 64 and len(c['programs']) <= 256, 'Catalog size')
    uids = set()
    pools = {}
    pool_directories = {}
    for name, n in c['nodes'].items():
        token(name)
        require(isinstance(n['uid'], str) and n['uid'].startswith(('host:', 'ailab:host:')) and n['uid'] not in uids, 'Host UID collision')
        uids.add(n['uid'])
        require(n['authority'] in {'Dimension Walker', 'METAHUMO'}, 'Node authority')
        require(n['adapter'] in {'scratch', 'ailab-batch', 'windows-job', 'cluster-job', 'systemd-edge', 'connect-only'}, 'Unknown owner adapter')
        require(isinstance(n['source_ref'], str) and n['source_ref'], 'Node source required')
        if 'observed_pool' in n:
            require(n['adapter']=='connect-only' and 'physical_pool' not in n,'Observation cannot grant a writer route')
        if 'archive_watch_policy' in n:
            require('observed_pool' in n,'Archive watcher needs its observed physical pool')
            absolute(n['archive_watch_policy'])
        if 'physical_pool' in n or 'observed_pool' in n:
            pool = n.get('physical_pool') or n['observed_pool']
            launch_pool.check_binding(pool)
            uid = pool['pool_uuid']
            require(pools.setdefault(uid, pool) == pool and
                    pool_directories.setdefault(pool['ledger_directory'], uid) == uid,
                    'Physical pool aliases must use the same capacity contract')
        if n['adapter'] == 'scratch':
            require(n['authority'] == 'Dimension Walker' and not n.get('ssh'), 'Scratch is the local DW owner')
            absolute(n['runner'])
        if n['adapter'] == 'ailab-batch':
            require(n['authority'] == 'METAHUMO' and n.get('ssh'), 'AILAB owner route required')
            absolute(n['runner']); absolute(n['observer'])
            token(n['owner_node'])
        if n['adapter'] == 'windows-job':
            from . import windows_owner
            require(n['authority'] == 'Dimension Walker' and len(n.get('ssh', [])) == 1, 'Personal Windows owner route')
            for key in ('python', 'runner', 'config', 'state_root'): windows_owner.absolute(n[key])
            for key in ('python_sha256', 'runner_sha256', 'policy_sha256'):
                require(SHA.fullmatch(n[key]), 'Windows owner revision pin')
        if n['adapter'] == 'cluster-job':
            from .cluster_job import validate_source_scope
            validate_source_scope(n['authority'],n['uid'],n.get('source_scope'))
            require(n.get('ssh'), 'Registered cluster owner route')
            for key in ('python','runner','config','state_root'): absolute(n[key])
            for key in ('python_sha256','runner_sha256','policy_sha256'):
                require(SHA.fullmatch(n[key]), 'Cluster owner revision pin')
        if n['adapter'] == 'systemd-edge':
            require(n['uid']=='host:airo' and n['authority']=='METAHUMO' and n.get('ssh')==['airo'],'Named edge owner scope')
            absolute(n['policy']);require(SHA.fullmatch(n['policy_sha256']),'Edge owner policy pin')
        for alias in n.get('ssh', []): token(alias)
        require(len(n.get('ssh', [])) <= 3, 'At most three registered SSH hops')
        if n['adapter'] != 'connect-only':
            require(type(n['reserve_bytes']) is int and n['reserve_bytes'] >= GIB, 'Owner reserve')
            require(type(n['max_job_bytes']) is int and n['max_job_bytes'] >= 128*1024**2, 'Owner job cap')
    for name, p in c['programs'].items():
        token(name)
        require(p['kind'] in {'batch', 'http', 'tcp'}, 'Program kind')
        require(p.get('source_ref'), 'Program source required')
        if p['kind'] == 'batch':
            if 'write_policy' in p:
                require(p['write_policy'] == 'BOUNDED_TEMPORARY', 'Unknown payload write policy')
            if 'max_write_inodes' in p:
                require(p.get('write_policy') == 'BOUNDED_TEMPORARY' and type(p['max_write_inodes']) is int
                        and 2 <= p['max_write_inodes'] <= 1048576, 'Invalid payload inode budget')
            require(p.get('invocation_cwd', 'exact') in {'exact', 'independent'}, 'Invocation working directory contract')
            require(type(p['memory_bytes']) is int and 128*1024**2 <= p['memory_bytes'] <= 128*GIB, 'Memory request bound')
            require(type(p['timeout_seconds']) is int and 1 <= p['timeout_seconds'] <= 86400, 'Runtime bound')
            require(type(p['max_output_bytes']) is int and 1 <= p['max_output_bytes'] <= 64*1024**2, 'Output bound')
            require(type(p['max_disk_bytes']) is int and 1 <= p['max_disk_bytes'] <= 64*GIB, 'Disk bound')
            require(p['stdin'] in {'none', 'workload-data'}, 'Input contract')
            require(0 < len(p['profiles']) <= 64, 'Program profiles required')
            for host, profile in p['profiles'].items():
                require(host in c['nodes'] and c['nodes'][host]['adapter'] != 'connect-only', 'No executable owner on node')
                if 'require_writer_mount' in profile:
                    require(profile['require_writer_mount'] is True and c['nodes'][host]['adapter'] == 'cluster-job'
                            and 'physical_pool' in c['nodes'][host], 'Verified writer mount needs a registered cluster pool')
                if 'require_write_budget' in profile:
                    require(profile['require_write_budget'] is True, 'Invalid native payload budget requirement')
                argv = profile['argv']
                require(isinstance(argv, list) and 0 < len(argv) <= 128 and
                        all(isinstance(a, str) and '\x00' not in a and len(a) <= 8192 for a in argv), 'Registered argv required')
                if c['nodes'][host]['adapter'] == 'windows-job':
                    from . import windows_owner
                    windows_owner.absolute(argv[0]); windows_owner.absolute(profile['cwd'])
                    require(len(argv) == 4 and argv[:3] == [c['nodes'][host]['python'], c['nodes'][host]['runner'], '--worker'],
                            'Windows installed task profile required')
                else:
                    absolute(argv[0]); absolute(profile['cwd'])
                require(SHA.fullmatch(profile['executable_sha256']), 'Executable pin required')
                storage_profile = profile.get('storage_profile')
                if storage_profile is not None:
                    require(c['nodes'][host]['adapter'] == 'scratch', 'Storage profile requires local scratch owner')
                    token(storage_profile)
                tmpfs = scratch_tmpfs_bytes(profile)
                if tmpfs:
                    require(c['nodes'][host]['adapter'] == 'scratch', 'Scratch tmpfs requires local scratch owner')
                    require(p['max_disk_bytes'] > tmpfs, 'Scratch tmpfs leaves no native disk budget')
                    require(tmpfs <= p['memory_bytes'], 'Scratch tmpfs exceeds registered workload RAM')
        else:
            require(p['node'] in c['nodes'], 'Endpoint node missing')
            u = urlsplit(p['url'])
            require(u.hostname and not u.username and not u.password and
                    u.scheme in ({'http', 'https'} if p['kind'] == 'http' else {'tcp', 'rdp'}), 'Endpoint URL')
            require(u.port is None or 1 <= u.port <= 65535, 'Endpoint port')
            if 'health_url' in p:
                health = urlsplit(p['health_url'])
                require(health.scheme in {'http', 'https'} and health.hostname and
                        not health.username and not health.password, 'Health URL')
    graph(c)  # The actual consumer and graph projection share the same bindings.
    return c


def graph(c, catalog_path=DEFAULT):
    nodes, edges = {}, []
    def node(uid, node_type, **props):
        value = {'uid': uid, 'type': node_type, **props}
        require(uid not in nodes or nodes[uid] == value, 'Graph UID collision')
        nodes[uid] = value
        return uid
    def edge(a, predicate, b):
        require((nodes[a]['type'], nodes[b]['type']) == RELATIONS[predicate], 'Predicate domain/range')
        row = {'from': a, 'predicate': predicate, 'to': b}
        require(row not in edges, 'Duplicate edge')
        edges.append(row)
    for name, n in c['nodes'].items():
        node(n['uid'], 'Host', alias=name, authority=n['authority'], source_ref=n['source_ref'])
    for name, n in c['nodes'].items():
        route = node('omc:launch-route:' + name, 'AccessRoute', transport='ssh' if n.get('ssh') else 'local-or-existing-endpoint',
                     hops=n.get('ssh', []), source_ref=n['source_ref'])
        edge(route, 'TARGETS', n['uid'])
        for via in n.get('route_nodes', n.get('ssh', [])[:-1]):
            require(via in c['nodes'], 'SSH gateway must be a graph node')
            edge(route, 'VIA', c['nodes'][via]['uid'])
    for name, p in c['programs'].items():
        program = node('omc:program:' + name, 'Program', name=name, kind=p['kind'], source_ref=p['source_ref'],
                       invocation_cwd=p.get('invocation_cwd', 'exact'))
        if p['kind'] == 'batch':
            for host, profile in p['profiles'].items():
                n = c['nodes'][host]
                owner = node('omc:launch-owner:' + host, 'ExecutionOwner', adapter=n['adapter'], authority=n['authority'])
                variant = node(program + ':profile:' + host, 'ExecutionProfile', executable_sha256=profile['executable_sha256'],
                               semantic_basis='OWNER_REGISTERED; equivalence not inferred from executable hash',
                               **({'storage_profile': profile['storage_profile']} if 'storage_profile' in profile else {}),
                               **({'scratch_tmpfs_bytes': profile['scratch_tmpfs_bytes']} if profile.get('scratch_tmpfs_bytes') else {}))
                edge(program, 'HAS_PROFILE', variant); edge(variant, 'RUNS_ON', n['uid']); edge(variant, 'CONTROLLED_BY', owner)
                edge(variant, 'USES_ROUTE', 'omc:launch-route:' + host)
        else:
            endpoint = node(program + ':endpoint', 'Endpoint', url=p['url'])
            edge(program, 'CONNECTS_TO', endpoint); edge(endpoint, 'HOSTED_ON', c['nodes'][p['node']]['uid'])
    locator = 'file://' + socket.gethostname() + quote(str(Path(catalog_path).absolute()), safe='/')
    return {'schema': 'property-graph/v2', 'scope': 'OMC_PROGRAM_ROUTING', 'authority': 'OWNER_LOCAL_CONFIGURATION',
            'catalog_sha256': digest(c), 'source_refs': c['source_refs'],
            'nodes': [{'uid': n['uid'], 'labels': [n['type']],
                       'properties': {**{k: v for k, v in n.items() if k != 'uid'}, 'locator': locator}}
                      for n in nodes.values()],
            'relations': [{'uid': 'omc:launch-edge:' + digest(e)[:24], 'from_uid': e['from'],
                           'to_uid': e['to'], 'type': e['predicate'],
                           'properties': {'description': json.dumps({'predicate': e['predicate'],
                               'scope': 'OMC_PROGRAM_ROUTING', 'authority': 'OWNER_LOCAL_CONFIGURATION'}, sort_keys=True),
                               'participants': [{'role': 'source', 'uid': e['from']}, {'role': 'target', 'uid': e['to']}]}}
                          for e in edges]}


def remote(n, argv):
    command = list(argv)
    for alias in reversed(n.get('ssh', [])):
        command = [*SSH, alias, shlex.join(command)]
    return command


def query(n, argv, timeout=25):
    r = subprocess.run(remote(n, argv), input=b'', capture_output=True, timeout=timeout,
                       cwd=n.get('launch_cwd') if n['adapter'] == 'scratch' else None)
    require(r.returncode == 0, 'Owner query failed: ' + r.stderr.decode(errors='replace')[-500:])
    require(len(r.stdout) <= 1024**2, 'Owner query output too large')
    return r.stdout


def local_storage_preview_binding(n, admission):
    """Read an optional immutable helper binding for the exact local runner."""
    if n['adapter'] != 'scratch':
        return None
    runner_sha = admission.get('implementation_sha256')
    if not SHA.fullmatch(runner_sha or ''):
        return None
    root = Path.home() / '.local/lib/orca-setting/storage-budget-preview' / runner_sha
    path = root / 'binding.json'
    if not path.exists():
        return None
    root_info = root.lstat()
    require(root.is_dir() and not root.is_symlink() and root_info.st_uid == os.getuid() and
            stat.S_IMODE(root_info.st_mode) == 0o700,
            'Local storage preview release directory is not a direct owner directory')
    info = path.lstat()
    require(path.is_file() and not path.is_symlink() and info.st_uid == os.getuid() and
            stat.S_IMODE(info.st_mode) == 0o600 and info.st_size <= 16384,
            'Local storage preview binding is not a direct owner file')
    binding = json.loads(path.read_text())
    require(set(binding) == {'schema', 'owner_uid', 'safe_mode', 'runner_implementation_sha256',
                             'runner_wrapper_sha256', 'helper', 'helper_sha256'} and
            binding['schema'] == 'storage-budget-preview-binding/v1' and
            binding['owner_uid'] == os.getuid() and binding['safe_mode'] == 'READ_ONLY' and
            binding['runner_implementation_sha256'] == runner_sha and
            SHA.fullmatch(binding['runner_wrapper_sha256']) and SHA.fullmatch(binding['helper_sha256']),
            'Local storage preview binding contract differs')
    helper = Path(binding['helper'])
    helper_info = helper.lstat()
    require(helper.is_file() and not helper.is_symlink() and helper.resolve() == helper and
            helper_info.st_uid == os.getuid() and stat.S_IMODE(helper_info.st_mode) == 0o500 and
            helper.is_relative_to(root) and sha(helper.read_bytes()) == binding['helper_sha256'],
            'Local storage preview helper differs')
    return {**binding, 'helper': str(helper)}


def pin(n, argv, cwd):
    if n['adapter'] == 'cluster-job':
        from . import cluster_owner
        return cluster_owner.pin(n, argv, cwd)
    if n['adapter'] == 'windows-job':
        from . import windows_owner
        return windows_owner.pin(n, argv, cwd)
    query(n, ['test', '-d', cwd]); query(n, ['test', '-x', argv[0]])
    value = query(n, ['sha256sum', '--', argv[0]]).split()[0].decode()
    require(SHA.fullmatch(value), 'Executable digest unavailable')
    return value


def prepare_invocation(c, argv, cwd, *, memory=GIB, timeout=120, disk=64*1024**2,
                       output=1024**2, input_present=False, replicas=(), pinner=pin, max_write_inodes=None):
    """Reuse an exact owner profile, or bind a new local invocation immediately.

    A remote replica is an explicit installed-command/cwd declaration. It never
    syncs project files or environment. Unknown local jobs do not become remote
    merely because an executable happens to have the same name elsewhere.
    """
    require(argv, 'Command required after --')
    cwd = str(Path(cwd).resolve()); require(Path(cwd).is_dir(), 'Working directory missing')
    executable = shutil.which(argv[0])
    require(executable, 'Local executable not found')
    argv = [os.path.abspath(executable), *argv[1:]]
    local = [name for name, n in c['nodes'].items() if n['adapter'] == 'scratch']
    require(len(local) == 1, 'Exactly one local execution owner required')
    host = local[0]
    matches = [name for name, p in c['programs'].items() if p['kind'] == 'batch'
               and p['profiles'].get(host, {}).get('argv') == argv
               and (p.get('invocation_cwd') == 'independent' or p['profiles'][host]['cwd'] == cwd)
               and (not input_present or p['stdin'] == 'workload-data')]
    require(len(matches) <= 1, 'Ambiguous invocation; use launch run with an explicit program name')
    derived = copy.deepcopy(c)
    if matches:
        name = matches[0]
        program = derived['programs'][name]
        program.update(memory_bytes=memory, timeout_seconds=timeout, max_disk_bytes=disk, max_output_bytes=output)
    else:
        name = 'exec-' + digest({'argv': argv, 'cwd': cwd})[:32]
        program = {'kind': 'batch', 'memory_bytes': memory, 'timeout_seconds': timeout,
                   'max_output_bytes': output, 'max_disk_bytes': disk,
                   'stdin': 'workload-data' if input_present else 'none',
                   'source_ref': 'cli:omc-launch-exec', 'write_policy':'BOUNDED_TEMPORARY', 'profiles': {host: {
                       'argv': argv, 'cwd': cwd, 'executable_sha256': pinner(c['nodes'][host], argv, cwd)}}}
        derived['programs'][name] = program
    if max_write_inodes is not None:
        program.update(write_policy='BOUNDED_TEMPORARY', max_write_inodes=max_write_inodes)
    for declaration in replicas:
        node, sep, remote_cwd = declaration.partition('=')
        require(sep and node in c['nodes'] and node != host, 'Replica must be NODE=/installed/working/directory')
        require(c['nodes'][node]['adapter'] == 'ailab-batch', 'Replica has no authorized batch owner')
        absolute(remote_cwd)
        # Inline interpreter programs are source payload, not installed replicas.
        interpreter = Path(argv[0]).name
        require(interpreter not in {'sh', 'bash', 'dash', 'zsh', 'fish', 'env'} and
                not (re.match(r'(python|node|ruby|perl|php)', interpreter) and
                     any(x in {'-c', '-e', '-p', '--eval', '--print'} or x.startswith('--eval=') for x in argv[1:])),
                'Remote replicas must execute installed programs; inline source is not transferred')
        program['profiles'][node] = {'argv': argv, 'cwd': remote_cwd, 'require_write_budget':True,
                                    'executable_sha256': pinner(c['nodes'][node], argv, remote_cwd)}
    if program.get('write_policy') or any(prof.get('require_write_budget') for prof in program['profiles'].values()):
        derived['schema']='omc-program-catalog/2'
    validate(derived)
    return derived, name


def workspace_headroom(n, path, growth, reader):
    """Read the filesystem that actually receives this POSIX workload."""
    raw = reader(n, ['df', '-Pk', path])
    lines = raw.splitlines()
    require(len(lines) == 2, 'Workspace filesystem observation unavailable')
    match = re.search(rb'\s(\d+)\s+(\d+)\s+(-?\d+)\s+\d+%\s+', lines[1])
    require(match is not None, 'Invalid workspace filesystem observation')
    size, _, available = (int(x)*1024 for x in match.groups())
    require(size > 0 and available <= size, 'Invalid workspace capacity')
    reserve = n.get('disk_reserve_bytes', (size+19)//20)
    require(type(reserve) is int and reserve >= 0, 'Invalid workspace disk reserve')
    view = {'available_bytes':max(0, available), 'reserve_bytes':reserve, 'requested_bytes':growth}
    if available-growth < reserve:
        raise AdmissionBlocked('WORKSPACE_DISK_HEADROOM', {'workspace_disk':view})
    return view


def observation(n, *, include_admission_diagnostic=False):
    started = time.time()
    if n['adapter'] == 'cluster-job':
        from . import cluster_owner
        return cluster_owner.observation(n)
    if n['adapter']=='systemd-edge':
        from . import edge_owner
        return edge_owner.observation(n)
    if n['adapter'] == 'windows-job':
        from . import windows_owner
        return windows_owner.observation(n)
    if n['adapter'] == 'scratch':
        profile = n.get('launch_storage_profile')
        tmpfs = n.get('launch_scratch_tmpfs_bytes', 0)
        require(type(tmpfs) is int and 0 <= tmpfs <= SCRATCH_TMPFS_MAX_BYTES,
                'Scratch tmpfs launch binding invalid')
        admission_argv = [n['runner']]
        if profile is not None:
            token(profile)
            admission_argv.extend(['--storage-profile', profile])
        admission_argv.extend(['jobs', '--for-label', n.get('launch_label', 'omc-program-launch'),
                               '--ram-bytes', str(n.get('launch_ram_bytes', n['max_job_bytes']))])
        admission = json.loads(query(n, admission_argv))
        disk_budget = n.get('launch_disk_bytes')
        if disk_budget is not None:
            require(type(disk_budget) is int and disk_budget > tmpfs,
                    'Scratch tmpfs leaves no launch storage budget')
        storage = None
        if disk_budget is not None and admission.get('storage_budget_preview_protocol') == 1:
            admission = json.loads(query(n, [*admission_argv, '--max-bytes', str(disk_budget)]))
            receipt = admission.get('storage_budget')
            require(isinstance(receipt, dict) and receipt.get('schema') == 'storage-budget-preview/v1' and
                    receipt.get('tier') == 'bulk' and receipt.get('storage_profile') == profile and
                    receipt.get('requested_bytes') == disk_budget and receipt.get('reservation_created') is False and
                    receipt.get('status') in {'READY', 'BLOCKED', 'UNAVAILABLE'}, 'Owner storage receipt does not match the launch')
            storage = {'status': receipt['status'], 'requested_bytes': disk_budget, 'reservation_created': False,
                       **({'disk_budget_bytes': disk_budget - tmpfs, 'scratch_tmpfs_bytes': tmpfs} if tmpfs else {})}
            reason = receipt.get('reason')
            if isinstance(reason, str) and reason.isprintable() and len(reason) <= 160:
                storage['reason'] = reason
        elif disk_budget is not None and (preview := local_storage_preview_binding(n, admission)):
            require(pin(n, [n['runner']], n['launch_cwd']) == preview['runner_wrapper_sha256'],
                    'Local storage preview runner wrapper changed')
            preview_argv = ['/usr/bin/python3', '-B', preview['helper'], '--wrapper', n['runner']]
            if profile is not None:
                preview_argv.extend(['--storage-profile', profile])
            preview_argv.extend(['--label', n.get('launch_label', 'omc-program-launch'),
                                 '--ram-bytes', str(n.get('launch_ram_bytes', n['max_job_bytes'])),
                                 '--max-bytes', str(disk_budget)])
            receipt = json.loads(query(n, preview_argv))
            require(isinstance(receipt, dict) and receipt.get('schema') == 'storage-budget-preview/v1' and
                    receipt.get('tier') == 'bulk' and receipt.get('storage_profile') == profile and
                    receipt.get('requested_bytes') == disk_budget and receipt.get('reservation_created') is False and
                    receipt.get('status') in {'READY', 'BLOCKED', 'UNAVAILABLE'} and
                    receipt.get('runner_implementation_sha256') == preview['runner_implementation_sha256'] and
                    receipt.get('preview_implementation_sha256') == preview['helper_sha256'],
                    'Pinned storage preview receipt does not match the launch')
            storage = {'status': receipt['status'], 'requested_bytes': disk_budget, 'reservation_created': False,
                       **({'disk_budget_bytes': disk_budget - tmpfs, 'scratch_tmpfs_bytes': tmpfs} if tmpfs else {}),
                       'runner_implementation_sha256': receipt['runner_implementation_sha256'],
                       'preview_implementation_sha256': receipt['preview_implementation_sha256']}
            reason = receipt.get('reason')
            if isinstance(reason, str) and reason.isprintable() and len(reason) <= 160:
                storage['reason'] = reason
        resources = admission['resource_headroom']
        submission = admission.get('submission')
        if include_admission_diagnostic:
            require(admission.get('schema') == 'storage-jobs/v1' and isinstance(submission, dict) and
                    submission.get('label') == n['launch_label'] and
                    submission.get('requested_ram_bytes') == n['launch_ram_bytes'] and
                    submission.get('reservation_created') is False and
                    isinstance(submission.get('can_attempt_admission'), bool),
                    'Native preview request binding differs')
        diagnostic = admission_diagnostic(admission, label=n.get('launch_label', 'omc-program-launch'),
                                          ram_bytes=n.get('launch_ram_bytes', n['max_job_bytes']),
                                          storage_profile=profile)
        if storage is not None:
            diagnostic['storage_budget'] = storage
            if storage['status'] != 'READY':
                raise AdmissionBlocked('Managed scratch storage: ' + storage.get('reason', storage['status']), diagnostic)
        if not (admission.get('available', 0) > 0 and not resources.get('blockers') and
                not diagnostic['ram_admission']['blockers'] and
                isinstance(submission, dict) and submission.get('can_attempt_admission') is True):
            reasons = (diagnostic['cpu_memory_headroom']['blockers'] +
                       diagnostic['ram_admission']['blockers'] +
                       diagnostic['submission']['blockers'])
            raise AdmissionBlocked('Managed scratch admission currently blocked: ' + ','.join(reasons or ['OWNER_VIEW_MISSING']), diagnostic)
        require(0 <= time.time() - admission['observed_epoch'] <= 30, 'Managed scratch observation stale')
        raw = observe(n['uid'])
        require(raw['memory_available_bytes'] is not None, 'Local memory not observed')
        ram=admission.get('ram_admission')
        room=n['max_job_bytes'];available=min(raw['memory_available_bytes'],resources['available_memory_bytes'])
        if ram is not None:
            require(ram.get('schema')=='storage-ram-admission/v1' and ram.get('method')=='FULL_DECLARED_CAPS',
                    'Unknown native RAM admission contract')
            require(type(ram.get('maximum_request_bytes')) is int and ram['maximum_request_bytes']>=0 and
                    type(ram.get('committed_bytes')) is int and ram['committed_bytes']>=0 and
                    ram.get('available_memory_bytes')==resources['available_memory_bytes'] and
                    ram.get('reserve_bytes')==resources['limits']['min_available_memory_bytes'] and
                    ram.get('unknown_lease_ids')==[] and not ram.get('blockers') and
                    ram['maximum_request_bytes']<=max(0,ram['available_memory_bytes']-ram['reserve_bytes']-ram['committed_bytes']),
                    'Native RAM commitment observation invalid or blocked')
            # The native owner already applied local/parent/cache accounting.
            # Use its admissible request bound rather than a second memory model.
            room=min(n['max_job_bytes'],ram['maximum_request_bytes']);available=resources['available_memory_bytes']
        return {'at': started, 'ttl': 30, 'available_bytes': available,
                'owner_reserve_bytes': resources['limits']['min_available_memory_bytes'],
                'owner_room_bytes': room, 'owner_state': 'MANAGED_SCRATCH_ADMISSION_REQUIRED',
                'ram_admission_protocol':1 if ram is not None else 0,
                **({'storage_budget': storage} if storage is not None else {}),
                'reservation': False, 'boot_id': raw['boot_id'],
                **({'admission_diagnostic': diagnostic} if include_admission_diagnostic else {})}
    raw = json.loads(query(n, [n['observer'], 'status', '--json']))
    require(raw['node'] == n['owner_node'] and raw['profile'] == n.get('profile'), 'Owner/profile identity mismatch')
    require(0 <= time.time() - raw['daemonAt'] <= 30 and 0 <= time.time() - raw['at'] <= 30, 'Owner observation stale')
    require(raw['level'] == 'ok', 'Owner under memory pressure')
    require(raw['host']['memory']['some'] <= 20, 'Owner memory PSI too high')
    require(type(raw['batch']['high']) is int and type(raw['batch']['current']) is int, 'Owner batch budget unobserved')
    disk = {}
    if 'launch_disk_bytes' in n:
        disk['workspace_disk'] = workspace_headroom(n, n['launch_cwd'], n['launch_disk_bytes'], query)
    return {**disk, 'at': started, 'ttl': 30, 'available_bytes': raw['host']['available'],
            'owner_room_bytes': max(0, raw['batch']['high'] - raw['batch']['current']),
            'owner_state': 'AILAB_BATCH_SOFT_THROTTLE', 'reservation': False,
            'daemon_at': raw['daemonAt'], 'profile': raw['profile']}


def scratch_project_identity(cwd):
    """Derive the storage-guard project identity from the caller's Git common directory."""
    result = subprocess.run(['git', '-C', str(cwd), 'rev-parse', '--path-format=absolute', '--git-common-dir'],
                            capture_output=True, text=True, timeout=10, check=False)
    require(result.returncode == 0 and not result.stderr.strip(), 'Scratch preview project identity unavailable')
    common = Path(result.stdout.strip()).resolve()
    require(common.name == '.git' and common.is_dir() and not common.is_symlink(),
            'Scratch preview project identity differs')
    return sha(os.fsencode(common))[:20]


def scratch_admission_preview(catalog, *, label, ram_bytes, disk_bytes, cwd):
    """Read the registered scratch owner's complete admission view without a reservation.

    This reuses the exact jobs and storage-budget-preview path used by planning.
    It creates no run directory, lease, queue entry, or native child.
    """
    validate(catalog)
    require(isinstance(label, str) and NAME.fullmatch(label), 'Scratch preview label')
    require(type(ram_bytes) is int and 0 < ram_bytes <= 8 * GIB, 'Scratch preview RAM')
    require(type(disk_bytes) is int and disk_bytes >= 16 * 1024**2, 'Scratch preview storage')
    directory = Path(cwd)
    require(directory.is_absolute() and directory.is_dir() and not directory.is_symlink(),
            'Scratch preview working directory')
    node = copy.deepcopy(catalog['nodes'].get('dev-01'))
    require(isinstance(node, dict) and node.get('adapter') == 'scratch' and
            node.get('authority') == 'Dimension Walker' and node.get('uid') == 'host:dev-01',
            'Registered dev-01 scratch owner differs')
    require(ram_bytes <= node['max_job_bytes'], 'Scratch preview exceeds registered job cap')
    project = scratch_project_identity(directory)
    node.update(launch_cwd=str(directory), launch_label=label, launch_ram_bytes=ram_bytes,
                launch_disk_bytes=disk_bytes, launch_storage_profile=None,
                launch_scratch_tmpfs_bytes=0)
    try:
        value = observation(node, include_admission_diagnostic=True)
        diagnostic = value.pop('admission_diagnostic', None)
        require(isinstance(diagnostic, dict) and diagnostic.get('project') == project,
                'Scratch preview project differs')
        if 'physical_pool' in node:
            pool = launch_pool.preview(node['physical_pool'], disk_bytes)
            diagnostic['physical_pool'] = pool
            if pool['reason']:
                raise AdmissionBlocked(pool['reason'], diagnostic)
        return {'schema': 'omc-scratch-admission-preview/1', 'status': 'READY',
                'diagnostic': diagnostic}
    except AdmissionBlocked as error:
        require(error.diagnostic.get('project') == project, 'Scratch preview project differs')
        return {'schema': 'omc-scratch-admission-preview/1', 'status': 'BLOCKED',
                'diagnostic': error.diagnostic}


def eligibility(n, p, o, memory, now):
    require(isinstance(o,dict),'Invalid owner observation')
    require(type(now) in (int,float) and math.isfinite(now),'Invalid comparison time')
    require(type(o.get('at')) in (int,float) and math.isfinite(o['at']) and o['at']>=0,
            'Invalid owner observation timestamp')
    require(type(o.get('ttl')) is int and 1<=o['ttl']<=30,'Invalid owner observation TTL')
    for field in ('available_bytes','owner_room_bytes'):
        require(type(o.get(field)) is int and 0<=o[field]<(1<<63),'Invalid owner capacity: '+field)
    reserve=o.get('owner_reserve_bytes',0)
    require(type(reserve) is int and 0<=reserve<(1<<63),'Invalid owner reserve')
    digest(o)
    if not 0 <= now - o['at'] <= o['ttl']: return 'STALE_OBSERVATION'
    owner_pool = o.get('physical_pool_uuid')
    if owner_pool is not None and owner_pool != n.get('physical_pool',{}).get('pool_uuid'):
        return 'PHYSICAL_POOL_BINDING_REQUIRED'
    admission = verdict('launch', {
        'job_fits': memory <= n['max_job_bytes'],
        'reserve_fits': memory + max(n['reserve_bytes'], reserve) <= o['available_bytes'],
        'batch_fits': memory <= o['owner_room_bytes'],
    })
    if admission != 'READY':
        return admission
    if 'owner_disk_room_bytes' in o:
        for field in ('owner_disk_room_bytes','owner_max_disk_bytes'):
            require(type(o.get(field)) is int and 0<=o[field]<(1<<63),'Invalid owner disk capacity: '+field)
        require(type(p.get('max_disk_bytes')) is int and p['max_disk_bytes']>0,'Program disk bound missing')
        effective=min(p['max_disk_bytes'],o['owner_max_disk_bytes'])
        if effective<16*1024**2 or effective>o['owner_disk_room_bytes']:return 'OWNER_DISK_HEADROOM'
    return None


def pool_growth(node, program, profile, observed):
    """Charge the native writer's bound, including fixed-cap and legacy owners."""
    requested = program['max_disk_bytes']
    if node['adapter'] == 'windows-job':
        from .windows_job import WORKSPACE_GROWTH_BYTES
        return WORKSPACE_GROWTH_BYTES
    if node['adapter'] == 'scratch':
        return requested - scratch_tmpfs_bytes(profile)
    if node['adapter'] == 'cluster-job':
        if node.get('disk_request_version') == 1:
            return min(requested, node['max_run_bytes'])
        maximum = observed.get('owner_default_disk_bytes')
        require(type(maximum) is int and 0 < maximum < (1 << 63),
                'Native disk bound required for shared pool admission')
        return maximum
    if node['adapter'] == 'systemd-edge':
        return max(4*1024**2, requested)  # Bounded input, output and native metadata.
    return requested


def request_pressure(node, program, observation, memory):
    """Largest fraction of observed, admissible RAM or disk room consumed by this request."""
    def share(need, room):
        require(type(need) is int and type(room) is int and 0 < need <= room < 1 << 63,
                'Invalid eligible request headroom')
        return need / room
    reserve = max(node['reserve_bytes'], observation.get('owner_reserve_bytes', 0))
    ram_room = min(observation['owner_room_bytes'], observation['available_bytes']-reserve)
    shares = {'memory':share(memory, ram_room)}  # Called only after eligibility.
    pool = observation.get('physical_pool')
    if pool:
        shares['physical_pool'] = share(pool['requested_bytes'],pool['available_growth_bytes'])
    disk = observation.get('workspace_disk')
    if disk:
        shares['workspace'] = share(disk['requested_bytes'],disk['available_bytes']-disk['reserve_bytes'])
    if 'owner_disk_room_bytes' in observation:
        growth = min(program['max_disk_bytes'], observation['owner_max_disk_bytes'])
        shares['owner_disk'] = share(growth,observation['owner_disk_room_bytes'])
    limiting = max(shares, key=shares.get)
    return {'limiting_resource':limiting,'largest_request_share':shares[limiting],
            'disk_room_observed':len(shares) > 1}


def candidate_rank(c, row, prefer='auto'):
    node = c['nodes'][row['node']]
    if prefer == 'auto':
        # Portable programs already enrolled on the personal worker offload
        # there first. A busy/changed owner fails eligibility, then falls back.
        order={'windows-job':0,'cluster-job':0,'scratch':1,'systemd-edge':2,'ailab-batch':3}
        pressure = row.get('request_pressure', {})
        known = pressure.get('disk_room_observed') is True
        return (node['authority'] != 'Dimension Walker', order[node['adapter']], not known,
                pressure['largest_request_share'] if known else 0, -row['observation']['available_bytes'], row['node'])
    return (row['node'] != prefer, -row['observation']['available_bytes'], row['node'])


def admission_preview(selected):
    """State what the read-only plan establishes about selected-owner storage."""
    if selected is None:
        return {'status': 'NO_SELECTED_ROUTE'}
    storage = selected.get('observation', {}).get('retained_storage')
    if not isinstance(storage, dict):
        return {'status': 'NOT_REPORTED', 'scope': 'OWNER_RETAINED_STORAGE'}
    storage_status = storage.get('status')
    if storage_status == 'NEEDS_OWNER_MEASUREMENT':
        return {'status': 'RECHECK_REQUIRED', 'scope': 'OWNER_RETAINED_STORAGE',
                'reason': storage_status, 'next_action': storage.get('next_action')}
    if storage_status == 'FITS':
        return {'status': 'PREVIEW_FITS', 'scope': 'OWNER_RETAINED_STORAGE',
                'next_action': 'OWNER_ADMISSION_RECHECK'}
    return {'status': 'OWNER_ADMISSION_UNAVAILABLE', 'scope': 'OWNER_RETAINED_STORAGE',
            'reason': storage_status}


def plan(c, name, memory=None, on=None, prefer='auto', probe=observation, pinner=pin,
         admission_label='omc-program-launch'):
    require(name in c['programs'], 'Program not registered')
    p = c['programs'][name]; require(p['kind'] == 'batch', 'Use connect for existing services')
    memory = p['memory_bytes'] if memory is None else memory
    require(type(memory) is int and 128*1024**2 <= memory <= 128*GIB, 'Memory request bound')
    require(on is None or on in p['profiles'], 'Program has no profile for requested node')
    # DW is the user's protected side (user, 2026-11-22). Automatic or preferred
    # placement never crosses authority: work and its input stay with the
    # authority of the named node, else DW. Another authority needs an explicit --on.
    home = c['nodes'][on or prefer]['authority'] if (on or prefer in c['nodes']) else 'Dimension Walker'
    rows = []
    for host, profile in p['profiles'].items():
        if on and on != host: continue
        n = dict(c['nodes'][host])
        if n['authority'] != home:
            rows.append({'node': host, 'host_uid': n['uid'], 'eligible': False, 'reason': 'AUTHORITY_BOUNDARY'}); continue
        if n['adapter'] == 'scratch':
            tmpfs = scratch_tmpfs_bytes(profile)
            n.update(launch_cwd=profile['cwd'], launch_label=admission_label,
                     launch_ram_bytes=memory, launch_disk_bytes=p['max_disk_bytes'],
                     launch_scratch_tmpfs_bytes=tmpfs,
                     **({'launch_storage_profile': profile['storage_profile']} if 'storage_profile' in profile else {}))
        if n['adapter'] == 'cluster-job' and 'max_disk_bytes' in p:
            n['launch_disk_bytes'] = p['max_disk_bytes']
        if n['adapter'] == 'windows-job': n['requested_task']=profile['argv'][3]
        if n['adapter'] in ('ailab-batch','systemd-edge'):
            n.update(launch_cwd=profile['cwd'], launch_disk_bytes=p['max_disk_bytes'])
        row = {'node': host, 'host_uid': n['uid'], 'eligible': False}
        if memory > n['max_job_bytes']:
            row['reason']='OWNER_JOB_CAP';rows.append(row);continue
        try:
            o = copy.deepcopy(probe(n))
            reason = eligibility(n, p, o, memory, time.time())
            if not reason and (p.get('write_policy') == 'BOUNDED_TEMPORARY' or profile.get('require_write_budget')):
                from . import bounded_tmp
                if n['adapter'] == 'scratch':
                    budget = bounded_tmp.limits(p['max_disk_bytes'], memory, p.get('max_write_inodes'))
                    bounded_tmp.probe()
                    o['payload_write_limit'] = {'method':'PRIVATE_TMPFS', **budget}
                elif (n['adapter'] == 'cluster-job' and n.get('disk_request_version') == 1
                      and o.get('bounded_tmp_sha256') == bounded_tmp.fingerprint() and profile['argv'][-1] != 'feedback-browser'):
                    budget = bounded_tmp.limits(min(p['max_disk_bytes'],n['max_run_bytes']),memory,p.get('max_write_inodes'))
                    o['payload_write_limit'] = {'method':'NATIVE_PRIVATE_TMPFS', **budget}
                elif n['adapter'] == 'windows-job' and profile['argv'][-1] in {'sha256-stdin','gzip-stdin','python-version'}:
                    o['payload_write_limit'] = {'method':'NATIVE_STDIO_ONLY','bytes':0,'inodes':0}
                else:
                    reason = 'NATIVE_WRITE_LIMIT_UNVERIFIED'
            if profile.get('require_writer_mount') and (o.get('writer_mount_verified') is not True or
                    o.get('physical_pool_uuid') != n['physical_pool']['pool_uuid']):
                reason = reason or 'WRITER_MOUNT_NOT_VERIFIED'
            if 'physical_pool' in n:
                pool = launch_pool.preview(n['physical_pool'], pool_growth(n, p, profile, o))
                o['physical_pool'] = pool
                reason = reason or pool['reason']
            row['observation'] = o
            if reason: row['reason'] = reason
            else:
                require(pinner(n, profile['argv'], profile['cwd']) == profile['executable_sha256'], 'Installed executable changed; re-register profile')
                row['request_pressure'] = request_pressure(n, p, o, memory)
                row['eligible'] = True
        except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as e:
            row['reason'] = str(e)
            if isinstance(e, AdmissionBlocked): row['owner_admission'] = e.diagnostic
        rows.append(row)
    for row in rows:
        if row['eligible'] and not 0 <= time.time() - row['observation']['at'] <= row['observation']['ttl']:
            row.update(eligible=False, reason='STALE_OBSERVATION')
    choices = sorted((x for x in rows if x['eligible']), key=lambda row: candidate_rank(c, row, prefer))
    selected = choices[0] if choices else None
    return {'schema': 'omc-program-plan/1', 'program': name, 'catalog_sha256': digest(c), 'memory_bytes': memory,
            'status': 'READY' if selected else 'WAITING', 'selected': selected['node'] if selected else None,
            'candidates': rows, 'reservation_created': False,
            'admission_preview': admission_preview(selected),
            'selection_policy': 'DW_ONLY_PERSONAL_WORKER_THEN_LOCAL' if prefer == 'auto' else 'EXPLICIT_PREFERENCE'}


def owner_label(key):
    # The public run ID allows 64 characters; the native scratch owner allows
    # 60. Keep ordinary labels readable and bind longer IDs deterministically.
    return 'omc-' + (key if len(key) <= 56 else sha(key.encode())[:40])


def command(n, p, profile, key, memory, input_snapshot=None, input_sha256=None, *,
            recovery_timeout=None, recovery_deadline=None):
    if n['adapter'] == 'scratch':
        storage = ['--storage-profile', profile['storage_profile']] if profile.get('storage_profile') else []
        target = list(profile['argv'])
        if p.get('write_policy') == 'BOUNDED_TEMPORARY' or profile.get('require_write_budget'):
            from . import bounded_tmp
            target = bounded_tmp.command(target, bounded_tmp.limits(
                p['max_disk_bytes'], memory, p.get('max_write_inodes')))
        timeout = p['timeout_seconds'] if recovery_timeout is None else recovery_timeout
        require(type(timeout) is int and 1 <= timeout <= p['timeout_seconds'],
                'Scratch recovery timeout differs from the registered limit')
        if recovery_timeout is not None:
            require(isinstance(recovery_deadline, (int, float)) and math.isfinite(recovery_deadline),
                    'Scratch recovery deadline is unavailable')
            target = ['/usr/bin/env',
                      'OMC_FEEDBACK_PARENT_DEADLINE_MONOTONIC=' + repr(recovery_deadline),
                      *target]
        if input_snapshot is not None:
            source = Path(input_snapshot).absolute()
            require(p['stdin'] == 'workload-data' and source.is_file() and not source.is_symlink() and
                    source.stat().st_size <= 1024**2 and isinstance(input_sha256, str) and SHA.fullmatch(input_sha256),
                    'Scratch input snapshot is unavailable')
            target = [sys.executable, '-B', str(ROOT / 'scripts' / 'scratch_input_exec.py'),
                      '--input', str(source), '--sha256', input_sha256, '--', *target]
        tmpfs = scratch_tmpfs_bytes(profile)
        if tmpfs:
            require(p['max_disk_bytes'] > tmpfs,
                    'Scratch tmpfs launch budget exceeds registered contract')
        memory_scratch = ['--memory-bytes', str(tmpfs)] if tmpfs else []
        return [n['runner'], *storage, 'run', owner_label(key), '--timeout', str(timeout),
                '--max-bytes', str(p['max_disk_bytes'] - tmpfs), '--ram-bytes', str(memory),
                *memory_scratch, '--', *target]
    bounded = ['/usr/bin/timeout', '--signal=TERM', '--kill-after=5', str(p['timeout_seconds']), *profile['argv']]
    argv = [n['runner'], '--name', owner_label(key), '--mem', str(memory), '--', *bounded]
    # SSH invokes a shell. Quote every owner-registered token, including cwd.
    return remote(n, ['/bin/sh', '-c', 'cd -- ' + shlex.quote(profile['cwd']) + ' && exec ' + shlex.join(argv)])


def execute(argv, cwd, source, directory, timeout, output_limit, *, absolute_deadline=None, shutdown_at=None):
    """Bound output while streaming it to private files; never capture it in RAM."""
    outputs = [directory / 'stdout', directory / 'stderr']
    streams = []; proc = None
    try:
        for p in outputs:
            stream = p.open('xb'); os.chmod(p, 0o600); streams.append(stream)
        with source.open('rb') if source else open(os.devnull, 'rb') as stdin:
            proc = subprocess.Popen(argv, cwd=cwd, stdin=stdin, stdout=subprocess.PIPE,
                                    stderr=subprocess.PIPE, start_new_session=True)
        started = time.monotonic()
        deadline = started + timeout + 30 if absolute_deadline is None else absolute_deadline
        require(math.isfinite(deadline) and deadline >= started, 'Execution deadline is unavailable')
        require(shutdown_at is None or (absolute_deadline is not None and math.isfinite(shutdown_at)
                and shutdown_at < deadline), 'Invalid owner shutdown deadline')
        count = 0; reason = None
        shutdown_requested = False
        with selectors.DefaultSelector() as selector:
            for pipe, dest in zip((proc.stdout, proc.stderr), streams):
                os.chmod(dest.name, 0o600); selector.register(pipe, selectors.EVENT_READ, dest)
            while selector.get_map() or (shutdown_at is not None and proc.poll() is None):
                now = time.monotonic()
                if shutdown_at is not None and not shutdown_requested and shutdown_at <= now < deadline:
                    stop_group(proc, signal.SIGTERM)
                    shutdown_requested = True
                remaining = deadline - now
                if remaining <= 0:
                    reason = 'TRANSPORT_DEADLINE'; break
                next_event = shutdown_at - now if shutdown_at is not None and not shutdown_requested else remaining
                for key, _ in selector.select(timeout=min(.25, remaining, next_event)):
                    chunk = os.read(key.fileobj.fileno(), 65536)
                    if not chunk: selector.unregister(key.fileobj); continue
                    count += len(chunk)
                    if count > output_limit: reason = 'OUTPUT_LIMIT'; break
                    key.data.write(chunk)
                if reason: break
        if reason and not shutdown_requested:
            stop_group(proc, signal.SIGTERM)
        remaining = max(0, deadline - time.monotonic())
        try: code = proc.wait(timeout=min(5, remaining))
        except subprocess.TimeoutExpired:
            stop_group(proc, signal.SIGKILL); code = proc.wait()
        return {'returncode': code, 'transport_error': reason,
                **({'owner_shutdown_requested': True} if shutdown_requested else {})}
    finally:
        if proc is not None and proc.poll() is None:
            stop_group(proc, signal.SIGTERM)
            try: proc.wait(timeout=5)
            except subprocess.TimeoutExpired: stop_group(proc, signal.SIGKILL); proc.wait()
        for f in streams: f.close()
        if proc is not None: proc.stdout.close(); proc.stderr.close()


def stop_group(proc, sig):
    try: os.killpg(proc.pid, sig)
    except ProcessLookupError: pass


def state_capacity(root, additional):
    """Bound this launcher's retained results without pruning another run."""
    require(shutil.disk_usage(root).free >= additional, 'Coordinator disk cannot retain requested output')
    total = 0; count = 0
    for child in root.iterdir():
        require(not child.is_symlink(),'Unexpected run directory symlink in launch state')
    for path in root.glob('*/*'):
        require(not path.is_symlink(), 'Unexpected symlink in launch state')
        if path.is_file():
            count += 1; total += path.stat().st_size
            require(count <= 8192 and total + additional <= 256*1024**2,
                    'Launch result store full; archive completed results before new work')


def run_directory(root,key,*,create=True):
    """Reject redirected state directories before creating any lock or output."""
    token(key);root=Path(root).absolute()
    require(root.resolve()==root,'Launch state root must be a direct canonical path')
    if create:root.mkdir(parents=True,exist_ok=True,mode=0o700)
    require(root.is_dir() and not root.is_symlink(),'Launch state root must be a directory')
    directory=root/key
    require(not directory.is_symlink(),'Run directory symlink refused')
    if create:directory.mkdir(exist_ok=True,mode=0o700)
    require(directory.is_dir() and directory.resolve()==directory,'Run directory binding changed')
    return directory


def saved_run_record(directory, *, startup_wait_attempts=0):
    """Read a direct run record, allowing only a bounded launch-start handoff."""
    directory = Path(directory)
    record = directory / 'run.json'
    for attempt in range(startup_wait_attempts + 1):
        if record.is_file() and not record.is_symlink():
            return load(record)
        require(not record.exists(), 'Run record must be a bounded regular non-symlink file: ' + str(record))
        if attempt < startup_wait_attempts:
            time.sleep(0.25)
    raise ValueError('Run record is not available yet: ' + str(record))


@contextmanager
def run_lock(path):
    require(not path.is_symlink(),'Run lock symlink refused')
    fd=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_APPEND|getattr(os,'O_NOFOLLOW',0),0o600)
    with os.fdopen(fd,'a') as lock:
        try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:raise ValueError('This run is already being handled; use show')
        yield lock


def execution_binding(c,name,on=None):
    """Bind the program and its candidate owner/route closure, not the inventory."""
    p=c['programs'][name]
    pending=[on] if on else list(p['profiles'])
    nodes={}
    while pending:
        alias=pending.pop()
        require(alias in c['nodes'],'Execution route node missing')
        if alias in nodes:continue
        n=c['nodes'][alias];nodes[alias]=n
        pending.extend(n.get('route_nodes',n.get('ssh',[])[:-1]))
    return digest({'schema':'omc-program-execution-binding/1','authority':c['authority'],
                   'program':p,'nodes':nodes})


def run_ticket(c, name, host, memory, input_sha256, input_present, expected_stdout_sha256):
    program = c['programs'][name]
    node = c['nodes'][host]
    intent = {'schema': RUN_TICKET_SCHEMA, 'program': name, 'program_sha256': digest(program),
              'node': host, 'host_uid': node['uid'], 'adapter': node['adapter'],
              'execution_binding_sha256': execution_binding(c, name, host), 'memory_bytes': memory,
              'input_sha256': input_sha256, 'input_present': input_present,
              'expected_stdout_sha256': expected_stdout_sha256}
    return {**intent, 'sha256': digest(intent)}


def load_plan_ticket(path):
    require(path.is_file() and not path.is_symlink(), 'Plan file must be a regular non-symlink file')
    with path.open('rb') as source:
        raw = source.read(MAX_PLAN_BYTES + 1)
    require(len(raw) <= MAX_PLAN_BYTES, 'Plan file exceeds 1 MiB')
    value = json.loads(raw)
    require(isinstance(value, dict) and value.get('schema') == 'omc-program-plan/1',
            'Saved launch plan required')
    ticket = value.get('run_ticket')
    require(isinstance(ticket, dict) and value.get('status') == 'READY', 'Ready plan run ticket required')
    require(value.get('program') == ticket.get('program') and value.get('selected') == ticket.get('node')
            and value.get('memory_bytes') == ticket.get('memory_bytes')
            and value.get('expected_stdout_sha256') == ticket.get('expected_stdout_sha256'),
            'Saved plan header differs from its run ticket')
    return ticket


def bind_plan_ticket(c, name, ticket, input_path, memory, on, prefer, timing_runs,
                     expected_input_sha256, expected_stdout_sha256):
    require(isinstance(ticket, dict) and ticket.get('schema') == RUN_TICKET_SCHEMA,
            'Invalid plan run ticket')
    host = token(ticket.get('node'))
    program = c['programs'].get(name)
    require(program is not None and program['kind'] == 'batch'
            and host in program['profiles'] and host in c['nodes'],
            'Plan ticket program or route is no longer registered')
    require(on is None or on == host, 'Plan ticket node differs from --on')
    # The plan is caller-supplied data. Crossing the authority boundary still
    # requires the same explicit execution option as an ordinary run.
    require(c['nodes'][host]['authority'] == 'Dimension Walker' or on == host,
            'Plan ticket for another authority requires explicit --on')
    require(prefer == 'auto' and not timing_runs, '--from-plan already fixes placement')
    ticket_memory = ticket.get('memory_bytes')
    require(type(ticket_memory) is int and 128*1024**2 <= ticket_memory <= 128*GIB, 'Plan ticket memory out of range')
    require(memory is None or memory == ticket_memory, 'Plan ticket memory differs from --memory')
    require(type(ticket.get('input_present')) is bool and ticket['input_present'] == (input_path is not None),
            'Plan ticket input presence differs from --input')
    input_hash = ticket.get('input_sha256')
    stdout_hash = ticket.get('expected_stdout_sha256')
    require(isinstance(input_hash, str) and SHA.fullmatch(input_hash), 'Invalid input hash in plan ticket')
    require(stdout_hash is None or isinstance(stdout_hash, str) and SHA.fullmatch(stdout_hash),
            'Invalid stdout hash in plan ticket')
    require(expected_input_sha256 is None or expected_input_sha256 == input_hash, 'Plan ticket input hash differs')
    require(expected_stdout_sha256 is None or expected_stdout_sha256 == stdout_hash,
            'Plan ticket stdout hash differs from --expected-stdout-sha256')
    require(ticket == run_ticket(c, name, host, ticket_memory, input_hash, input_path is not None, stdout_hash),
            'Plan ticket differs from the current program or execution binding')
    return host, ticket_memory, input_hash, stdout_hash


def same_intent(previous,current):
    if previous.get('binding_schema')=='omc-launch-intent/2':
        return {k:v for k,v in previous.items() if k!='catalog_sha256'}=={
            k:v for k,v in current.items() if k!='catalog_sha256'}
    if 'binding_schema' in previous:return False
    # Old records have no dependency fingerprint: only a matching original
    # inventory can establish their scope. Never guess an old owner or route.
    return previous=={k:v for k,v in current.items()
                      if k not in ('binding_schema','execution_binding_sha256')}


PREWORKER_PERMIT_SCHEMA = 'hoh-placement-retry-permit/1'
PREWORKER_PERMIT_FIELDS = {
    'schema', 'runId', 'inputSha256', 'planTicketSha256',
    'executionBindingSha256', 'originalRunSha256', 'refusalReceiptId',
    'refusalReceiptCanonicalSha256', 'canaryReceiptId',
    'priorElapsedSeconds', 'nativeTimeoutSeconds', 'maxRetries',
}
PREWORKER_RECOVERY_ARCHIVE = '4f6aea7a8c108ae19c791e7175c08dacdd785803abdacc18baf45a9106de66e5'
PREWORKER_RECOVERY_WORKER_REVISION = '83818a9ae67040bb8e3406a5062b540fdbc627c4'
PREWORKER_RECOVERY_WORKER_SHA256 = '3b5e184bbdabac0c64188d11d86f5cd4a4edf7a58b88f4fa4f9c79ca383e2911'
PREWORKER_RECOVERY_RUN_ID = 'd01-feedback-placement-20261203-01'


def _owner_preworker_permit(profile, key):
    """Read the canonical owner permit already bound by the original profile."""
    argv = profile.get('argv')
    require(key == PREWORKER_RECOVERY_RUN_ID and isinstance(argv, list) and argv and isinstance(argv[0], str),
            'Pre-worker recovery profile is unavailable')
    required = ('--owner-controller-root', '--owner-controller-revision', '--owner-controller-sha256')
    positions = {flag: argv.index(flag) for flag in required if argv.count(flag) == 1}
    require(len(positions) == len(required) and all(positions[flag] + 1 < len(argv) for flag in required),
            'Pre-worker recovery owner release is unavailable')
    release_root, revision, controller_sha = (argv[positions[flag] + 1] for flag in required)
    require(Path(release_root).is_absolute() and re.fullmatch(r'[0-9a-f]{40}', revision) and
            isinstance(controller_sha, str) and SHA.fullmatch(controller_sha),
            'Pre-worker recovery owner release differs')
    from .rebalance_corpus import read_bytes
    ledger_path = _recovery_common_directory().parent.parent / 'HOH/.usl/local/feedback-20261110/remote/d01-offline-stage-owner-tmpfs-execution-20261203.json'
    ledger_raw = read_bytes(ledger_path, limit=64 * 1024)
    ledger = json.loads(ledger_raw)
    rows = ledger.get('verifyAttempts')
    require(ledger.get('schema') == 'hoh-feedback-execution/1' and
            ledger.get('parent') == 'hoh-feedback-mobility-d01-offline-stage-owner-tmpfs-20261130' and
            ledger.get('fixedNode') == 'dev-01' and ledger.get('fixedMemoryBytes') == 3 * GIB and
            ledger.get('maxVerifyAttempts') == 2 and ledger.get('maxVerifySeconds') == 2400 and
            ledger.get('maxAttemptsPerNode') == 2 and
            ledger.get('fixedRunIds') == ['d01-feedback-placement-20261203-01',
                                           'd01-feedback-placement-20261203-02'] and
            ledger.get('archiveSha256') == PREWORKER_RECOVERY_ARCHIVE and
            ledger.get('fixedWorkerRevision') == PREWORKER_RECOVERY_WORKER_REVISION and
            ledger.get('fixedWorkerSha256') == PREWORKER_RECOVERY_WORKER_SHA256 and
            isinstance(rows, list) and len(rows) == 1 and isinstance(rows[0], dict) and
            rows[0].get('runId') == key and rows[0].get('archiveSha256') == ledger['archiveSha256'] and
            rows[0].get('node') == 'dev-01' and rows[0].get('timeoutSeconds') == 1200,
            'Pre-worker recovery owner ledger differs')
    permit = rows[0].get('retryPermit')
    require(isinstance(permit, dict) and set(permit) == PREWORKER_PERMIT_FIELDS and
            permit.get('schema') == PREWORKER_PERMIT_SCHEMA,
            'Pre-worker recovery permit is unavailable')
    return json.dumps(permit, sort_keys=True, separators=(',', ':')).encode(), permit, sha(ledger_raw)


def _receipt_from_stderr(raw):
    rows = []
    for line in raw.decode(errors='replace').splitlines():
        if line.startswith('{"schema": "storage-job-receipt/v1"'):
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError as error:
                raise ValueError('Pre-worker recovery native receipt is malformed') from error
    require(len(rows) == 1, 'Pre-worker recovery native receipt is missing or ambiguous')
    return rows[0]


def _canonical_sha(value):
    return sha(json.dumps(value, sort_keys=True, separators=(',', ':')).encode())


def _recovery_common_directory():
    common = subprocess.run(['git', '-C', str(ROOT), 'rev-parse', '--path-format=absolute', '--git-common-dir'],
                            capture_output=True, text=True, timeout=10, check=False)
    require(common.returncode == 0 and not common.stderr, 'Pre-worker recovery launch registry is unavailable')
    git_dir = Path(common.stdout.strip())
    require(git_dir.is_absolute() and git_dir.name == '.git' and git_dir.is_dir() and not git_dir.is_symlink() and
            git_dir.parent.is_dir() and not git_dir.parent.is_symlink(), 'Pre-worker recovery launch registry differs')
    return git_dir


def _canonical_launch_directory(key):
    return _recovery_common_directory().parent / '.local/launch/runs' / key


def preserve_snapshot_bytes(path, raw, label):
    require(path.parent.is_dir() and not path.parent.is_symlink(), label + ' parent differs')
    if path.exists():
        from .rebalance_corpus import read_bytes
        require(read_bytes(path, limit=8 * 1024**2) == raw, label + ' differs')
        return
    temporary = path.with_name('.' + path.name + '.' + uuid.uuid4().hex + '.tmp')
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_NOFOLLOW', 0), 0o600)
    try:
        with os.fdopen(descriptor, 'wb') as output:
            output.write(raw)
            output.flush()
            os.fsync(output.fileno())
        try:
            os.link(temporary, path)
        except FileExistsError:
            from .rebalance_corpus import read_bytes
            require(read_bytes(path, limit=8 * 1024**2) == raw, label + ' differs')
        parent = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(parent)
        finally:
            os.close(parent)
    finally:
        temporary.unlink(missing_ok=True)


def _recovery_read(path, label, limit):
    from .rebalance_corpus import read_bytes
    try:
        return read_bytes(path, limit=limit)
    except (OSError, ValueError) as error:
        raise ValueError(label + ' is unavailable') from error


def preworker_recovery(old, directory, request, plan_ticket, permit_raw, permit, *, commit=False):
    """Validate the one owner-authorized retry for a scratch job that never started."""
    require(old.get('schema') == 'omc-program-run/1' and old.get('status') == 'FAILED' and
            old.get('returncode') == 125 and old.get('transport_error') is None and
            old.get('execution_owner') == 'scratch' and old.get('node') == 'dev-01' and
            old.get('execution_host_uid') == 'host:dev-01',
            'Pre-worker recovery requires the exact scratch refusal')
    canonical_directory = _canonical_launch_directory(old['run_id'])
    require(directory.resolve() == canonical_directory.resolve() and directory == canonical_directory,
            'Pre-worker recovery requires the canonical launch directory')
    original_raw = _recovery_read(directory / 'run.json', 'Pre-worker recovery original run', 1024 * 1024)
    stdout = _recovery_read(directory / 'stdout', 'Pre-worker recovery original stdout', 8 * 1024**2)
    stderr = _recovery_read(directory / 'stderr', 'Pre-worker recovery original stderr', 8 * 1024**2)
    input_raw = _recovery_read(directory / 'input', 'Pre-worker recovery original input', 1024**2)
    receipt = _receipt_from_stderr(stderr)
    project = sha(os.fsencode(_recovery_common_directory().resolve()))[:20]
    require(isinstance(receipt.get('id'), str) and re.fullmatch(r'[0-9a-f]{32}', receipt['id']),
            'Pre-worker recovery receipt identity differs')
    expected = {
        'runId': old['run_id'], 'inputSha256': old['request']['input_sha256'],
        'planTicketSha256': old['request'].get('plan_ticket_sha256'),
        'executionBindingSha256': old['request']['execution_binding_sha256'],
        'originalRunSha256': sha(original_raw), 'refusalReceiptId': receipt.get('id'),
        'refusalReceiptCanonicalSha256': _canonical_sha(receipt),
    }
    require(all(permit.get(key) == value for key, value in expected.items()) and
            isinstance(permit.get('canaryReceiptId'), str) and re.fullmatch(r'[0-9a-f]{32}', permit['canaryReceiptId']) and
            type(permit.get('priorElapsedSeconds')) in (int, float) and math.isfinite(permit['priorElapsedSeconds']) and
            type(permit.get('nativeTimeoutSeconds')) is int and
            permit['nativeTimeoutSeconds'] == math.floor(1200 - permit['priorElapsedSeconds']) and
            1 <= permit['nativeTimeoutSeconds'] < 1200 and permit.get('maxRetries') == 1,
            'Pre-worker recovery permit does not bind the original refusal')
    started = receipt.get('started_at')
    finished = receipt.get('finished_at')
    require(isinstance(started, str) and isinstance(finished, str), 'Pre-worker recovery receipt timing is unavailable')
    try:
        elapsed = (datetime.fromisoformat(finished) - datetime.fromisoformat(started)).total_seconds()
    except ValueError as error:
        raise ValueError('Pre-worker recovery receipt timing is unavailable') from error
    require(math.isfinite(elapsed) and elapsed >= 0 and round(elapsed, 6) == permit['priorElapsedSeconds'],
            'Pre-worker recovery elapsed time differs from the permit')
    require(stdout == b'' and old.get('stdout_sha256') == sha(stdout) and
            old.get('stderr_sha256') == sha(stderr) and sha(input_raw) == old['request']['input_sha256'] and
            receipt.get('project') == project and receipt.get('label') == owner_label(old['run_id']) and
            receipt.get('ram_limit_bytes') == 3 * GIB and
            receipt.get('swap_limit_bytes') == 0 and receipt.get('budget_bytes') == 2 * GIB and
            receipt.get('exit_code') == 125 and receipt.get('work_dir') is None and
            receipt.get('child_pid') in (None, '') and
            isinstance(receipt.get('reason'), str) and "'/usr/bin/du'" in receipt['reason'] and
            'timed out after 90 seconds' in receipt['reason'],
            'Pre-worker recovery refusal differs from the permit')
    persisted = Path.home() / '.local/state/storage-guard/receipts' / (receipt['id'] + '.json')
    persisted_raw = _recovery_read(persisted, 'Pre-worker recovery persisted receipt', 1024 * 1024)
    require(_canonical_sha(json.loads(persisted_raw)) == permit['refusalReceiptCanonicalSha256'] and
            not (persisted.parent.parent / 'leases' / (receipt['id'] + '.json')).exists(),
            'Pre-worker recovery receipt or lease differs')
    require(plan_ticket is not None and plan_ticket.get('sha256') == permit['planTicketSha256'] and
            request['execution_binding_sha256'] == permit['executionBindingSha256'] and
            request['input_sha256'] == permit['inputSha256'],
            'Pre-worker recovery request differs from the permit')
    state = {
        'schema': 'omc-preworker-recovery/1', 'original_run_sha256': expected['originalRunSha256'],
        'permit_sha256': sha(permit_raw), 'refusal_receipt_canonical_sha256': expected['refusalReceiptCanonicalSha256'],
        'prior_elapsed_seconds': permit['priorElapsedSeconds'],
        'native_timeout_seconds': permit['nativeTimeoutSeconds'], 'max_retries': 1,
    }
    if commit:
        recovery = directory / 'preworker-recovery'
        recovery.mkdir(mode=0o700, exist_ok=True)
        require(recovery.is_dir() and not recovery.is_symlink() and recovery.resolve() == recovery,
                'Pre-worker recovery archive differs')
        preserve_snapshot_bytes(recovery / 'original-run.json', original_raw, 'Pre-worker recovery original run')
        preserve_snapshot_bytes(recovery / 'original-input', input_raw, 'Pre-worker recovery original input')
        preserve_snapshot_bytes(recovery / 'original-stdout', stdout, 'Pre-worker recovery original stdout')
        preserve_snapshot_bytes(recovery / 'original-stderr', stderr, 'Pre-worker recovery original stderr')
        preserve_snapshot_bytes(recovery / 'permit.json', permit_raw, 'Pre-worker recovery permit')
        state_path = recovery / 'state.json'
        if state_path.exists():
            require(load(state_path) == state, 'Pre-worker recovery was already consumed')
        else:
            atomic(state_path, state)
    return state


def original_node(c,value):
    """Resolve stable identity, never re-target an old run by a mutable alias."""
    rows=[r for r in value.get('plan',{}).get('candidates',[]) if r.get('node')==value.get('node')]
    identities=[value.get('execution_host_uid'),(value.get('owner_receipt') or {}).get('host_uid')]
    for row in rows:
        identities.extend([row.get('host_uid'),row.get('observation',{}).get('owner_identity',{}).get('host_uid')])
    identities={x for x in identities if x is not None}
    require(len(identities)==1,'Original execution host identity unavailable or conflicting')
    uid=next(iter(identities))
    found=[n for n in c['nodes'].values() if n['uid']==uid]
    require(len(found)==1 and found[0]['adapter']==value['execution_owner'],'Original execution owner is not registered')
    return found[0]


def parallel_rollout_plan(c, old, name, new_key=None, memory=None, planner=plan):
    """Prepare a read-only, fail-closed D02 old/new runner comparison.

    This verifies the recorded owner ledger scope and a fresh admission preview.
    It deliberately does not launch either request.  A caller must still run the
    returned isolated fixture before treating a rollout as safe.
    """
    require(isinstance(old, dict) and old.get('schema') == 'omc-program-run/1',
            'Old OMC run record required')
    require(isinstance(old.get('run_id'), str), 'Old run ID unavailable')
    request = old.get('request')
    require(isinstance(request, dict) and request.get('binding_schema') == 'omc-launch-intent/2' and
            isinstance(request.get('execution_binding_sha256'), str) and SHA.fullmatch(request['execution_binding_sha256']),
            'Old request lacks its execution binding')
    if old.get('status') == 'WAITING':
        # No owner selected and no effect started.  Do not turn a catalog edit
        # into a new binding for a request that was waiting under an old policy.
        return {
            'schema': 'omc-parallel-rollout-plan/1',
            'status': 'WAITING_REQUIRES_OLD_OWNER_EVIDENCE',
            'old_run_id': old['run_id'],
            'old_execution_binding_sha256': request['execution_binding_sha256'],
            'reservation_created': False, 'execution_started': False,
            'reason': 'WAITING_REQUEST_HAS_NO_OLD_OWNER_ADMISSION_OR_EFFECT',
            'review_required': [
                'PRESERVE_ORIGINAL_WAITING_BINDING',
                'OBTAIN_OLD_POLICY_AND_OWNER_EVIDENCE',
                'OWNER_DECIDES_COMPLETE_CANCEL_OR_EXPLICIT_REPLAN',
            ],
        }
    require(old.get('status') in {'START_INTENT', 'UNKNOWN'},
            'Old request is not awaiting an isolated rollout check')
    require(new_key is not None, 'New request ID is required for an active old request')
    token(new_key); require(new_key != old['run_id'], 'New request needs a distinct ID')
    old_node = original_node(c, old)
    require(old_node['adapter'] == 'cluster-job' and old.get('execution_host_uid') == old_node['uid'],
            'Parallel rollout requires the recorded cluster owner')
    old_scope, old_scope_schema = old.get('owner_ledger_scope_sha256'), old.get('owner_ledger_scope_schema')
    require(old_scope_schema == 'omc-cluster-ledger-scope/1' and
            isinstance(old_scope, str) and SHA.fullmatch(old_scope),
            'Old request lacks a native ledger scope proof')
    old_identity = next((row.get('observation', {}).get('owner_identity')
                         for row in old.get('plan', {}).get('candidates', [])
                         if row.get('node') == old.get('node')), None)
    require(isinstance(old_identity, dict) and set(old_identity) ==
            {'host_uid', 'policy_sha256', 'runner_sha256', 'python_sha256'},
            'Old execution owner identity unavailable')
    aliases = [alias for alias, node in c['nodes'].items() if node is old_node]
    require(len(aliases) == 1, 'Original cluster owner alias unavailable')
    old_alias = aliases[0]
    require(name in c['programs'] and c['programs'][name]['kind'] == 'batch',
            'New runner program is not registered')
    candidate_binding = execution_binding(c, name, old_alias)
    require(candidate_binding != request['execution_binding_sha256'],
            'New runner binding is identical to the old request')
    decision = planner(c, name, memory, old_alias, 'auto')
    require(decision.get('status') == 'READY' and decision.get('selected') == old_alias,
            'New runner is not currently admitted on the old request owner')
    selected = next((row for row in decision.get('candidates', []) if row.get('node') == old_alias), None)
    observation = selected.get('observation') if isinstance(selected, dict) else None
    require(isinstance(observation, dict) and observation.get('reservation') is False,
            'Rollout preview created or lacks an owner reservation observation')
    new_identity = observation.get('owner_identity')
    require(isinstance(new_identity, dict) and new_identity.get('host_uid') == old_node['uid'] and
            new_identity.get('runner_sha256') == old_node['runner_sha256'],
            'Fresh runner owner identity is unavailable')
    require(new_identity['runner_sha256'] != old_identity['runner_sha256'],
            'Old and new runner revisions are not distinct')
    require(observation.get('ledger_scope_schema') == old_scope_schema and
            observation.get('ledger_scope_sha256') == old_scope,
            'Old and new runners do not prove the same native ledger scope')
    return {
        'schema': 'omc-parallel-rollout-plan/1',
        'status': 'PREPARED_NOT_EXECUTED',
        'old_run_id': old['run_id'], 'new_run_id': new_key,
        'host_uid': old_node['uid'], 'owner_adapter': 'cluster-job',
        'old_runner_sha256': old_identity['runner_sha256'],
        'new_runner_sha256': new_identity['runner_sha256'],
        'ledger_scope_schema': old_scope_schema, 'ledger_scope_sha256': old_scope,
        'old_execution_binding_sha256': request['execution_binding_sha256'],
        'new_execution_binding_sha256': candidate_binding,
        'fresh_owner_admission': selected,
        'reservation_created': False, 'execution_started': False,
        'isolated_fixture_required': [
            'OLD_ID_RECONCILE_AFTER_LOST_REPLY',
            'NEW_ID_ADMISSION_UNDER_SHARED_OWNER_LOCK',
            'DUPLICATE_EFFECT_RECEIPT_RECONCILIATION',
        ],
    }


def workload_input(program, input_path):
    if input_path is None:
        return b''
    require(program['stdin'] == 'workload-data', 'Program does not accept input')
    from .rebalance_corpus import read_bytes
    return read_bytes(Path(input_path).absolute(), limit=1024**2)


def result_collection(directory, output_limit):
    """Hash local result files without treating absent or unreadable files as a pass."""
    from .rebalance_corpus import read_bytes
    started = launch_phases.clock_start()
    artifacts = []
    try:
        for name in ('stdout', 'stderr'):
            path = Path(directory) / name
            require(path.is_file() and not path.is_symlink(), 'Result file unavailable: ' + name)
            raw = read_bytes(path.absolute(), limit=output_limit)
            artifacts.append({'name': name, 'bytes': len(raw), 'sha256': sha(raw)})
        return {'status': 'COLLECTED', **launch_phases.clock_end(started),
                'artifacts': artifacts}
    except (OSError, ValueError) as error:
        return {'status': 'FAILED', **launch_phases.clock_end(started),
                'artifacts': artifacts, 'reason': str(error)[:160]}


def lifecycle_trace(input_elapsed, input_present, input_sha256, dispatch=None, collection=None, verification=None, archive_stage=None):
    """Describe only phases the general launcher directly observes.

    A program registration has no generic verifier or remote artifact collector.
    Those phases stay explicit instead of inheriting dispatch duration.
    """
    snapshot = {'status': 'SNAPSHOTTED' if input_present else 'NOT_APPLICABLE',
                'elapsed_seconds': round(input_elapsed, 6)}
    if input_present:
        snapshot['input_sha256'] = input_sha256
    return {
        'schema': 'omc-launch-lifecycle/2' if archive_stage is not None else 'omc-launch-lifecycle/1',
        'phases': {
            'input_snapshot': snapshot,
            'archive_stage': archive_stage if archive_stage is not None else {'status': 'NOT_OBSERVED'},
            'owner_dispatch': dispatch or {'status': 'PENDING'},
            'result_collection': collection or {'status': 'PENDING'},
            'verification': verification or {'status': 'NOT_DECLARED',
                                              'reason': 'REGISTERED_PROGRAM_HAS_NO_VERIFIER'},
        },
        'scope': ('INPUT_SNAPSHOT_AND_LOCAL_RESULT_COLLECTION; owner_dispatch may include native staging and '
                  'execution; verification requires a program-specific registered contract'),
    }


def verify_stdout(collection, expected_stdout_sha256):
    started = launch_phases.clock_start()
    if expected_stdout_sha256 is None:
        return {'status': 'NOT_DECLARED', 'reason': 'NO_EXPECTED_STDOUT_SHA256'}
    if collection.get('status') != 'COLLECTED':
        return {'status': 'NOT_ATTEMPTED', 'reason': 'RESULT_COLLECTION_UNCONFIRMED',
                **launch_phases.clock_end(started)}
    stdout = next((item for item in collection['artifacts'] if item['name'] == 'stdout'), None)
    require(stdout is not None, 'Collected result lacks stdout')
    status = 'VERIFIED' if stdout['sha256'] == expected_stdout_sha256 else 'FAILED'
    return {'status': status, **launch_phases.clock_end(started),
            'expected_stdout_sha256': expected_stdout_sha256, 'actual_stdout_sha256': stdout['sha256']}


def verified_total_timing(lifecycle, observed_at, route_binding_sha256, expected_stdout_sha256):
    phases = lifecycle['phases']
    require(phases['input_snapshot']['status'] in {'SNAPSHOTTED', 'NOT_APPLICABLE'},
            'Input snapshot phase unavailable')
    require(phases['owner_dispatch']['status'] == 'SUCCEEDED', 'Owner dispatch was not successful')
    require(phases['result_collection']['status'] == 'COLLECTED', 'Result collection was not complete')
    verification = phases['verification']
    require(verification['status'] == 'VERIFIED' and
            verification['actual_stdout_sha256'] == verification['expected_stdout_sha256'] == expected_stdout_sha256,
            'Output verification did not pass')
    collected = [item['sha256'] for item in phases['result_collection']['artifacts'] if item['name']=='stdout']
    require(collected == [expected_stdout_sha256], 'Verified output differs from collected stdout')
    durations = [phases[name]['elapsed_seconds'] for name in
                 ('input_snapshot', 'owner_dispatch', 'result_collection', 'verification')]
    require(all(type(seconds) in (int,float) and 0 <= seconds <= 7*86400 for seconds in durations),
            'Invalid verified phase duration')
    elapsed = sum(durations)
    require(type(elapsed) in (int, float) and math.isfinite(elapsed) and elapsed > 0,
            'Verified lifecycle duration unavailable')
    return {'schema': 'omc-launch-verified-timing/1', 'elapsed_seconds': round(elapsed, 6),
            'observed_at': observed_at, 'route_binding_sha256': route_binding_sha256,
            'expected_stdout_sha256': expected_stdout_sha256,
            'scope': 'SEQUENTIAL_INPUT_SNAPSHOT_OWNER_DISPATCH_LOCAL_COLLECTION_STDOUT_VERIFICATION'}


def settle_pool_claim(record, value):
    if not value.get('physical_pool_claim') or value['status'] not in {'SUCCEEDED','FAILED','CANCELLED','WAITING'}:
        return
    # Recover the exact owner binding even if the current catalog has rotated.
    try:
        catalog, _ = load_catalog_snapshot(snapshot_state_for_runs(record.parent.parent),
                                           value['request']['catalog_sha256'])
        launch_pool.finish(catalog['nodes'][value['node']]['physical_pool'], value)
    except (OSError, KeyError, ValueError, TypeError) as error:
        # Keep the durable owner result readable. Replaying the same ID retries
        # settlement without a second dispatch or an unverified budget release.
        value['pool_settlement_pending'] = str(error)[:200]
        return False
    value.pop('pool_settlement_pending', None)
    return True


def save_reconciled(record, value):
    """Keep an output contract in force when an owner replays its native result."""
    expected = value['request'].get('expected_stdout_sha256')
    if expected is not None and value['status'] == 'SUCCEEDED':
        # The native adapter already checked the original owner output limit.
        collection = result_collection(record.parent, 64*1024**2)
        verified = verify_stdout(collection, expected)
        value['output_recheck'] = verified
        if verified['status'] != 'VERIFIED':
            value.update(status='FAILED', verification_failed=True,
                         reason='EXPECTED_STDOUT_SHA256_MISMATCH' if verified['status']=='FAILED'
                         else 'RESULT_COLLECTION_UNCONFIRMED')
            value.pop('verified_timing', None)
    atomic(record, value)
    settle_pool_claim(record, value)


def timing_ids(ids, on, prefer):
    require(isinstance(ids, (tuple, list)) and len(ids) <= MAX_TIMING_RUNS,
            f'At most {MAX_TIMING_RUNS} timing runs may be supplied')
    require(not ids or (on is None and prefer == 'auto'), 'Timing selection requires automatic placement')
    names = sorted(token(key) for key in ids)
    require(len(set(names)) == len(names), 'Duplicate timing run ID')
    return names


def timing_records(root, ids):
    records = []
    for key in ids:
        directory = run_directory(root, key, create=False)
        record = load(directory / 'run.json')
        require(isinstance(record, dict) and record.get('run_id') == key, 'Timing run ID differs from saved record')
        record.pop('external_collection', None)
        external = directory / 'external-collection.json'
        if external.is_file() and not external.is_symlink():
            from .rebalance_corpus import read_bytes
            try:
                record['external_collection'] = json.loads(read_bytes(external, limit=8192))
            except (OSError, ValueError):
                pass  # The timing selector will exclude an unconfirmed required collection.
        records.append(record)
    return records


def plan_with_timing(c, name, root, timing_runs, input_path=None, memory=None, on=None, prefer='auto',
                     expected_stdout_sha256=None, *, scratch_timing_runs=(), chu_timing_runs=()):
    if expected_stdout_sha256 is not None:
        require(isinstance(expected_stdout_sha256, str) and SHA.fullmatch(expected_stdout_sha256),
                'Expected stdout digest must be SHA-256')
    ids = timing_ids(timing_runs, on, prefer)
    if scratch_timing_runs:
        require(not ids and not chu_timing_runs and on == 'dev-01' and on in c['programs'][name]['profiles'] and
                c['nodes'][on]['adapter'] == 'scratch' and prefer == 'auto' and
                0 < len(scratch_timing_runs) <= 16, 'Scratch timing requires a registered dev-01 scratch profile')
    if chu_timing_runs:
        require(not ids and not scratch_timing_runs and name == 'chu-ci-check' and on == 'dgx' and
                on in c['programs'][name]['profiles'] and c['nodes'][on]['adapter'] == 'cluster-job' and
                prefer == 'auto' and 0 < len(chu_timing_runs) <= 16,
                'CHU timing requires the registered DGX CHU profile')
    data = workload_input(c['programs'][name], input_path)
    records = timing_records(root, ids)
    decision = plan(c, name, memory, on, prefer)
    from .cluster_owner import describe_observer
    describe_observer(c, decision, Path(root).parent)
    if expected_stdout_sha256 is not None:
        decision['expected_stdout_sha256'] = expected_stdout_sha256
    input_sha256 = sha(data)
    if ids:
        from .launch_timing import choose
        decision = choose(c, name, decision, records, input_sha256=input_sha256,
                          input_present=input_path is not None, now=time.time(),
                          expected_stdout_sha256=expected_stdout_sha256)
    if scratch_timing_runs:
        from . import async_phase_evidence
        envelope = json.loads(data)
        require(isinstance(envelope, dict) and set(envelope) == {'schema', 'run_id', 'campaign'} and
                envelope['schema'] == 'omc-feedback-scratch-input/1', 'Expected fixed scratch campaign input')
        campaign = envelope['campaign']
        require(isinstance(campaign, dict) and campaign.get('schema') == 'hoh-feedback-scratch-campaign/1' and
                campaign.get('run_id') == token(envelope['run_id']) and campaign.get('node') == c['nodes'][on]['uid'] and
                decision['memory_bytes'] == campaign.get('memory_bytes') == 3 * GIB and
                c['programs'][name]['timeout_seconds'] == campaign.get('timeout_seconds') == 1200,
                'Target differs from the scratch timing cohort')
        samples = [token(key) for key in scratch_timing_runs]
        require(len(set(samples)) == len(samples) and envelope['run_id'] not in samples, 'Repeated or self timing sample')
        profile = c['programs'][name]['profiles'][on]
        try:
            worker = async_phase_evidence.scratch_timing_worker_binding(profile, campaign)
        except (OSError, TypeError, ValueError) as error:
            forecast = {
                'schema': async_phase_evidence.NATIVE_SCRATCH_NEXT_PLAN_SCHEMA,
                'read_only': True,
                'automatic_route_selection': 'NOT_PERFORMED',
                'status': 'HOLD_WORKER_PIN_UNAVAILABLE',
                'reason': str(error)[:200],
                'next_action': 'RECHECK_REGISTERED_PROFILE_AND_OWNER_WORKER_PINS',
            }
        else:
            forecast = async_phase_evidence.next_native_scratch_timing(
                [{'run_record': str(Path(root) / key / 'run.json')} for key in samples],
                archive_sha256=campaign['archive_sha256'], worker_sha256=worker['worker_sha256'],
                host_uid=c['nodes'][on]['uid'], now=time.time(),
                program_binding={'program': name, 'program_sha256': digest(c['programs'][name]),
                                 'execution_binding_sha256': execution_binding(c, name, on)})
            forecast['worker_binding'] = worker
        decision['scratch_timing'] = forecast
    if chu_timing_runs:
        if expected_stdout_sha256 is not None:
            forecast = {'schema': 'omc-chu-async-next-plan/1', 'read_only': True,
                        'automatic_route_selection': 'NOT_PERFORMED',
                        'status': 'HOLD_CHU_OUTPUT_CONTRACT_UNSUPPORTED',
                        'next_action': 'USE_THE_OWNER_CHU_RECEIPT_CONTRACT_WITHOUT_A_GENERIC_STDOUT_PREDICTION'}
        elif decision['memory_bytes'] != c['programs'][name]['memory_bytes'] or decision['memory_bytes'] != 4 * GIB:
            forecast = {'schema': 'omc-chu-async-next-plan/1', 'read_only': True,
                        'automatic_route_selection': 'NOT_PERFORMED',
                        'status': 'HOLD_CHU_MEMORY_CONTRACT_MISMATCH',
                        'next_action': 'USE_THE_REGISTERED_4G_CHU_MEMORY_CONTRACT'}
        else:
            from . import chu_timing
            try:
                body = json.loads(data)
            except (UnicodeDecodeError, json.JSONDecodeError) as error:
                raise ValueError('CHU timing requires the fixed archive input') from error
            require(isinstance(body, dict) and set(body) == {'archive_sha256', 'revision'} and
                    isinstance(body['archive_sha256'], str) and SHA.fullmatch(body['archive_sha256']) and
                    isinstance(body['revision'], str) and re.fullmatch(r'[a-f0-9]{40}', body['revision']),
                    'CHU timing input differs from the staged archive contract')
            samples = [token(key) for key in chu_timing_runs]
            require(len(set(samples)) == len(samples), 'Duplicate CHU timing sample')
            forecast = chu_timing.next_chu_timing(
                [{'record_path': str(CHU_TIMING_AREA / key / 'record.json')} for key in samples],
                runs_root=Path(root), expected_program_sha256=digest(c['programs'][name]),
                expected_input_sha256=input_sha256, expected_archive_sha256=body['archive_sha256'],
                expected_revision=body['revision'], expected_host_uid=c['nodes'][on]['uid'],
                expected_execution_binding_sha256=execution_binding(c, name, on),
                expected_memory_bytes=decision['memory_bytes'], now=time.time())
        decision['chu_timing'] = forecast
    if ((scratch_timing_runs or chu_timing_runs) and decision['status'] == 'READY'
            and forecast['status'] == 'READY_FOR_LATER_TIMING_PREDICTION'):
        decision['estimated_external_phase_seconds'] = forecast['coordinator_elapsed_seconds_median']
        decision['estimated_external_phase_breakdown_seconds'] = forecast['phase_seconds_median']
        decision['estimated_external_phase_gap_seconds'] = forecast['coordinator_phase_gap_seconds_median']
    if decision['status'] == 'READY' and decision['selected']:
        decision['run_ticket'] = run_ticket(c, name, decision['selected'], decision['memory_bytes'],
                                            input_sha256, input_path is not None, expected_stdout_sha256)
    return decision


def fresh_dispatch_result(adapter, result, sent_at, observed_at, elapsed):
    # These two owners may return the stored result for an existing key.
    # Only use a receipt consistent with work performed during this dispatch.
    if adapter not in {'windows-job', 'cluster-job'}:
        return True
    receipt = result.get('owner_receipt') or {}
    duration = receipt.get('elapsed_seconds')
    finished = receipt.get('finished_at_epoch' if adapter == 'cluster-job' else 'at')
    if type(duration) not in (int, float) or type(finished) not in (int, float):
        return False
    if not (0 <= duration <= elapsed + 0.001 and sent_at <= finished <= observed_at):
        return False
    if adapter == 'cluster-job':
        started = receipt.get('started_at_epoch')
        return type(started) in (int, float) and sent_at <= started <= finished
    return finished - duration >= sent_at - 0.001


def confirm_recovery_shutdown(directory, key, project, ram, disk, exit_code, sent_at, observed_at):
    from .async_phase_evidence import _owner_receipt
    _, terminal = _owner_receipt(directory, key)
    require(all(isinstance(terminal.get(field), str) for field in ('started_at', 'finished_at')),
            'Owner shutdown receipt has no execution interval')
    began = datetime.fromisoformat(terminal['started_at'])
    ended = datetime.fromisoformat(terminal['finished_at'])
    require(terminal.get('label') == owner_label(key) and terminal.get('project') == project
            and terminal.get('ram_limit_bytes') == ram and terminal.get('budget_bytes') == disk
            and type(terminal.get('exit_code')) is int and terminal['exit_code'] == exit_code
            and (terminal.get('reason') == 'command completed' or
                 (terminal.get('reason') == 'interrupted' and exit_code == 128 + signal.SIGTERM))
            and began.tzinfo and ended.tzinfo and sent_at <= began.timestamp() <= ended.timestamp() <= observed_at,
            'Owner shutdown did not produce the terminal receipt for this attempt')


def run(c, name, root, key, input_path=None, memory=None, on=None, prefer='auto', planner=plan, executor=execute,
        expected_input_sha256=None, *, timing_runs=(), expected_stdout_sha256=None, plan_ticket=None,
        rollout_scope_sha256=None, recover_preworker=False, admission_preflight=None, archive_stage=None):
    if plan_ticket is not None:
        on, memory, expected_input_sha256, expected_stdout_sha256 = bind_plan_ticket(
            c, name, plan_ticket, input_path, memory, on, prefer, timing_runs,
            expected_input_sha256, expected_stdout_sha256)
    ids = timing_ids(timing_runs, on, prefer)
    require(key not in ids, 'A run cannot use itself as timing evidence')
    directory=run_directory(root,key,create=not recover_preworker);root=directory.parent
    with run_lock(directory/'.lock'):
        p = c['programs'][name]; require(p['kind'] == 'batch', 'Batch required')
        input_started = time.perf_counter()
        data = workload_input(p, input_path)
        input_elapsed = time.perf_counter() - input_started
        if expected_input_sha256 is not None:
            require(isinstance(expected_input_sha256, str) and SHA.fullmatch(expected_input_sha256)
                    and sha(data) == expected_input_sha256, 'Approved input changed before dispatch')
        require(expected_stdout_sha256 is None or
                isinstance(expected_stdout_sha256, str) and SHA.fullmatch(expected_stdout_sha256),
                'Expected stdout SHA-256')
        request = {'program': name, 'program_sha256': digest(p), 'catalog_sha256': digest(c),
                   'input_sha256': sha(data), 'input_present': bool(input_path), 'memory': memory, 'on': on, 'prefer': prefer,
                   'binding_schema':'omc-launch-intent/2','execution_binding_sha256':execution_binding(c,name,on)}
        if ids:
            request['timing_run_ids'] = ids
        if expected_stdout_sha256 is not None:
            request['expected_stdout_sha256'] = expected_stdout_sha256
        if plan_ticket is not None:
            request['plan_ticket_sha256'] = plan_ticket['sha256']
        proof=admission_preflight
        if admission_preflight is not None:
            require(name=='hoh-ci-acceptance' and admission_preflight['input']==json.loads(data),
                    'Submission input differs from native admission preflight')
        record = directory / 'run.json'
        # Capture before durable intent or WAITING state.  Existing records
        # retain their original digest and are never reclassified using a later
        # catalog snapshot.
        if recover_preworker:
            require(record.exists(), 'Pre-worker recovery requires the original failed launch')
        elif not record.exists():
            capture_catalog_snapshot(snapshot_state_for_runs(root, create=True), c)
        refusals=[]
        recovery = None
        permit_raw = permit = None
        if record.exists():
            old = load(record); require(same_intent(old['request'],request), 'Run ID already binds a different request')
            if settle_pool_claim(record, old) is False:
                return {**old, 'replayed': True}
            if old['status'] != 'WAITING':
                if not recover_preworker:
                    return {**old, 'replayed': True}
                require(old.get('node') == 'dev-01' and on == 'dev-01' and
                        c['nodes']['dev-01']['adapter'] == 'scratch' and plan_ticket is not None,
                        'Pre-worker recovery requires the original dev-01 plan')
                permit_raw, permit, ledger_sha = _owner_preworker_permit(p['profiles']['dev-01'], key)
                recovery = preworker_recovery(old, directory, request, plan_ticket, permit_raw, permit)
            elif recover_preworker:
                raise ValueError('Pre-worker recovery cannot submit a waiting launch')
            prior_scope = old.get('rollout_scope_sha256')
            if prior_scope is not None:
                require(rollout_scope_sha256 in (None, prior_scope), 'Prior rollout ledger changed')
                rollout_scope_sha256 = prior_scope
            request['catalog_sha256']=old['request']['catalog_sha256']
            proof=old.get('admission_preflight')
            refusals=list(old.get('prestart_refusals',[]))[-16:]
        state_capacity(root, p['max_output_bytes'] + len(data) + 65536)
        # Only confirmed non-starts may defer a candidate. UNKNOWN attempts
        # already returned above and explicit placement never silently changes.
        deferred={row['node'] for row in refusals if not on and row.get('node') in p['profiles']
                  and isinstance(row.get('at'),(int,float)) and 0<=time.time()-row['at']<30}
        planning=c
        if deferred:
            planning=copy.deepcopy(c)
            planning['programs'][name]['profiles']={k:v for k,v in p['profiles'].items() if k not in deferred}
        records = timing_records(root, ids)
        decision = (planner(planning, name, memory, on, prefer, admission_label=owner_label(key))
                    if planner is plan else planner(planning, name, memory, on, prefer))
        if ids:
            from .launch_timing import choose
            decision = choose(c, name, decision, records, input_sha256=request['input_sha256'],
                              input_present=request['input_present'], now=time.time(),
                              expected_stdout_sha256=expected_stdout_sha256)
        from .cluster_owner import describe_observer
        describe_observer(c, decision, root.parent)
        if deferred:decision['deferred_prestart_nodes']=sorted(deferred)
        if archive_stage is not None:
            require(on is not None and launch_phases.bound_stage(
                archive_stage, key, request['input_sha256'], request['program_sha256'],
                execution_binding(c, name, on), c['nodes'][on]['uid'])
                and archive_stage['archive_sha256'] == json.loads(data).get('archive_sha256'),
                'Archive stage differs from the registered launch')
        value = {'schema': 'omc-program-run/1', 'run_id': key, 'request': request, 'plan': decision,
                 'status': decision['status'], 'updated_at': time.time(),
                 'lifecycle': lifecycle_trace(input_elapsed, bool(input_path), request['input_sha256'], archive_stage=archive_stage)}
        if proof is not None:value['admission_preflight']=proof
        if plan_ticket is not None:
            value['consumed_plan_ticket'] = plan_ticket
            require(not decision['selected'] or decision['status'] == 'READY' and decision['selected'] == on,
                    'Plan ticket route was not preserved')
        if refusals:value['prestart_refusals']=refusals
        if rollout_scope_sha256 is not None:
            require(isinstance(rollout_scope_sha256, str) and SHA.fullmatch(rollout_scope_sha256), 'Invalid rollout scope')
            value['rollout_scope_sha256'] = rollout_scope_sha256
            if decision['selected']:
                selected = next(row for row in decision['candidates'] if row['node'] == decision['selected'])
                observation = selected['observation']
                require(c['nodes'][decision['selected']]['adapter'] == 'cluster-job' and
                        observation.get('ledger_scope_schema') == 'omc-cluster-ledger-scope/1' and
                        observation.get('rollout_scope_sha256') == rollout_scope_sha256,
                        'Selected owner differs from rollout ledger')
        scope_arg = {} if rollout_scope_sha256 is None else {'rollout_scope_sha256': rollout_scope_sha256}
        if not decision['selected'] and recovery is not None:
            return {**old, 'recovery_preview': decision, 'recovery_permit_sha256': recovery['permit_sha256']}
        # A waiting request needs the same immutable input as a selected one on resume.
        stdin = directory / 'input'
        if input_path and recovery is None:
            preserve_snapshot_bytes(stdin, data, 'Launch input snapshot')
        elif recovery is not None:
            require(_recovery_read(stdin, 'Pre-worker recovery original input', 1024**2) == data,
                    'Pre-worker recovery input changed before dispatch')
        if not decision['selected']:
            atomic(record, value); return value
        host = decision['selected']; n = c['nodes'][host]; profile = p['profiles'][host]
        value.update(status='START_INTENT', node=host, execution_host_uid=n['uid'], execution_owner=n['adapter'],
                     memory_enforcement='HARD_CGROUP_LIMIT' if n['adapter'] == 'scratch' else 'OWNER_MEMORY_HIGH_SOFT_LIMIT',
                     reservation_semantics='DELEGATED_TO_MANAGED_SCRATCH' if n['adapter'] == 'scratch' else 'NONE_SOFT_THROTTLING_ONLY')
        if recovery is not None:
            value['preworker_recovery'] = recovery
            value['preworker_recovery_metadata'] = {
                'owner_ledger_sha256': ledger_sha, 'selected_for_timing': False,
                'reason': 'RECOVERY_TIMEOUT_DIFFERS_FROM_FRESH_1200_SECOND_SAMPLE',
            }
        if n['adapter'] == 'windows-job':
            value.update(memory_enforcement='HARD_WINDOWS_JOB_OBJECT', reservation_semantics='OWNER_SERIAL_LOCK_AND_FRESH_ADMISSION')
        if n['adapter'] == 'cluster-job':
            selected = next(r for r in decision['candidates'] if r['node']==host)
            value.update(memory_enforcement=selected['observation']['owner_state'],
                         reservation_semantics='OWNER_LOCK_AND_AGGREGATE_BUDGET')
            # Future version rollouts can prove that both runner revisions use
            # the same native request-key and reservation ledger.  Legacy
            # records without this owner-provided identity remain unsupported.
            scope = selected['observation'].get('ledger_scope_sha256')
            if scope is not None:
                scope_schema = selected['observation'].get('ledger_scope_schema')
                require(scope_schema == 'omc-cluster-ledger-scope/1' and
                        isinstance(scope, str) and SHA.fullmatch(scope),
                        'Cluster ledger scope identity invalid')
                value['owner_ledger_scope_schema'] = scope_schema
                value['owner_ledger_scope_sha256'] = scope
        if n['adapter']=='systemd-edge':
            value.update(memory_enforcement='CGROUP_V1_AGGREGATE_RAM_PLUS_SWAP_CAP',reservation_semantics='OWNER_FLOCK_AND_FRESH_ADMISSION')
        if n['adapter'] in {'cluster-job','windows-job'}:
            from . import cluster_owner,windows_owner
            adapter=cluster_owner if n['adapter']=='cluster-job' else windows_owner
            _,binding=adapter.prepare_request(n,p,profile,key,decision['memory_bytes'],data,directory,**scope_arg)
            value['native_request_binding']=binding
        output_directory = directory / 'preworker-recovery' / 'attempt-1' if recovery is not None else directory
        def publish_intent(claim=None):
            if claim is not None:
                value['physical_pool_claim'] = claim
            if recovery is not None:
                preworker_recovery(old, directory, request, plan_ticket, permit_raw, permit, commit=True)
            atomic(record, value)

        if 'physical_pool' in n:
            try:
                selected = next(row for row in decision['candidates'] if row['node'] == host)
                growth = pool_growth(n, p, profile, selected['observation'])
                check = launch_pool.admit(n['physical_pool'], growth, publish_intent)
                refusal = check['reason']
            except (OSError, ValueError, TypeError, KeyError) as error:
                if 'physical_pool_claim' in value:
                    raise  # Intent publication began. Preserve it for reconciliation.
                refusal = 'POOL_ADMISSION_UNAVAILABLE: ' + str(error)[:200]
            if refusal:
                if recovery is not None:
                    return {**old, 'recovery_refusal':refusal}
                # No owner submission. A later placement can use another route.
                value.update(status='WAITING', reason=refusal, execution_started=False)
                value['prestart_refusals'] = (refusals+[{'node':host,'reason':refusal,'at':time.time()}])[-16:]
                atomic(record, value)
                return value
        else:
            publish_intent()
        try:
            sent_at = time.time()
            started = time.monotonic()
            if n['adapter'] == 'cluster-job':
                from . import cluster_owner
                result = cluster_owner.execute(n, p, profile, key, decision['memory_bytes'], data, directory,**scope_arg)
            elif n['adapter'] == 'windows-job':
                from . import windows_owner
                result = windows_owner.execute(n, p, profile, key, decision['memory_bytes'], data, directory)
            elif n['adapter']=='systemd-edge':
                from . import edge_owner
                result=edge_owner.execute(n,p,profile,key,decision['memory_bytes'],data,directory)
            else:
                recovery_timeout = recovery['native_timeout_seconds'] if recovery is not None else None
                recovery_deadline = time.monotonic() + recovery_timeout if recovery_timeout is not None else None
                # Inside the existing permit, allow the adapter to collect the worker verdict
                # and the scratch owner to stop its group (10s) and systemd scope (20s).
                shutdown_window = min(30, recovery_timeout / 3) if recovery_timeout is not None else 0
                shutdown_at = recovery_deadline - shutdown_window if recovery_deadline is not None else None
                worker_deadline = shutdown_at - shutdown_window if shutdown_at is not None else None
                argv = command(n, p, profile, key, decision['memory_bytes'],
                               stdin if input_path else None, request['input_sha256'] if input_path else None,
                               recovery_timeout=recovery_timeout, recovery_deadline=worker_deadline)
                # The native scratch runner starts a child with empty stdin. The
                # shim in argv opens and verifies this snapshot itself. Test
                # executors retain the source argument as their assertion seam.
                source_for_executor = None if n['adapter'] == 'scratch' and executor is execute else (stdin if input_path else None)
                if recovery is not None:
                    output_directory.mkdir(mode=0o700, exist_ok=False)
                if recovery is not None and executor is execute:
                    result = executor(argv, profile['cwd'], source_for_executor, output_directory,
                                      recovery_timeout, p['max_output_bytes'], absolute_deadline=recovery_deadline,
                                      shutdown_at=shutdown_at)
                elif n['adapter']=='scratch' and executor is execute:
                    # The local owner counts shared disk use before and after its
                    # timed payload. Two complete 90s attempts in either phase
                    # can outlast a short program. Keep its native --timeout.
                    accounting_seconds=2*2*90
                    value['scratch_accounting_allowance_seconds']=accounting_seconds
                    transport_deadline=time.monotonic()+accounting_seconds+p['timeout_seconds']+30
                    result=executor(argv,profile['cwd'],source_for_executor,output_directory,
                                    p['timeout_seconds'],p['max_output_bytes'],absolute_deadline=transport_deadline)
                else:
                    result = executor(argv, profile['cwd'] if n['adapter'] == 'scratch' else ROOT,
                                      source_for_executor,
                                      output_directory, recovery_timeout or p['timeout_seconds'], p['max_output_bytes'])
            elapsed = time.monotonic() - started
            if recovery is not None:
                require(recovery['prior_elapsed_seconds'] + elapsed <= 1200,
                        'Pre-worker recovery exceeds the original native timeout')
            observed_at = time.time()
            if recovery is not None and result.get('owner_shutdown_requested') and not result.get('transport_error'):
                # A supervisor exit alone cannot settle a time-limited attempt.
                try:
                    confirm_recovery_shutdown(output_directory, key, scratch_project_identity(profile['cwd']),
                                              decision['memory_bytes'], p['max_disk_bytes'], result['returncode'],
                                              sent_at, observed_at)
                except (OSError, ValueError) as error:
                    result.update(transport_error='OWNER_TERMINAL_UNCONFIRMED', reason=str(error)[:200])
            unknown = result['transport_error'] or (n.get('ssh') and result['returncode'] == 255)
            value.update(result, status='UNKNOWN' if unknown else ('SUCCEEDED' if result['returncode'] == 0 else 'FAILED'))
            collection = (result_collection(output_directory, p['max_output_bytes'])
                          if not result.get('admission_refused') else {'status': 'NOT_ATTEMPTED',
                                                                       'reason': 'OWNER_ADMISSION_REFUSED'})
            verification = verify_stdout(collection, expected_stdout_sha256)
            value['lifecycle'] = lifecycle_trace(
                input_elapsed, bool(input_path), request['input_sha256'],
                dispatch={'status': 'UNKNOWN' if unknown else ('ADMISSION_REFUSED' if result.get('admission_refused')
                          else ('SUCCEEDED' if result['returncode'] == 0 else 'FAILED')),
                          'elapsed_seconds': round(elapsed, 6), 'started_at_epoch': sent_at, 'finished_at_epoch': observed_at,
                          'owner': n['adapter']},
                collection=collection, verification=verification, archive_stage=archive_stage)
            if result.get('admission_refused'):
                if recovery is not None:
                    value.update(status='FAILED', reason='RECOVERY_ADMISSION_REFUSED',
                                 execution_started=False, recovery_admission_refusal=result['admission_refused'])
                else:
                    value.update(status='WAITING',reason=result['admission_refused'],execution_started=False)
                    value['prestart_refusals']=(refusals+[{'node':host,'reason':result['admission_refused'],'at':time.time()}])[-16:]
            elif value['status'] == 'SUCCEEDED' and expected_stdout_sha256 is not None and verification['status'] != 'VERIFIED':
                value.update(status='FAILED', verification_failed=True,
                             reason='EXPECTED_STDOUT_SHA256_MISMATCH' if verification['status']=='FAILED'
                             else 'RESULT_COLLECTION_UNCONFIRMED')
            elif (value['status'] == 'SUCCEEDED' and recovery is None and
                  fresh_dispatch_result(n['adapter'], result, sent_at, observed_at, elapsed)):
                value['dispatch_timing'] = {'schema': DISPATCH_TIMING_SCHEMA,
                                            'elapsed_seconds': elapsed, 'observed_at': observed_at,
                                            'route_binding_sha256': execution_binding(c, name, host)}
                if expected_stdout_sha256 is not None:
                    value['verified_timing'] = verified_total_timing(
                        value['lifecycle'], observed_at, value['dispatch_timing']['route_binding_sha256'],
                        expected_stdout_sha256)
        except (OSError, ValueError, subprocess.SubprocessError, KeyboardInterrupt) as e:
            value.update(status='UNKNOWN', reason=str(e)[:500])
            value['lifecycle'] = lifecycle_trace(
                input_elapsed, bool(input_path), request['input_sha256'],
                dispatch={'status': 'UNKNOWN', 'reason': str(e)[:160], 'owner': n['adapter'],
                          'started_at_epoch': sent_at, 'finished_at_epoch': time.time(),
                          'elapsed_seconds': round(time.monotonic() - started, 6)},
                collection={'status': 'NOT_ATTEMPTED', 'reason': 'DISPATCH_UNKNOWN'}, archive_stage=archive_stage)
        value.update(updated_at=time.time(), stdout=str(output_directory / 'stdout'), stderr=str(output_directory / 'stderr'))
        collection = value['lifecycle']['phases']['result_collection']
        value.update({item['name'] + '_sha256': item['sha256'] for item in collection.get('artifacts', [])})
        atomic(record, value)
        settle_pool_claim(record, value)
        return value


def connect(c, name):
    p = c['programs'][name]; require(p['kind'] in {'http', 'tcp'}, 'Use run for batch programs')
    u = urlsplit(p['url']); port = u.port or (443 if u.scheme == 'https' else 80)
    if p['kind'] == 'http':
        r = subprocess.run(['curl', '--silent', '--show-error', '--max-time', '8', '--output', os.devnull,
                            '--write-out', '%{http_code}', p.get('health_url', p['url'])], capture_output=True, timeout=10)
        code = r.stdout.decode(errors='replace')
        ready = r.returncode == 0 and code.isdigit() and 200 <= int(code) < 400
        auth = r.returncode == 0 and code in {'401', '403'}
        detail = {'http_status': code, 'transport_ready': r.returncode == 0 and code != '000'}
    else:
        try:
            with socket.create_connection((u.hostname, port), timeout=5): pass
            ready = True
        except OSError: ready = False
        auth = False
        detail = {'check': 'TCP_CONNECT_ONLY; application login not verified'}
    return {'schema': 'omc-program-connection/1', 'program': name, 'node': p['node'],
            'url': p['url'], 'status': 'READY' if ready else ('AUTH_REQUIRED' if auth else 'UNAVAILABLE'), 'execution_started': False, **detail}


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    registered_argv = []
    if any(x in argv for x in ('register', 'exec')) and '--' in argv:
        split = argv.index('--'); registered_argv = argv[split + 1:]; argv = argv[:split]
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--catalog', type=Path, default=DEFAULT)
    sub = ap.add_subparsers(dest='action', required=True)
    for name in ('list', 'graph', 'check', 'pool-status'):
        cmd = sub.add_parser(name)
        if name == 'graph': cmd.add_argument('--run', help='Inspect the exact private binding of a direct invocation')
    bound = sub.add_parser('bound-writes', help='Require a kernel-limited temporary workspace or a native stdio-only payload')
    bound.add_argument('name', nargs='+', help='Existing batch program')
    bound.add_argument('--max-write-inodes', type=int)
    bound.add_argument('--apply', action='store_true')
    margin = sub.add_parser('pool-margin',help='Reserve unaccounted writer growth during the recovery response interval')
    margin.add_argument('--pool-uuid', required=True)
    margin.add_argument('--unmanaged-bytes', required=True, type=int)
    margin.add_argument('--window-seconds', required=True, type=int)
    margin.add_argument('--response-seconds', required=True, type=int)
    margin.add_argument('--source', required=True)
    margin.add_argument('--apply', action='store_true')
    secondary=sub.add_parser('pool-journal-owner',help='Observe an enrolled journal spill owner without duplicating its timer')
    secondary.add_argument('--pool-uuid',required=True)
    secondary.add_argument('--policy',required=True,type=Path)
    secondary.add_argument('--apply',action='store_true')
    register_pool = sub.add_parser('pool-register', aliases=['pool-observe'], help='Bind installed writers on one physical pool to the same capacity ledger')
    register_pool.add_argument('--node', action='append', required=True)
    register_pool.add_argument('--pool-uuid', required=True)
    register_pool.add_argument('--observation', required=True)
    register_pool.add_argument('--archive-watch-policy', help='Existing HOH archive watcher for an observation-only pool')
    register_pool.add_argument('--ledger-directory', required=True)
    register_pool.add_argument('--data-ceiling-percent', type=float, required=True)
    register_pool.add_argument('--metadata-ceiling-percent', type=float, required=True)
    register_pool.add_argument('--max-age-seconds', type=int, default=120)
    reg = sub.add_parser('register', help='Register an installed program profile; no program or source copying')
    reg.add_argument('name'); reg.add_argument('--node', required=True); reg.add_argument('--cwd', required=True)
    reg.add_argument('--memory', type=size, default=GIB); reg.add_argument('--timeout', type=int, default=120)
    reg.add_argument('--disk', type=size, default=32*1024**2)
    reg.add_argument('--storage-profile')
    reg.add_argument('--scratch-tmpfs-bytes', type=size,
                     help='Private scratch tmpfs in bytes, up to 64 MiB within the registered storage budget.')
    reg.add_argument('--stdin', choices=['none', 'workload-data'], default='none')
    reg.add_argument('--source-ref', required=True)
    direct = sub.add_parser('exec', help='Submit a command without prior registration; reuse exact installed owner profiles')
    direct.add_argument('--cwd', default=os.getcwd())
    direct.add_argument('--memory', type=size, default=4*GIB)
    direct.add_argument('--timeout', type=int, default=7200)
    direct.add_argument('--disk', type=size, default=8*GIB)
    direct.add_argument('--max-write-inodes', type=int,
                        help='Require kernel-limited temporary writes or a native stdio-only task')
    direct.add_argument('--output-limit', type=size, default=8*1024**2)
    direct.add_argument('--replica', action='append', default=[], metavar='NODE=CWD')
    direct.add_argument('--on'); direct.add_argument('--prefer', default='auto')
    direct.add_argument('--input', type=Path); direct.add_argument('--id')
    direct.add_argument('--wait-seconds', type=int, default=0)
    direct.add_argument('--dry-run', action='store_true')
    direct.add_argument('--json', action='store_true', help='Return execution metadata instead of program stdout')
    for name in ('plan', 'run'):
        cmd = sub.add_parser(name); cmd.add_argument('name'); cmd.add_argument('--memory', type=size)
        cmd.add_argument('--on'); cmd.add_argument('--prefer', default='auto')
        cmd.add_argument('--input', type=Path)
        if name == 'plan':
            cmd.add_argument('--scratch-timing-run', action='append', default=[], metavar='RUN_ID',
                             help='Forecast external phases from settled runs of the fixed dev-01 scratch program')
            cmd.add_argument('--chu-timing-run', action='append', default=[], metavar='RUN_ID',
                             help='Read two receipt-bound CHU stage samples for the registered DGX CHU profile')
        cmd.add_argument('--timing-run', action='append', default=[], metavar='RUN_ID',
                         help='Compare eligible routes using recent successful runs of this exact input (repeatable)')
        cmd.add_argument('--expected-stdout-sha256', metavar='SHA256',
                         help='Verify stdout and use only fully verified timing samples')
        if name == 'run':
            cmd.add_argument('--id', default=None)
            cmd.add_argument('--wait-seconds', type=int, default=0)
            cmd.add_argument('--from-plan', type=Path, metavar='FILE',
                             help='Use the run ticket from a saved READY launch plan')
            cmd.add_argument('--recover-admission', action='store_true',
                             help='Repair signed interpreter and verified cache pressure before a new targeted HOH acceptance')
            cmd.add_argument('--recover-preworker', action='store_true',
                             help='Use the exact owner-ledger permit to retry one pre-worker scratch refusal')
    compare = sub.add_parser('compare-plan', help='Observe eligible independent physical hosts for one registered program')
    compare.add_argument('name')
    compare.add_argument('--memory', type=size)
    rollout = sub.add_parser('parallel-rollout-plan',
                             help='Read-only D02 old/new runner fixture preparation on one native owner ledger')
    rollout.add_argument('name', help='Registered new-runner program')
    rollout.add_argument('--old-id', required=True, help='Existing old-runner START_INTENT or UNKNOWN run')
    rollout.add_argument('--new-id', help='Unused ID reserved for the later isolated fixture')
    rollout.add_argument('--memory', type=size)
    sub.add_parser('feedback-plan', help='Plan the fixed HOH feedback workload using verified route timings')
    feedback = sub.add_parser('verify-feedback', help='Recheck a saved HOH feedback browser run and its collected files')
    sub.add_parser('catalog-snapshot', help='Capture or re-read the selected validated catalog beside launch state')
    feedback.add_argument('id', help='Existing OMC launch run ID')
    feedback.add_argument('--artifacts', type=Path, required=True, help='HOH directory containing the collected result.json and artifacts')
    sub.add_parser('show').add_argument('id')
    sub.add_parser('reconcile', help='Read a Windows owner result without submitting again').add_argument('id')
    sub.add_parser('cancel', help='Request cancellation of the exact Windows owner run').add_argument('id')
    sub.add_parser('retire', help='Release a confirmed edge systemd unit; preserve its files and local result').add_argument('id')
    refresh = sub.add_parser('refresh-retained', help='Ask one enrolled cluster owner to measure its retained storage')
    refresh.add_argument('--node', required=True)
    census = sub.add_parser('retained-census', help='Measure once, or read back the same approved WSL census')
    census.add_argument('--node', required=True, choices=['windows-metahumo-wsl'])
    census.add_argument('--approval-id', required=True)
    census.add_argument('--show', action='store_true', help='Read the recorded result without starting a scan')
    maintenance = sub.add_parser('maintain', help='Reclaim verified successful CI scratch on an enabled cluster owner; preserve run evidence')
    maintenance.add_argument('--node', required=True)
    maintenance.add_argument('--compact-archive', help='Losslessly compress one settled CI input by its original SHA-256; keep run evidence')
    maintenance.add_argument('--repair-empty-stage', help='Inspect and retire only an old, unreferenced zero-byte incomplete transfer')
    sub.add_parser('connect').add_argument('name')
    a = ap.parse_args(argv)
    try:
        state = a.catalog.parent / 'runs'
        if a.action == 'verify-feedback':
            # Historical evidence belongs to the original run, even after a catalog rotation.
            from .feedback_evidence import audit
            value = audit(run_directory(state, a.id, create=False), a.artifacts)
            print(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False))
            return 0
        c = validate(load(a.catalog))
        if a.action == 'exec':
            original = copy.deepcopy(c)
            c, a.name = prepare_invocation(c, registered_argv, a.cwd, memory=a.memory, timeout=a.timeout,
                disk=a.disk, output=a.output_limit, input_present=bool(a.input), replicas=a.replica,
                max_write_inodes=a.max_write_inodes)
            if a.replica and not a.dry_run:
                # An explicitly declared installed replica becomes reusable by
                # the same exact invocation. Keep one existing binding catalog.
                with a.catalog.with_suffix('.lock').open('a') as lock:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    require(load(a.catalog) == original, 'Catalog changed during replica discovery')
                    persisted = copy.deepcopy(original)
                    entry = persisted['programs'].setdefault(a.name, copy.deepcopy(c['programs'][a.name]))
                    entry['profiles'] = copy.deepcopy(c['programs'][a.name]['profiles'])
                    validate(persisted); atomic(a.catalog, persisted)
            if a.dry_run:
                value = plan(c, a.name, a.memory, a.on, a.prefer)
                print(json.dumps(value, ensure_ascii=False, indent=2))
                return 0 if value['status'] == 'READY' else 2
        if a.action == 'register':
            token(a.name); require(a.node in c['nodes'], 'Unknown node')
            argv = registered_argv
            require(argv, 'Registered argv required after --')
            n = c['nodes'][a.node]; require(n['adapter'] != 'connect-only', 'No launch owner')
            if n['adapter'] == 'windows-job':
                from . import windows_owner
                windows_owner.absolute(argv[0]); windows_owner.absolute(a.cwd)
            else: absolute(argv[0]); absolute(a.cwd)
            executable = pin(n, argv, a.cwd)
            with a.catalog.with_suffix('.lock').open('a') as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                c = validate(load(a.catalog))
                require(c['nodes'][a.node] == n, 'Node registration changed during executable check')
                p = c['programs'].setdefault(a.name, {'kind': 'batch', 'memory_bytes': a.memory,
                    'timeout_seconds': a.timeout, 'max_output_bytes': 1024**2, 'max_disk_bytes': a.disk,
                    'stdin': a.stdin, 'source_ref': a.source_ref, 'write_policy':'BOUNDED_TEMPORARY', 'profiles': {}})
                require(p['kind'] == 'batch' and p['stdin'] == a.stdin and p['memory_bytes'] == a.memory
                        and p['timeout_seconds'] == a.timeout and p['max_disk_bytes'] == a.disk,
                        'Existing program contract differs')
                if a.storage_profile is not None:
                    require(n['adapter'] == 'scratch', 'Storage profile requires local scratch owner')
                    token(a.storage_profile)
                if a.scratch_tmpfs_bytes is not None:
                    require(n['adapter'] == 'scratch', 'Scratch tmpfs requires local scratch owner')
                    require(type(a.scratch_tmpfs_bytes) is int and 0 < a.scratch_tmpfs_bytes <= SCRATCH_TMPFS_MAX_BYTES,
                            'Scratch tmpfs must be positive and at most 64 MiB')
                    require(a.disk > a.scratch_tmpfs_bytes, 'Scratch tmpfs leaves no native disk budget')
                    require(a.scratch_tmpfs_bytes <= a.memory, 'Scratch tmpfs exceeds registered workload RAM')
                c['schema']='omc-program-catalog/2'
                p['profiles'][a.node] = {'argv': argv, 'cwd': a.cwd, 'executable_sha256': executable,
                                          'require_write_budget': True,
                                          **({'storage_profile': a.storage_profile} if a.storage_profile else {}),
                                          **({'scratch_tmpfs_bytes': a.scratch_tmpfs_bytes}
                                             if a.scratch_tmpfs_bytes is not None else {})}
                validate(c); atomic(a.catalog, c)
            value = {'status': 'REGISTERED', 'program': a.name, 'node': a.node}
        elif a.action == 'graph':
            path = state/token(a.run)/'invocation.json' if a.run else a.catalog
            value = graph(validate(load(path)), path)
        elif a.action in ('pool-register','pool-observe'):
            observing = a.action == 'pool-observe'
            field = 'observed_pool' if observing else 'physical_pool'
            require(observing or not a.archive_watch_policy,'Archive observer requires pool-observe')
            pool = {key:getattr(a,key) for key in ('pool_uuid','observation','ledger_directory','data_ceiling_percent',
                                                   'metadata_ceiling_percent','max_age_seconds')}
            with a.catalog.with_suffix('.lock').open('a') as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                updated = validate(load(a.catalog))
                for name in a.node:
                    require(name in updated['nodes'] and (updated['nodes'][name]['adapter']=='connect-only') == observing,
                            'Node role differs from pool registration')
                    n = updated['nodes'][name]
                    require(n.get(field,pool) == pool, 'Existing physical pool registration differs')
                    n[field] = pool
                    if a.archive_watch_policy:
                        launch_pool.archive_observation(pool,a.archive_watch_policy)
                        n['archive_watch_policy']=a.archive_watch_policy
                validate(updated)
                launch_pool.initialize(pool)
                launch_pool.preview(pool, 1)  # Accept a full pool, never a stale or foreign sample.
                atomic(a.catalog, updated)
            value = {'status':'REGISTERED','pool_uuid':pool['pool_uuid'],'nodes':a.node}
        elif a.action in ('pool-margin','pool-journal-owner'):
            pools=[n.get('physical_pool') or n.get('observed_pool') for n in c['nodes'].values()]
            pool=next((p for p in pools if p and p['pool_uuid']==a.pool_uuid),None)
            require(pool is not None,'Unregistered physical pool')
            if a.action=='pool-journal-owner':
                value=launch_pool.register_journal_owner(pool,a.policy,a.apply)
            else:
                value=launch_pool.set_background(pool,{'unmanaged_bytes':a.unmanaged_bytes,'window_seconds':a.window_seconds,
                                                       'response_seconds':a.response_seconds,'source':a.source},a.apply)
        elif a.action == 'bound-writes':
            with a.catalog.with_suffix('.lock').open('a') as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                c = validate(load(a.catalog))
                c['schema']='omc-program-catalog/2'
                for name in a.name:
                    require(name in c['programs'] and c['programs'][name]['kind'] == 'batch', 'Expected a registered batch program')
                    program = c['programs'][name]
                    program['write_policy'] = 'BOUNDED_TEMPORARY'
                    if a.max_write_inodes is not None:
                        program['max_write_inodes'] = a.max_write_inodes
                validate(c)
                if a.apply:
                    atomic(a.catalog, c)
                value = {'status':'APPLIED' if a.apply else 'PREVIEW','programs':a.name,'catalog_sha256':digest(c)}
        elif a.action == 'pool-status': value = launch_pool.status(c)
        elif a.action == 'check': value = {'status': 'VALID', 'programs': len(c['programs']), 'nodes': len(c['nodes']), 'catalog_sha256': digest(c)}
        elif a.action == 'catalog-snapshot':
            snapshot = capture_catalog_snapshot(state.parent, c)
            value = {**snapshot, 'path': str(snapshot['path'])}
        elif a.action == 'list':
            value = {name: {'kind': p['kind'], 'nodes': list(p['profiles']) if p['kind'] == 'batch' else [p['node']]} for name, p in c['programs'].items()}
        elif a.action == 'plan':
            value = plan_with_timing(c, a.name, state, a.timing_run, a.input, a.memory, a.on, a.prefer,
                                     expected_stdout_sha256=a.expected_stdout_sha256, scratch_timing_runs=a.scratch_timing_run,
                                     chu_timing_runs=a.chu_timing_run)
        elif a.action == 'compare-plan':
            from .comparison_routes import comparison_routes
            value = comparison_routes(c, a.name, memory=a.memory)
        elif a.action == 'parallel-rollout-plan':
            old_directory = run_directory(state, a.old_id, create=False)
            old = saved_run_record(old_directory)
            if a.new_id is not None:
                token(a.new_id)
                require(not (state / a.new_id).exists(), 'New rollout run ID already exists')
            value = parallel_rollout_plan(c, old, a.name, a.new_id, a.memory)
        elif a.action == 'feedback-plan':
            from .mobility_compare import plan_from_round_two
            value = plan_from_round_two(c, run_root=state)
        elif a.action == 'show': value = load(run_directory(state,a.id,create=False) / 'run.json')
        elif a.action == 'refresh-retained':
            from . import cluster_owner
            require(a.node in c['nodes'] and c['nodes'][a.node]['adapter']=='cluster-job','Installed cluster owner required')
            value = cluster_owner.refresh_retained(c['nodes'][a.node],
                registration=cluster_owner.observer_registration(a.catalog.parent, a.node))
        elif a.action == 'retained-census':
            from . import cluster_owner
            value = cluster_owner.retained_census(c['nodes'][a.node], cluster_owner.census_registration(a.catalog.parent, a.node),
                                                 a.approval_id, show=a.show)
        elif a.action == 'maintain':
            from . import cluster_owner
            require(a.node in c['nodes'] and c['nodes'][a.node]['adapter']=='cluster-job','Installed cluster owner required')
            require(not (a.compact_archive and a.repair_empty_stage),'Choose one maintenance operation')
            action='compact' if a.compact_archive else ('repair-empty-stage' if a.repair_empty_stage else 'maintain')
            value=cluster_owner.query(c['nodes'][a.node],action,archive_sha256=a.compact_archive or a.repair_empty_stage)
        elif a.action in {'reconcile', 'cancel', 'retire'}:
            from . import windows_owner
            directory=run_directory(state,a.id,create=False); record=directory/'run.json'; value=load(record)
            require(value.get('execution_owner') in {'windows-job','cluster-job','systemd-edge'},'Use the selected native owner for this run')
            n=original_node(c,value)
            if n['adapter']=='cluster-job':
                from . import cluster_owner
                require(a.action!='retire','Cluster receipts and inputs are retained')
                if a.action=='cancel': value=cluster_owner.cancel(n,value)
                else:
                    with run_lock(directory/'.lock'):
                        value=load(record)
                        require(value.get('run_id')==a.id and original_node(c,value)==n,
                                'Original cluster run changed before reconciliation')
                        value=cluster_owner.reconcile(n,value,directory);save_reconciled(record,value)
            elif n['adapter']=='systemd-edge':
                from . import edge_owner
                if a.action=='cancel':
                    current=edge_owner.read_result(n,a.id)
                    require(current['properties']['Description'].endswith(value['request']['input_sha256']),'Edge request mismatch')
                    value=edge_owner.cancel(n,a.id)
                else:
                    with run_lock(directory/'.lock'):
                        if a.action=='retire':
                            require(value['status'] in {'SUCCEEDED','FAILED'} and value.get('owner_receipt',{}).get('termination_confirmed'),
                                    'Confirm the existing result before retiring its unit')
                            current=edge_owner.read_result(n,a.id)
                            require(current['properties']['InvocationID']==value['owner_receipt']['properties']['InvocationID'],'Edge invocation changed')
                            value['owner_receipt']={**value['owner_receipt'],**edge_owner.retire(n,a.id)}
                        else:value=edge_owner.reconcile(n,value,directory)
                        if a.action=='retire':atomic(record,value)
                        else:save_reconciled(record,value)
            elif a.action=='cancel':
                old=next(r for r in value['plan']['candidates'] if r['node']==value['node'])['observation']['owner_identity']
                windows_owner.validate_identity(n,old)
                value=windows_owner.query(n,'cancel',a.id)
            elif a.action=='reconcile':
                with run_lock(directory/'.lock'):
                    value=windows_owner.reconcile(n,value,directory);save_reconciled(record,value)
            else:raise ValueError('Retire applies to edge systemd units')
        elif a.action == 'connect': value = connect(c, a.name)
        else:
            require(0 <= a.wait_seconds <= 3600, 'Wait bound is 0..3600 seconds')
            saved_plan = getattr(a, 'from_plan', None)
            ticket = load_plan_ticket(saved_plan) if saved_plan is not None else None
            key = a.id or uuid.uuid4().hex
            print('OMC run: ' + key, file=sys.stderr, flush=True)
            preflight=None
            if a.action=='run' and a.name=='hoh-ci-acceptance':
                from . import acceptance_recovery
                existing=(state/token(key)).exists()
                explicit=getattr(a, 'recover_admission', False)
                automatic=(a.input is not None and acceptance_recovery.enrolled(
                    a.catalog,a.name,a.on,existing,ticket is not None) and
                    acceptance_recovery.candidate(c,a.memory,a.prefer,a.on))
                if explicit or automatic:
                    require(a.input is not None, 'Staged input required for owner recovery')
                    preflight={'trigger':'EXPLICIT' if explicit else 'AUTOMATIC_ENROLLMENT'}
                    c=acceptance_recovery.prepare(a.catalog,name=a.name,on=a.on or 'inspect-eval-01',
                                                  input_path=a.input,existing=existing,pinned=ticket is not None,evidence=preflight)
            elif getattr(a,'recover_admission',False):
                raise ValueError('Recovery requires the registered HOH acceptance program')
            if a.action == 'exec':
                # This immutable request binding is the source consumed by run/show
                # and graph inspection. It is private, bounded, and never published.
                directory = run_directory(state,key)
                binding = directory/'invocation.json'
                state_capacity(state, len(json.dumps(c).encode()) + 65536)
                with run_lock(directory/'.prepare.lock'):
                    if binding.exists(): require(load(binding) == c, 'Run ID binds a different invocation')
                    else: atomic(binding, c); binding.chmod(0o600)
            deadline = time.monotonic() + a.wait_seconds
            while True:
                value = run(c, a.name, state, key, a.input, a.memory, a.on, a.prefer,
                            timing_runs=getattr(a, 'timing_run', ()),
                            expected_stdout_sha256=getattr(a, 'expected_stdout_sha256', None),
                            **({'admission_preflight':preflight} if preflight is not None else {}),
                            **({'plan_ticket': ticket} if ticket is not None else {}),
                            **({'recover_preworker': True} if getattr(a, 'recover_preworker', False) else {}))
                if value['status'] != 'WAITING' or time.monotonic() + 30 > deadline: break
                time.sleep(30)
                if a.action != 'exec': c = validate(load(a.catalog))
            if a.action == 'exec' and not a.json:
                if value.get('stdout') and Path(value['stdout']).is_file():
                    with open(value['stdout'], 'rb') as stream: shutil.copyfileobj(stream, sys.stdout.buffer)
                print(json.dumps({'run_id': key, 'status': value['status'], 'node': value.get('node'),
                                  'record': str(state/key/'run.json')}), file=sys.stderr)
                if value['status'] in {'FAILED', 'UNKNOWN', 'WAITING', 'START_INTENT'}:
                    print(json.dumps(value.get('plan', {})), file=sys.stderr)
                    if value.get('stderr') and Path(value['stderr']).is_file():
                        with open(value['stderr'], 'rb') as stream:
                            stream.seek(max(0, os.fstat(stream.fileno()).st_size-8192))
                            print(stream.read().decode(errors='replace'), file=sys.stderr)
                return 0 if value['status'] == 'SUCCEEDED' else 2
        print(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False))
        return 0 if value.get('status', 'OK') not in {'WAITING', 'FAILED', 'UNKNOWN', 'START_INTENT', 'UNAVAILABLE', 'INCOMPLETE', 'AUTH_REQUIRED', 'INSUFFICIENT_PHYSICAL_ROUTES'} else 2
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as e:
        print(json.dumps({'status': 'REJECTED', 'reason': str(e)}, ensure_ascii=False)); return 2


if __name__ == '__main__':
    raise SystemExit(main())
