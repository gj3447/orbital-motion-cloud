#!/usr/bin/env python3
"""OMC: observe hardware, plan bounded copies, verify and rebind stable resources.

The owner supplies a private host registry and an existing USL resource graph.
AI requests select resources; they cannot supply commands, roots or new pins.
Transfers use THE GREAT FLOW's existing shared_storage CLI. Original files are
retained. Large mutable directories remain with their owner migration worker.
"""
import argparse
import copy
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import socket
import stat
import subprocess
import sys
import tempfile
import time
import uuid
from contextlib import contextmanager

ROOT = Path(__file__).resolve().parents[1]
JSON_LIMIT = 2 * 1024 * 1024
FILE_LIMIT = 64 * 1024 * 1024
BATCH_LIMIT = 256 * 1024 * 1024
MANAGED_THRESHOLD = 100 * 1024**2
SAFE_CLASSES = {'closed_artifact', 'research_snapshot', 'memory_snapshot'}
DIGEST = re.compile(r'sha256:[a-f0-9]{64}')


class Refused(ValueError):
    pass


def require(ok, message):
    if not ok:
        raise Refused(message)


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode()


def digest(value):
    return 'sha256:' + hashlib.sha256(canonical(value)).hexdigest()


def implementation_digest():
    return 'sha256:' + hashlib.sha256(Path(__file__).read_bytes()).hexdigest()


def load(path):
    p = Path(path)
    require(p.is_file() and not p.is_symlink() and p.stat().st_size <= JSON_LIMIT,
            'JSON must be a bounded regular non-symlink file: ' + str(p))
    return json.loads(p.read_bytes())


def atomic(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temporary = path.with_name('.' + path.name + '.' + uuid.uuid4().hex)
    try:
        with temporary.open('xb') as stream:
            os.chmod(temporary, 0o600)
            stream.write(canonical(value) + b'\n')
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    finally:
        temporary.unlink(missing_ok=True)


def relative(value):
    require(isinstance(value, str) and value and '\\' not in value and
            not value.startswith('/') and all(x not in ('', '.', '..') for x in value.split('/')),
            'Invalid relative path')
    return value


def safe_path(root, path):
    root = Path(root)
    require(root.is_absolute() and root.resolve() == root and root.is_dir(), 'Invalid workspace root')
    target = root / relative(path)
    require(target.resolve().is_relative_to(root), 'Workspace escape')
    for item in [target, *target.parents]:
        require(not item.is_symlink(), 'Symlink in selected path')
        if item == root:
            break
    return target


def pin(path, limit=FILE_LIMIT):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        before = os.fstat(fd)
        require(stat.S_ISREG(before.st_mode) and before.st_size <= limit, 'Not a bounded regular file')
        h, total = hashlib.sha256(), 0
        while True:
            block = os.read(fd, 1024 * 1024)
            if not block:
                break
            total += len(block)
            require(total <= limit, 'File grew beyond budget')
            h.update(block)
        after = os.fstat(fd)
        fields = ('st_dev', 'st_ino', 'st_size', 'st_mtime_ns', 'st_ctime_ns')
        require(all(getattr(before, k) == getattr(after, k) for k in fields), 'File changed during read')
        require(os.stat(path, follow_symlinks=False).st_ino == after.st_ino, 'Path changed during read')
        return {'bytes': total, 'sha256': h.hexdigest()}
    finally:
        os.close(fd)


def command(argv, cwd=None, timeout=30):
    # argv is built by this module, never taken from a graph or AI request.
    env = {k: v for k, v in os.environ.items() if k != 'METAHUMOTONIC_SHARED_ROOT'}
    env['TSX_DISABLE_CACHE'] = '1'
    result = subprocess.run(argv, cwd=cwd, env=env, capture_output=True, timeout=timeout)
    require(len(result.stdout) <= JSON_LIMIT and len(result.stderr) <= JSON_LIMIT, 'CLI output budget exceeded')
    require(result.returncode == 0, 'CLI failed: ' + result.stderr.decode(errors='replace')[:1000])
    return json.loads(result.stdout)


def host_config(path):
    host = load(path)
    require(host.get('schema') == 'omc-placement-host/1', 'Unknown host schema')
    require(host['host_uid'] == 'host:dev-01', 'This live adapter is scoped to dev-01')
    require(set(host['volumes']) == {'bulk20', 'backup4'}, 'Expected separately identified storage tiers')
    require(len({v['source'] for v in host['volumes'].values()}) == 2, 'Aliased storage pools')
    require(host['volumes']['bulk20']['root'] == '/mnt/development/METAHUMOTONIC_SHARED', 'Unexpected owner store')
    require(host['volumes']['bulk20']['source'] == '192.168.0.25:/srv/expansion20tb/pool/Development', 'Wrong 20TB export')
    require(host['volumes']['backup4']['mount'] == '/mnt/bulk' and
            host['volumes']['backup4']['source'] == '192.168.0.25:/srv/dgx4tb/nas/hswm', 'Wrong 4TB export')
    backup = host['volumes']['backup4']
    require(backup['transport'] == 'owner_ssh' and backup['provider_host'] == 'data-01' and
            backup['provider_mount'] == '/srv/dgx4tb' and
            backup['provider_root'] == '/srv/dgx4tb/nas/hswm/omc-replicas' and
            backup['provider_uuid'] == '57bc2272-c87a-48f9-bc8a-fb6c4d8b1148' and
            backup['root'] == '/mnt/bulk/omc-replicas', 'Unregistered backup transport/provider')
    for alias, volume in host['volumes'].items():
        require(Path(volume['root']).is_relative_to(volume['mount']), 'Store root outside declared mount')
        require(volume['reserve_bytes'] >= 100 * 1024**3, 'Storage reserve below 100 GiB')
    require(1 <= host['ttl_seconds'] <= 300, 'Observation TTL outside supported range')
    require(host['memory_reserve_bytes'] >= 128 * 1024**2, 'Memory reserve too small')
    require(host['root_reserve_bytes'] >= 8 * 1024**3, 'Root reserve too small')
    require(0 < len(host['assets']) <= 64, 'Asset limit exceeded')
    require(len({a['resource'] for a in host['assets']}) == len(host['assets']), 'Duplicate asset ID')
    require(len({a['representation'] for a in host['assets']}) == len(host['assets']), 'Duplicate representation ID')
    for asset in host['assets']:
        require(asset['workspace'] in host['workspaces'], 'Unregistered source workspace')
        relative(asset['path'])
        require(type(asset['bytes']) is int and 0 <= asset['bytes'] <= FILE_LIMIT, 'Asset exceeds file budget')
        require(re.fullmatch('[a-f0-9]{64}', asset['sha256']) is not None, 'Missing owner content pin')
        require(re.fullmatch('[A-Za-z_][A-Za-z0-9_.-]*', asset['representation']) is not None, 'Invalid representation ID')
    for item in host['tool_pins']:
        require(pin(item['path'], JSON_LIMIT)['sha256'] == item['sha256'], 'Owner CLI changed; refresh reviewed registration')
    required_tools = required_tool_paths(host)
    require(required_tools <= {x['path'] for x in host['tool_pins']}, 'Missing invoked CLI source pins')
    for key in ('state_dir', 'usl_repository', 'owner_repository'):
        require(Path(host[key]).is_absolute() and Path(host[key]).resolve() == Path(host[key]), 'Invalid registered local root')
    control_plane_assets(host, path)
    return host


def control_plane_assets(host, registry_path):
    """Reject direct and hard-link aliases of files that keep placement runnable."""
    # A registered closed artifact may be stored beside an owner checkout, but it
    # must never be one of the files which keeps this placement control plane
    # executable or recoverable.  In particular, rebinding a planner, transport,
    # registry, state record, or USL implementation would create a bootstrap loop.
    control = {Path(registry_path).resolve(), Path(host['state_dir']) / 'state.json', Path(__file__).resolve()}
    control |= {Path(item['path']).resolve() for item in host['tool_pins']}
    identities = set()
    for item in control:
        try:
            entry = os.stat(item, follow_symlinks=False)
        except FileNotFoundError:
            continue
        if stat.S_ISREG(entry.st_mode):
            identities.add((entry.st_dev, entry.st_ino))
    state_root = Path(host['state_dir']).resolve()
    for asset in host['assets']:
        source = safe_path(host['workspaces'][asset['workspace']], asset['path'])
        entry = os.stat(source, follow_symlinks=False)
        same_control_file = stat.S_ISREG(entry.st_mode) and (entry.st_dev, entry.st_ino) in identities
        require(source.resolve() not in control and not source.resolve().is_relative_to(state_root) and not same_control_file,
                'Registered asset overlaps placement control plane')


def required_tool_paths(host):
    """Every invoked or publishing source must have an owner registration pin."""
    required = {str(Path(host['owner_repository']) / 'scripts' / name) for name in ('shared_storage.py', 'fleet.py')}
    required |= {str(Path(host['usl_repository']) / 'src' / name) for name in ('cli.ts', 'resource-bindings.ts')}
    required.add(str(Path(__file__).resolve()))
    return required


def mount(host, alias):
    v = host['volumes'][alias]
    result = command(['findmnt', '-J', '-T', v['mount'], '-o', 'TARGET,SOURCE,FSTYPE,OPTIONS'])
    rows = result.get('filesystems', [])
    require(len(rows) == 1, 'Missing mount')
    row = rows[0]
    options = set(row['options'].split(','))
    require(row['target'] == v['mount'] and row['source'] == v['source'] and
            row['fstype'] == 'nfs4' and 'rw' in options, 'Unexpected mount identity/options')
    if alias == 'bulk20':
        require('hard' in options, 'Primary store requires the existing hard NFS mount')
    else:
        provider = command([sys.executable, str(Path(host['owner_repository']) / 'scripts/fleet.py'),
                            'exec', v['provider_host'], '--', 'findmnt', '-J', '-T', v['provider_mount'],
                            '-o', 'TARGET,FSTYPE,UUID'])['filesystems'][0]
        require(provider['target'] == v['provider_mount'] and provider['fstype'] == 'ext4' and
                provider['uuid'] == v['provider_uuid'], 'Backup provider identity mismatch')
    s = os.statvfs(v['mount'])
    return {'uid': v['uid'], 'source': row['source'], 'available_bytes': s.f_bavail * s.f_frsize,
            'available_inodes': s.f_favail, 'verified': True,
            'write_transport': 'owner_ssh_provider_local' if alias == 'backup4' else 'owner_cli_hard_nfs',
            'client_nfs_options': row['options']}


def memory():
    values = {}
    for line in Path('/proc/meminfo').read_text().splitlines():
        key, value = line.split(':', 1)
        if key in ('MemTotal', 'MemAvailable', 'SwapTotal', 'SwapFree'):
            values[key] = int(value.split()[0]) * 1024
    cgroup = Path('/sys/fs/cgroup')
    entries = Path('/proc/self/cgroup').read_text().splitlines()
    own = next((x[3:] for x in entries if x.startswith('0::')), None)
    rows = []
    if own is not None:
        leaf = cgroup / own.lstrip('/')
        for directory in [leaf, *leaf.parents]:
            if not directory.is_relative_to(cgroup):
                break
            if (directory / 'memory.max').exists():
                limit = (directory / 'memory.max').read_text().strip()
                current = int((directory / 'memory.current').read_text())
                # A delegated cgroup can expose memory without enabling the CPU
                # controller. Missing CPU telemetry must not erase known memory
                # limits; preserve it as unknown instead of assuming unlimited.
                try:
                    cpu_max = (directory / 'cpu.max').read_text().strip()
                except FileNotFoundError:
                    cpu_max = None
                rows.append({'path': str(directory), 'max_bytes': None if limit == 'max' else int(limit),
                             'current_bytes': current,
                             'cpu_max': cpu_max})
    headrooms = [values['MemAvailable']] + [max(0, r['max_bytes'] - r['current_bytes']) for r in rows if r['max_bytes'] is not None]
    return {'os_visible': values, 'visible_cgroups': rows, 'available_bound_bytes': min(headrooms),
            'outside_namespace_constraints': 'UNKNOWN', 'basis': 'OS_VISIBLE_AND_VISIBLE_LIMITS_ONLY'}


def observe(host):
    guard = command(['storage-guard', 'status'])
    return {'schema': 'omc-hardware-observation/1', 'observed_at_epoch': time.time(),
            'host_uid': host['host_uid'], 'boot_id': Path('/proc/sys/kernel/random/boot_id').read_text().strip(),
            'config_digest': digest(host), 'memory': memory(), 'cpu': {'logical_count': os.cpu_count(), 'load_average': list(os.getloadavg())},
            'root_available_bytes': guard['root']['available_bytes'], 'guard': guard,
            'volumes': {alias: mount(host, alias) for alias in host['volumes']},
            'hardware_allocation_authorized': False}


def semantic(graph):
    """Only resource locators may vary. Everything else, including order, is pinned."""
    result = copy.deepcopy(graph)
    for resource in result['resources']:
        resource.pop('locator', None)
    return digest(result)


def object_key(asset):
    suffix = hashlib.sha256(asset['resource'].encode()).hexdigest()[:20]
    return 'omc/objects/' + asset['sha256'] + '/' + suffix


def current_placement(host, state):
    """Return the committed OMC->USL locator input; this never invokes USL.

    The caller may keep this local because workspace/path values are owner
    mappings.  ``contentDigest``/``contentBytes`` are registered metadata only:
    this export does not read content or prove bytes current.  ``CURRENT`` names
    committed placement state, not a fresh content observation.  Its hashes make
    a consumer pin the registry and current state without treating a binding as
    an access grant.
    """
    require(state.get('schema') == 'omc-placement-state/1', 'Unknown placement state')
    generation = state.get('generation')
    require(type(generation) is int and generation >= 0, 'Invalid placement generation')
    graph, bindings = state.get('graph'), state.get('bindings')
    require(isinstance(graph, dict) and graph.get('schema') == 'usl-resource-graph/v1', 'Native USL graph required')
    require(isinstance(bindings, dict) and bindings.get('schema') == 'usl-resource-bindings/v1', 'Native USL bindings required')
    require(state.get('semantic_digest') == semantic(graph) and DIGEST.fullmatch(state['semantic_digest']) is not None,
            'Placement semantic digest mismatch')
    graph_resources = graph.get('resources')
    require(isinstance(graph_resources, list) and all(isinstance(row, dict) and isinstance(row.get('id'), str) for row in graph_resources),
            'Invalid native graph resources')
    graph_ids = [row['id'] for row in graph_resources]
    require(len(graph_ids) == len(set(graph_ids)), 'Duplicate native graph resource')
    assets = {row['resource']: row for row in host['assets']}
    rows = bindings.get('resources')
    require(isinstance(rows, list) and len(rows) == len(assets), 'Incomplete current bindings')
    current = []
    for binding in rows:
        require(isinstance(binding, dict) and set(binding) == {'id', 'representations'}, 'Invalid binding row')
        resource = binding.get('id')
        require(resource in assets and resource in graph_ids, 'Binding resource is unregistered')
        reps = binding.get('representations')
        require(isinstance(reps, list) and len(reps) == 1 and isinstance(reps[0], dict), 'Current binding must select one representation')
        rep, asset = reps[0], assets[resource]
        require(set(rep) == {'id', 'relation', 'kind', 'workspace', 'path', 'digest'}, 'Invalid current representation')
        require(rep['id'] == asset['representation'] and rep['relation'] == 'working-copy' and rep['kind'] == 'workspace',
                'Current representation identity changed')
        require(rep['workspace'] in {**host['workspaces'], **host['volumes']} and isinstance(rep['path'], str),
                'Current representation workspace/path is unregistered')
        require(rep['digest'] == 'sha256:' + asset['sha256'] and DIGEST.fullmatch(rep['digest']) is not None,
                'Current representation content pin mismatch')
        current.append({'resource': resource, 'representation': rep['id'], 'relation': rep['relation'],
                        'workspace': rep['workspace'], 'path': rep['path'], 'contentDigest': rep['digest'],
                        'contentBytes': asset['bytes']})
    require(len({row['resource'] for row in current}) == len(current), 'Duplicate current binding resource')
    operation, operation_digest = state.get('last_operation'), None
    if generation == 0:
        require(operation is None, 'Bootstrap placement has an operation')
    else:
        require(isinstance(operation, str) and re.fullmatch('[a-z0-9][a-z0-9-]{0,62}', operation) is not None,
                'Committed placement operation missing')
        result = load(Path(host['state_dir']) / 'operations' / operation / 'result.json')
        require(result.get('schema') == 'omc-placement-result/1' and result.get('status') == 'COMPLETE' and
                result.get('operation') == operation and result.get('state_digest') == digest(state) and
                result.get('semantic_digest_after') == state['semantic_digest'], 'Placement operation is not committed')
        operation_digest = digest(result)
    current.sort(key=lambda row: (row['resource'], row['representation']))
    return {'schema': 'omc-usl-placement-current/v1', 'status': 'CURRENT', 'stateGeneration': generation,
            'stateDigest': digest(state), 'semanticDigest': state['semantic_digest'], 'registrationDigest': digest(host),
            'lastOperation': operation, 'operationDigest': operation_digest, 'resources': current,
            'provenance': {'stateSchema': state['schema'], 'graphSchema': graph['schema'], 'bindingsSchema': bindings['schema'],
                           'ownerImplementationDigest': implementation_digest()}}


def invariant(before, after, selected):
    require(semantic(before) == semantic(after), 'Semantic graph changed')
    for old, new in zip(before['resources'], after['resources'], strict=True):
        if old['id'] not in selected:
            require(old == new, 'Unselected resource changed')


def verify_rebind(host, before, rebound, placements):
    after = rebound['graph']
    wanted = {row['resource']: row for row in placements}
    invariant(before, after, wanted)
    locators = {row['id']: row.get('locator') for row in after['resources']}
    selections = rebound['bindingReceipt']['selections']
    require(isinstance(selections, list) and len(selections) == len(wanted) and
            {row['resource'] for row in selections} == wanted.keys(), 'Binding receipt selection differs')
    for selection in selections:
        uid = selection['resource']
        row = wanted[uid]
        path = safe_path(host['volumes']['bulk20']['root'], row['key'])
        locator = 'file://' + socket.gethostname() + str(path)
        require(locators.get(uid) == locator and selection.get('locator') == locator and
                selection.get('path') == str(path) and selection.get('relativePath') == row['key'] and
                selection.get('representation') == row['representation'] and
                selection.get('expectedDigest') == 'sha256:' + row['sha256'] and
                selection.get('kind') == 'workspace' and selection.get('relation') == 'working-copy',
                'Graph or receipt points outside the verified placement')


def usl(host, *args):
    return command(['node', '--import', 'tsx', 'src/cli.ts', *args], cwd=host['usl_repository'], timeout=30)


def stored_pin(host, target, key):
    if target == 'bulk20':
        path = safe_path(host['volumes'][target]['root'], key)
        return pin(path) if path.exists() else None
    v = host['volumes'][target]
    remote = Path(v['provider_root']) / relative(key)
    # Read back on the writing host. The existing soft NFS client can retain
    # negative directory-cache entries after a file was published over SSH.
    program = '''import os,stat,hashlib,json,sys
from pathlib import Path
p=Path(sys.argv[1]); base=Path(sys.argv[2])
assert p.is_relative_to(base) and p.resolve()==p and base.resolve()==base
if not p.exists():
 print('null'); raise SystemExit(0)
fd=os.open(p,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
try:
 before=os.fstat(fd); assert stat.S_ISREG(before.st_mode) and before.st_size<=67108864
 h=hashlib.sha256(); total=0
 while True:
  b=os.read(fd,1048576)
  if not b: break
  total+=len(b); assert total<=67108864; h.update(b)
 after=os.fstat(fd)
 assert all(getattr(before,k)==getattr(after,k) for k in ('st_dev','st_ino','st_size','st_mtime_ns','st_ctime_ns'))
 assert p.stat().st_ino==after.st_ino
 print(json.dumps({'bytes':total,'sha256':h.hexdigest()}))
finally: os.close(fd)
'''
    return command([sys.executable, str(Path(host['owner_repository']) / 'scripts/fleet.py'),
                    'exec', v['provider_host'], '--', 'python3', '-c', program, str(remote), v['provider_root']])


@contextmanager
def locked(host):
    directory = Path(host['state_dir'])
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    require(directory.resolve() == directory, 'State directory must be local and direct')
    require(command(['findmnt', '-J', '-T', str(directory), '-o', 'FSTYPE'])['filesystems'][0]['fstype'] in ('ext4', 'xfs', 'btrfs', 'tmpfs'),
            'State lock/CAS requires local storage')
    with (directory / 'writer.lock').open('a') as stream:
        fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield directory


def initialize(host, graph_path):
    graph = load(graph_path)
    require(graph.get('schema') == 'usl-resource-graph/v1', 'Expected native USL resource graph')
    ids = [r['id'] for r in graph['resources']]
    require(len(ids) == len(set(ids)), 'Duplicate resource ID')
    assets = host['assets']
    for a in assets:
        require(a['resource'] in ids, 'Owner asset is absent from semantic graph')
        source = safe_path(host['workspaces'][a['workspace']], a['path'])
        require(pin(source) == {'bytes': a['bytes'], 'sha256': a['sha256']}, 'Owner content pin mismatch')
    usl(host, 'adapt', '--format', 'resource-graph', '--graph', str(Path(graph_path).absolute()),
        '--namespace', 'omc.placement', '--operation', 'check')
    bindings = {'schema': 'usl-resource-bindings/v1', 'resources': [
        {'id': a['resource'], 'representations': [{'id': a['representation'], 'relation': 'working-copy',
         'kind': 'workspace', 'workspace': a['workspace'], 'path': a['path'], 'digest': 'sha256:' + a['sha256']}]}
        for a in assets]}
    with locked(host) as directory:
        path = directory / 'state.json'
        require(not path.exists(), 'Owner state already exists')
        state = {'schema': 'omc-placement-state/1', 'generation': 0, 'graph': graph, 'bindings': bindings,
                 'semantic_digest': semantic(graph), 'last_operation': None}
        atomic(path, state)
        return {'status': 'INITIALIZED', 'state_digest': digest(state), 'semantic_digest': semantic(graph)}


def ready(host, observation, now=None):
    now = time.time() if now is None else now
    require(observation['schema'] == 'omc-hardware-observation/1', 'Unknown observation')
    require(0 <= now - observation['observed_at_epoch'] <= host['ttl_seconds'], 'Stale/future observation')
    require(observation['host_uid'] == host['host_uid'] and observation['config_digest'] == digest(host), 'Wrong host/config observation')
    require(observation['memory']['available_bound_bytes'] >= host['memory_reserve_bytes'], 'Insufficient observed memory')
    require(observation['root_available_bytes'] >= host['root_reserve_bytes'], 'Root reserve exhausted')
    require(observation['guard']['pool']['data_percent'] < 98, 'Thinpool emergency threshold')
    require(observation['guard']['pool']['metadata_percent'] < 80, 'Thinpool metadata threshold')
    require(set(observation['volumes']) == set(host['volumes']), 'Missing volume observations')


def make_plan(host, state, observation, request, now=None):
    ready(host, observation, now)
    require(request.get('schema') == 'omc-placement-request/1' and set(request) <= {'schema', 'resources', 'backup', 'reason'}, 'Unknown request fields/schema')
    wanted = request['resources']
    require(isinstance(wanted, list) and 0 < len(wanted) <= 16 and len(wanted) == len(set(wanted)), 'Invalid selected resources')
    require(type(request.get('backup', False)) is bool, 'backup must be boolean')
    require(set(wanted) <= {a['resource'] for a in host['assets']}, 'Unregistered resource request')
    remaining = {alias: observation['volumes'][alias]['available_bytes'] - v['reserve_bytes'] for alias, v in host['volumes'].items()}
    rows, rejected, used = [], [], 0
    for a in sorted(host['assets'], key=lambda a: (-a['bytes'], a['resource'])):
        if a['resource'] not in wanted:
            continue
        if a['data_class'] not in SAFE_CLASSES or a.get('closed') is not True:
            rejected.append({'resource': a['resource'], 'reason': 'LIVE_OR_UNCLASSIFIED_DATA'}); continue
        targets = ['bulk20'] + (['backup4'] if request.get('backup') else [])
        cost = a['bytes'] * len(targets)
        if used + cost > BATCH_LIMIT or any(remaining[t] < a['bytes'] or observation['volumes'][t]['available_inodes'] < 1000 for t in targets):
            rejected.append({'resource': a['resource'], 'reason': 'CAPACITY_OR_BATCH_BUDGET'}); continue
        for t in targets:
            require(observation['volumes'][t]['verified'] and observation['volumes'][t]['source'] == host['volumes'][t]['source'], 'Unverified target')
            remaining[t] -= a['bytes']
        used += cost
        rows.append({'resource': a['resource'], 'representation': a['representation'], 'bytes': a['bytes'], 'sha256': a['sha256'],
                     'primary': 'bulk20', 'copies': targets, 'key': object_key(a)})
    value = {'schema': 'omc-placement-plan/1', 'status': 'READY' if rows and not rejected else 'NOT_READY',
             'implementation_digest': implementation_digest(),
             'config_digest': digest(host), 'state_digest': digest(state), 'semantic_digest': semantic(state['graph']),
             'observation_digest': digest(observation), 'boot_id': observation['boot_id'], 'request': request,
             'placements': rows, 'rejected': rejected, 'transfer_bytes_upper_bound': used,
             'source_retained': True, 'space_reclaim_bytes': 0, 'optimization': 'DETERMINISTIC_FEASIBLE_BATCH_NOT_GLOBAL_OPTIMUM',
             'ai_authority': 'CANDIDATE_SELECTION_ONLY'}
    value['plan_digest'] = digest(value)
    return value


def validate_plan(plan):
    value = {k: v for k, v in plan.items() if k != 'plan_digest'}
    require(plan['plan_digest'] == digest(value), 'Plan digest mismatch')
    require(plan['status'] == 'READY', 'Plan is not executable')
    require(plan['transfer_bytes_upper_bound'] == sum(row['bytes'] * len(row['copies']) for row in plan['placements']),
            'Transfer budget does not match placements')


def managed_budget(plan):
    """Require the deployed runner's live job group for larger transfers."""
    if plan['transfer_bytes_upper_bound'] <= MANAGED_THRESHOLD:
        return
    artifact = Path(os.environ.get('STORAGE_ARTIFACT_DIR', ''))
    require(artifact.is_absolute() and artifact.is_relative_to('/mnt/development/managed-dev') and
            artifact.name == 'artifacts' and artifact.is_dir(), 'Large transfer requires proxmox-scratch')
    run_id = artifact.parent.name.rsplit('-', 1)[-1]
    require(re.fullmatch('[a-f0-9]{32}', run_id) is not None, 'Invalid managed run identity')
    lease = load(Path.home() / '.local/state/storage-guard/leases' / (run_id + '.json'))
    require(lease['id'] == run_id and lease['tier'] == 'bulk' and
            lease['project'] == artifact.parents[2].name and
            lease['budget_bytes'] >= plan['transfer_bytes_upper_bound'] and
            lease['child_pid'] == os.getpgrp(), 'Managed lease does not cover this process/budget')
    require(lease['boot_id'] == Path('/proc/sys/kernel/random/boot_id').read_text().strip(), 'Stale managed lease')
    process = Path('/proc') / str(lease['pid']) / 'stat'
    start_ticks = int(process.read_text().rsplit(')', 1)[1].split()[19])
    require(start_ticks == int(lease['start_ticks']), 'Managed supervisor identity changed')


def apply(host, plan, operation, recover=False, reviewed_implementation=None):
    validate_plan(plan)
    changed_implementation = plan['implementation_digest'] != implementation_digest()
    require(not changed_implementation or (recover and reviewed_implementation == implementation_digest()),
            'Planner/executor implementation changed; recovery needs its explicitly reviewed digest')
    require(re.fullmatch('[a-z0-9][a-z0-9-]{0,62}', operation) is not None, 'Invalid operation key')
    with locked(host) as directory:
        current = load(directory / 'state.json')
        op = directory / 'operations' / operation
        intent_path = op / 'intent.json'
        if intent_path.exists():
            intent = load(intent_path)
            require(intent['plan_digest'] == plan['plan_digest'], 'Operation key conflict')
            if current['last_operation'] == operation:
                # A crash between the state CAS and the final receipt must not
                # repeat the transfer or increment the generation again.
                result_path = op / 'result.json'
                result = load(result_path if result_path.exists() else op / 'prepared-result.json')
                require(result['state_digest'] == digest(current) and result['plan_digest'] == plan['plan_digest'], 'Committed result mismatch')
                if not result_path.exists():
                    require(recover, 'Committed state has no final receipt; recover the same operation')
                    atomic(result_path, result)
                return result
            require(recover, 'Existing incomplete operation; use recover with the same plan/key')
        else:
            require(not recover, 'No operation to recover')
            # A new key must not conceal an unresolved earlier transfer or a
            # committed state whose final receipt still needs recovery.
            for previous in (directory / 'operations').glob('*/intent.json'):
                require((previous.parent / 'result.json').is_file(),
                        'Unresolved operation ' + previous.parent.name + '; recover the same key first')
        managed_budget(plan)
        if changed_implementation:
            atomic(op / ('recovery-' + implementation_digest().split(':')[1] + '.json'),
                   {'original_implementation': plan['implementation_digest'], 'reviewed_implementation': reviewed_implementation,
                    'original_plan_digest': plan['plan_digest'], 'reviewed_at_epoch': time.time()})
        require(digest(current) == plan['state_digest'] and digest(host) == plan['config_digest'], 'STALE state/config')
        fresh = observe(host)
        require(fresh['boot_id'] == plan['boot_id'], 'Host rebooted; make a new plan')
        replanned = make_plan(host, current, fresh, plan['request'])
        require(replanned['status'] == 'READY' and replanned['placements'] == plan['placements'], 'Fresh hardware no longer admits plan')
        if not intent_path.exists():
            atomic(intent_path, {'schema': 'omc-placement-intent/1', 'plan_digest': plan['plan_digest'], 'plan': plan,
                                 'started_at_epoch': time.time(), 'status': 'INTENT_DURABLE'})
        tools_path = Path(host['owner_repository']) / 'scripts/shared_storage.py'
        next_state = copy.deepcopy(current)
        transfers = []
        for row in plan['placements']:
            a = next(a for a in host['assets'] if a['resource'] == row['resource'])
            source = safe_path(host['workspaces'][a['workspace']], a['path'])
            expected = {'bytes': row['bytes'], 'sha256': row['sha256']}
            require(pin(source) == expected, 'Source changed since registration')
            for target in row['copies']:
                mount(host, target)
                atomic(op / 'progress.json', {'operation': operation, 'transfers': transfers,
                                               'state_committed': False})
                root = Path(host['volumes'][target]['root'])
                require(root.is_dir(), 'Registered target root must already exist')
                dest = safe_path(root, row['key'])
                existing = stored_pin(host, target, row['key'])
                if existing is not None:
                    require(existing == expected, 'Existing target content mismatch')
                    transfers.append({'target': target, 'status': 'EXISTING_BYTES_VERIFIED', **expected})
                else:
                    argv = [sys.executable, str(tools_path)]
                    if target == 'bulk20':
                        argv += ['put', '--source', str(source), row['key']]
                    else:
                        v = host['volumes'][target]
                        remote_dest = Path(v['provider_root']) / row['key']
                        # Only mkdir for this registered object's parent; no
                        # arbitrary shell or request-provided command is used.
                        program = ('from pathlib import Path\nimport json,sys\n'
                                   'base=Path(sys.argv[2]); p=Path(sys.argv[1])\n'
                                   'assert base.is_dir() and base.resolve()==base\n'
                                   'assert p.is_absolute() and p.resolve()==p and p.is_relative_to(base)\n'
                                   'current=base\n'
                                   'for part in p.relative_to(base).parts:\n'
                                   ' current=current/part\n'
                                   ' current.mkdir(exist_ok=True,mode=0o750)\n'
                                   ' assert not current.is_symlink()\n'
                                   'print(json.dumps({"parent_ready":True}))')
                        command([sys.executable, str(Path(host['owner_repository']) / 'scripts/fleet.py'),
                                 'exec', v['provider_host'], '--', 'python3', '-c', program, str(remote_dest.parent), v['provider_root']])
                        argv += ['get', row['key'], '--host', v['provider_host'], '--destination', str(remote_dest)]
                    receipt = command(argv, cwd=host['owner_repository'], timeout=120)
                    require(receipt.get('mount', {}).get('verified') is True, 'Unverified owner transport')
                    require({'bytes': receipt['bytes'], 'sha256': receipt['sha256']} == expected, 'Transport pin mismatch')
                    require(stored_pin(host, target, row['key']) == expected, 'Destination readback mismatch')
                    transfers.append({'target': target, 'status': 'COPIED_AND_READBACK_VERIFIED', 'owner_receipt': receipt})
                mount(host, target)
            require(pin(source) == expected, 'Source changed during transfer')
            bound = next(r for r in next_state['bindings']['resources'] if r['id'] == row['resource'])
            rep = next(r for r in bound['representations'] if r['id'] == row['representation'])
            rep.update(workspace='bulk20', path=row['key'])
        workspaces = {**host['workspaces'], **{k: v['root'] for k, v in host['volumes'].items()}}
        atomic(op / 'bindings.json', next_state['bindings'])
        atomic(op / 'before.json', current['graph'])
        atomic(op / 'host.json', {'schema': 'usl-cli-host/v1', 'bindings': 'bindings.json', 'workspaces': workspaces,
                                  'maxSourceBytes': JSON_LIMIT, 'actions': []})
        selections = [{'resource': r['resource'], 'representation': r['representation']} for r in plan['placements']]
        atomic(op / 'selections.json', selections)
        rebound = usl(host, 'bind-graph', '--config', str(op / 'host.json'), '--graph', str(op / 'before.json'),
                      '--selections', str(op / 'selections.json'))
        verify_rebind(host, current['graph'], rebound, plan['placements'])
        atomic(op / 'after.json', rebound['graph'])
        checked = usl(host, 'adapt', '--format', 'resource-graph', '--graph', str(op / 'after.json'),
                      '--namespace', 'omc.placement', '--operation', 'check')
        require(checked['result'].get('valid') is True, 'USL rejected the rebound graph')
        for row in plan['placements']:
            for target in row['copies']:
                require(stored_pin(host, target, row['key']) == {'bytes': row['bytes'], 'sha256': row['sha256']}, 'Copy changed before commit')
        require(digest(load(directory / 'state.json')) == plan['state_digest'], 'CAS conflict')
        next_state.update(graph=rebound['graph'], generation=current['generation'] + 1, last_operation=operation)
        result = {'schema': 'omc-placement-result/1', 'operation': operation, 'status': 'COMPLETE',
                  'plan_digest': plan['plan_digest'], 'previous_state_digest': digest(current), 'state_digest': digest(next_state),
                  'semantic_digest_before': semantic(current['graph']), 'semantic_digest_after': semantic(next_state['graph']),
                  'source_retained': True, 'space_reclaim_bytes': 0, 'transfers': transfers,
                  'binding_receipt': rebound['bindingReceipt'], 'usl_check': checked['result'], 'completed_at_epoch': time.time()}
        result['implementation_digest'] = implementation_digest()
        atomic(op / 'prepared-result.json', result)
        atomic(directory / 'state.json', next_state)
        atomic(op / 'result.json', result)
        return result


def auto_key(plan):
    identity = {'schema': 'omc-auto-placement/1', 'state': plan['state_digest'],
                'config': plan['config_digest'], 'request': plan['request']}
    return 'auto-' + digest(identity).split(':')[1][:48]


def execute_auto(host, registry, plan, operation, recover=False):
    size = plan['transfer_bytes_upper_bound']
    if size <= MANAGED_THRESHOLD or os.environ.get('STORAGE_ARTIFACT_DIR'):
        return apply(host, plan, operation, recover=recover)
    require(registry is not None, 'Large automatic placement needs its registered host file')
    # The child consumes this plan, even if a new higher-priority asset appears while queued.
    directory = Path(host['state_dir'])
    with tempfile.TemporaryDirectory(prefix='auto-plan-', dir=directory) as work:
        plan_path = Path(work) / 'plan.json'
        atomic(plan_path, plan)
        result = command(['proxmox-scratch', 'run', 'omc-auto-placement', '--timeout', '600',
                          '--max-bytes', str(size), '--', sys.executable, str(Path(__file__).resolve()),
                          '--host', str(Path(registry).absolute()), 'recover' if recover else 'apply',
                          '--plan', str(plan_path), '--operation', operation], cwd=ROOT, timeout=900)
    receipt = load(directory / 'operations' / operation / 'result.json')
    require(result == receipt and receipt.get('operation') == operation and
            receipt.get('plan_digest') == plan['plan_digest'] and receipt.get('status') == 'COMPLETE',
            'Managed placement result differs from the committed receipt')
    return receipt


def automatic(host, execute=False, registry=None):
    """Advance one registered closed snapshot, or read the emergency pool owner's decision."""
    with locked(host) as directory:
        state = load(directory / 'state.json')
        pending = [path for path in (directory / 'operations').glob('*/intent.json')
                   if not (path.parent / 'result.json').exists()]
        require(len(pending) <= 1, 'Multiple incomplete operations require owner reconciliation')
        previous = None
        if pending:
            operation = pending[0].parent.name
            previous = load(pending[0])['plan']
            validate_plan(previous)
            if operation != auto_key(previous) or previous['implementation_digest'] != implementation_digest():
                return {'status': 'OWNER_REVIEW', 'operation': operation}
        else:
            bindings = {r['resource']: r for r in current_placement(host, state)['resources']}
    if previous and state['last_operation'] == operation:
        return apply(host, previous, operation, recover=True) if execute else {
            'status': 'RECONCILE_COMMITTED_RECEIPT', 'operation': operation}

    # Disk emergency applies even when the proposed copy goes to a different mount.
    pool = command(['storage-guard', 'status'])['pool']
    require(0 <= time.time() - pool['epoch'] <= 300, 'Stale physical pool sample')
    require(all(type(pool[k]) in (float,int) and 0 <= pool[k] <= 100
                for k in ('data_percent','metadata_percent')), 'Invalid physical pool sample')
    if pool['data_percent'] >= 98 or pool['metadata_percent'] >= 80:
        uid = pool['pool_uuid']
        require(isinstance(uid, str) and uid, 'Missing physical pool identity')
        recovery = command([sys.executable, str(ROOT / 'cli.py'), 'rebalance', 'disk',
                            'start' if execute else 'status', '--expected-pool', uid])
        route = recovery['dispatch']
        require(route['pool_uuid'] == uid, 'Recovery owner observes another pool')
        return {'status': 'POOL_RECOVERY', 'pool_uuid': pool['pool_uuid'], 'data_percent': pool['data_percent'],
                'owner': route['owner'], 'owner_action': route['action'], 'reason': route['reason'],
                'dispatch_status': recovery.get('status') if execute else 'PREVIEW',
                'pending_operation': operation if previous else None, 'space_reclaim_bytes': 0}
    if previous:
        return execute_auto(host, registry, previous, operation, recover=True) if execute else {
            'status': 'RESUME', 'operation': operation}
    observation = observe(host)
    ready(host, observation)
    rejected = []
    for asset in sorted(host['assets'], key=lambda row: (-row['bytes'], row['resource'])):
        uid = asset['resource']
        if asset['data_class'] not in SAFE_CLASSES or asset.get('closed') is not True:
            continue
        if bindings[uid]['workspace'] == 'bulk20':
            require(bindings[uid]['path'] == object_key(asset), 'Stored placement path differs from owner content pin')
            path = Path(host['volumes']['bulk20']['root']) / object_key(asset)
            bound = next(row for row in state['graph']['resources'] if row['id'] == uid)
            require(bound.get('locator') == 'file://' + socket.gethostname() + str(path),
                    'Stored graph points outside the registered placement')
            continue
        request = {'schema': 'omc-placement-request/1', 'resources': [uid], 'backup': True,
                   'reason': 'Place a registered closed resource with both verified copies'}
        plan = make_plan(host, state, observation, request)
        if plan['status'] == 'READY':
            key = auto_key(plan)
            return execute_auto(host, registry, plan, key) if execute else {
                'status': 'READY', 'operation': key, 'resource': uid, 'copies': plan['placements'][0]['copies']}
        rejected.extend(plan['rejected'])
    return {'status': 'NO_FEASIBLE_RESOURCE' if rejected else 'NO_PENDING_RESOURCE', 'rejected': rejected}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--host', default=str(ROOT / '.local/placement/host.json'),
                        help='Private owner registry (default: the registered local placement host)')
    sub = parser.add_subparsers(dest='command', required=True)
    init = sub.add_parser('init'); init.add_argument('--graph', required=True)
    sub.add_parser('observe')
    plan = sub.add_parser('plan'); plan.add_argument('--observation', required=True); plan.add_argument('--request', required=True)
    for name in ('apply', 'recover'):
        run = sub.add_parser(name); run.add_argument('--plan', required=True); run.add_argument('--operation', required=True)
        if name == 'recover': run.add_argument('--reviewed-implementation', help='Exact new code digest after an explicitly reviewed recovery fix')
    sub.add_parser('status')
    auto = sub.add_parser('auto', help='Select or resume one owner-registered closed resource')
    auto.add_argument('--apply', action='store_true', help='Commit the verified binding or finish its original receipt')
    sub.add_parser('export-current', help='Read committed placement metadata for a pinned USL consumer; does not read content')
    parser.add_argument('--out', help='Save result JSON atomically')
    args = parser.parse_args(argv)
    try:
        host = host_config(args.host)
        if args.command == 'init':
            result = initialize(host, args.graph)
        elif args.command == 'observe':
            result = observe(host)
        elif args.command == 'plan':
            result = make_plan(host, load(Path(host['state_dir']) / 'state.json'), load(args.observation), load(args.request))
        elif args.command in ('apply', 'recover'):
            result = apply(host, load(args.plan), args.operation, args.command == 'recover', getattr(args, 'reviewed_implementation', None))
        elif args.command == 'auto':
            result = automatic(host, args.apply, args.host)
        elif args.command == 'status':
            state = load(Path(host['state_dir']) / 'state.json')
            result = {'generation': state['generation'], 'state_digest': digest(state),
                      'semantic_digest': semantic(state['graph']), 'last_operation': state['last_operation']}
        else:
            result = current_placement(host, load(Path(host['state_dir']) / 'state.json'))
        if args.out:
            atomic(args.out, result)
        else:
            print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except (OSError, ValueError, KeyError, TypeError, StopIteration, subprocess.SubprocessError) as exc:
        print(json.dumps({'status': 'REFUSED_OR_INCOMPLETE', 'error': str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
