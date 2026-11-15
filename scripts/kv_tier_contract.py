"""DW-side contract for a fixed, isolated vLLM/LMCache comparison.

Produces reviewable native Docker argv, never executes it or grants a lease.
The live resource owner must reserve this profile and bind the resulting
container identity before any controller can use these commands.
"""
import hashlib
import json
from pathlib import PurePosixPath
import re

GIB = 1024**3
MEMORY = 14 * GIB
OWNER_MEMORY = 16 * GIB
MARGIN = 8 * GIB
KV_BYTES = 512 * 1024**2
DISK_BYTES = GIB
RUNTIME = 900
TMPFS_OPTIONS = 'rw,exec,nosuid,nodev,size=1073741824,mode=1777'
MODES = {'baseline', 'disk'}
FIELDS = {'schema', 'host_uid', 'image', 'model', 'revision', 'model_cache',
          'work_root', 'uid', 'gid', 'gpu_uuid', 'vllm_version', 'lmcache_version',
          'native_entry', 'entry_sha256'}
IMAGE = 'sha256:30a38a1d74a17365eca400e83ffd885b250e0c8c0d3c5b508afa8c412d2ddf95'
REVISION = '1cfa9a7208912126459214e8b04321603b3df60c'


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':'),
                                    allow_nan=False).encode()).hexdigest()


def path(value):
    require(isinstance(value, str) and value.startswith('/') and
            str(PurePosixPath(value)) == value and '..' not in PurePosixPath(value).parts and
            not any(c in value for c in ',\n\r\x00'), 'Canonical mount path required')
    return PurePosixPath(value)


def registration(value):
    require(isinstance(value, dict) and set(value) == FIELDS and
            value['schema'] == 'omc-kv-tier-registration/2', 'Fixed KV registration required')
    require(value['host_uid'] == 'host:dgx', 'Only the observed DGX profile is supported')
    require(value['image'] == IMAGE, 'Reviewed immutable image required')
    require(value['model'] == 'Qwen/Qwen3-4B' and value['revision'] == REVISION,
            'Fixed model and exact revision required')
    require(value['vllm_version'] == '0.25.1' and value['lmcache_version'] == '0.5.1',
            'Engine/connector version needs a new reviewed profile')
    require(value['uid'] == 994 and value['gid'] == 981,
            'Unprivileged container identity required')
    require(re.fullmatch('[a-f0-9]{64}', value['entry_sha256']) and
            value['native_entry'] == '/usr/local/lib/omc/kv-entry/'+value['entry_sha256']+'/omc-kv-entry',
            'Pinned native entry required')
    require(re.fullmatch(r'GPU-[a-f0-9-]{36}', value['gpu_uuid']), 'Exact GPU UUID required')
    cache, work = path(value['model_cache']), path(value['work_root'])
    require(cache.name == 'models--Qwen--Qwen3-4B', 'Mount only the selected model repository')
    require(cache != work and not cache.is_relative_to(work) and not work.is_relative_to(cache),
            'Model source and experiment state must be separate')
    require(str(work) == '/var/lib/omc-kv-tier', 'Dedicated owner experiment root required')
    return value


def plan(value, operation_id, mode):
    registration(value)
    require(isinstance(operation_id, str) and re.fullmatch('[a-f0-9]{32}', operation_id),
            'Stable operation ID required')
    require(mode in MODES, 'Unknown comparison mode')
    name = 'omc-kv-' + operation_id + '-' + mode
    work = path(value['work_root']) / operation_id / mode
    model_path = '/models/snapshots/' + value['revision']
    environment = {'HOME':'/tmp','XDG_CACHE_HOME':'/tmp/cache','USER':'omc-kv','LOGNAME':'omc-kv',
                   'TORCHINDUCTOR_CACHE_DIR':'/tmp/torchinductor','HF_HOME':'/tmp/hf',
                   'HF_HUB_OFFLINE':'1','TRANSFORMERS_OFFLINE':'1','PYTHONDONTWRITEBYTECODE':'1'}
    if mode == 'disk':
        environment.update(LMCACHE_LOCAL_CPU='False',LMCACHE_MAX_LOCAL_CPU_SIZE='0.5',
                           LMCACHE_CHUNK_SIZE='256',LMCACHE_LOCAL_DISK='file:///disk',
                           LMCACHE_MAX_LOCAL_DISK_SIZE='1.0',LMCACHE_LOG_LEVEL='DEBUG')
    result = {'schema': 'omc-kv-tier-plan/2', 'operation_id': operation_id, 'mode': mode,
              'registration': value.copy(), 'registration_sha256': digest(value),
              'container_name': name, 'directory': str(work), 'model_path': model_path,
              'served_model': 'omc-kv-qwen3-4b', 'socket': str(work / 'run/server.sock'),
              'backend_socket':str(work / 'run/backend.sock'),
              'environment': environment,
              'limits': {'memory_bytes': MEMORY, 'query_memory_bytes':256*1024**2,'owner_memory_bytes': OWNER_MEMORY, 'memory_margin_bytes': MARGIN,
                         'cpu_quota_percent': 400, 'tasks_max': 256,
                         'kv_cache_bytes': KV_BYTES, 'local_disk_bytes': DISK_BYTES,
                         'runtime_seconds': RUNTIME, 'tmpfs_bytes': GIB,
                         'tmpfs_options': TMPFS_OPTIONS,
                         'shared_memory_bytes': 512 * 1024**2},
              'scope': 'Sequential isolated comparison; UMA memory counted once',
              'execution': 'NOT_SUBMITTED_OWNER_RESERVATION_REQUIRED'}
    result['plan_sha256'] = digest(result)
    return result


def validate_plan(value):
    require(isinstance(value, dict), 'Plan required')
    expected = plan(value['registration'], value['operation_id'], value['mode'])
    require(value == expected, 'Plan changed after review')
    return value


def admission(value, observation, active_reservations, *, now):
    """A read-only eligibility check, never an allocation or permission grant."""
    validate_plan(value)
    reasons = []
    observation = observation if isinstance(observation, dict) else {}
    if (not isinstance(observation, dict) or observation.get('host_uid') != 'host:dgx' or
            observation.get('status') != 'OK'):
        reasons.append('HOST_UNOBSERVED')
    stamp = observation.get('observed_at_epoch')
    if type(stamp) not in (int, float) or not 0 <= now-stamp <= 90:
        reasons.append('OBSERVATION_STALE_OR_FUTURE')
    if not observation.get('boot_id'):
        reasons.append('BOOT_UNKNOWN')
    hardware = observation.get('hardware', {})
    hardware = hardware if isinstance(hardware, dict) else {}
    available = hardware.get('memory_available_bytes')
    disk = hardware.get('disk_available_bytes')
    if type(available) is not int or available < 0:
        reasons.append('MEMORY_UNKNOWN')
    if type(disk) is not int or disk < 64*GIB + 2*DISK_BYTES:
        reasons.append('DISK_RESERVE')
    topology = hardware.get('cpu_topology', {})
    cores = topology.get('online_logical_cpu_count') if isinstance(topology, dict) else None
    if type(cores) is not int or cores < 4:
        reasons.append('CPU_CAPACITY_UNKNOWN_OR_SMALL')
    devices = observation.get('gpus')
    if not isinstance(devices, list) or not any(isinstance(x, dict) and
            x.get('uuid') == value['registration']['gpu_uuid'] for x in devices):
        reasons.append('DEVICE_UNOBSERVED')
    # The source exposes raw native PSI. Missing/malformed fields never mean zero.
    psi = hardware.get('memory_pressure')
    match = re.search(r'^some avg10=([0-9]+(?:\.[0-9]+)?) ', psi if isinstance(psi,str) else '', re.MULTILINE)
    if not match or float(match[1]) > 1.0:
        reasons.append('MEMORY_PRESSURE')
    reserve = 0
    if not isinstance(active_reservations, list):
        reasons.append('RESERVATIONS_UNKNOWN')
    else:
        for row in active_reservations:
            if not isinstance(row, dict) or type(row.get('memory_bytes')) is not int or row['memory_bytes'] < 0:
                reasons.append('RESERVATIONS_UNKNOWN')
                continue
            if row.get('host_uid') == 'host:dgx':
                reserve += row['memory_bytes']
        if active_reservations:
            reasons.append('OWNER_CONCURRENCY_RESERVED')
    if type(available) is int and available-reserve-OWNER_MEMORY < MARGIN:
        reasons.append('MEMORY_RESERVE')
    return {'eligible': not reasons, 'reasons': sorted(set(reasons)),
            'memory_bytes': OWNER_MEMORY, 'service_memory_bytes': MEMORY, 'reserved_bytes': reserve,
            'memory_accounting': 'Host UMA only; GPU memory is not added',
            'allocation_performed': False, 'owner_reservation_required': True,
            'plan_sha256': value['plan_sha256']}


def docker_argv(value):
    """Fixed native command for an owner adapter; generating it performs nothing."""
    validate_plan(value)
    r = value['registration']
    work = value['directory']
    args = ['/usr/bin/docker', 'create', '--pull=never', '--restart=no',
            '--name', value['container_name'], '--network=none', '--read-only',
            '--cap-drop=ALL', '--security-opt=no-new-privileges',
            '--user', f'{r["uid"]}:{r["gid"]}', '--memory', str(MEMORY),
            '--memory-swap', str(MEMORY), '--cpus', '4', '--pids-limit', '256',
            '--shm-size', str(512*1024**2), '--gpus', 'device='+r['gpu_uuid'],
            '--tmpfs', '/tmp:'+TMPFS_OPTIONS,
            '--log-driver', 'local', '--log-opt', 'max-size=10m', '--log-opt', 'max-file=2',
            '--label', 'omc.operation='+value['operation_id'],
            '--label', 'omc.plan='+value['plan_sha256'],
            '--mount', 'type=bind,src='+r['model_cache']+',dst=/models,readonly',
            '--mount', 'type=bind,src='+work+'/run,dst=/run/omc',
            '--mount', 'type=bind,src='+work+'/disk,dst=/disk',
            '--mount', 'type=bind,src='+r['native_entry']+',dst=/omc/endpoint,readonly',
            '--workdir', '/tmp']
    for key,val in sorted(value['environment'].items()): args += ['--env',key+'='+val]
    args += ['--entrypoint', '/omc/endpoint', r['image'], 'kv-server-entry', '--', '/usr/bin/timeout', '--kill-after=15s',
             str(RUNTIME), 'vllm', 'serve', value['model_path'],
             '--served-model-name', value['served_model'], '--uds', '/run/omc/backend.sock',
             '--dtype', 'bfloat16', '--max-model-len', '2048', '--max-num-seqs', '1',
             '--max-num-batched-tokens', '512', '--enforce-eager',
             '--enable-prefix-caching', '--kv-cache-memory-bytes', str(KV_BYTES),
             '--gpu-memory-utilization', '0.10']
    if value['mode'] == 'disk':
        args += ['--kv-transfer-config', json.dumps({'kv_connector': 'LMCacheConnectorV1',
                                                    'kv_role': 'kv_both'}, separators=(',', ':'))]
    return args


def verify_container(value, observed):
    """Reject name collisions and drift before readiness, queries, or stopping."""
    validate_plan(value)
    require(isinstance(observed, dict), 'Container observation required')
    config, host = observed.get('Config', {}), observed.get('HostConfig', {})
    labels = config.get('Labels') or {}
    require(re.fullmatch('[a-f0-9]{64}', observed.get('Id', '')) and
            observed.get('Name') == '/'+value['container_name'] and
            observed.get('Image') == value['registration']['image'] and
            labels.get('omc.operation') == value['operation_id'] and
            labels.get('omc.plan') == value['plan_sha256'], 'Container owner/image identity differs')
    require(host.get('Memory') == MEMORY and host.get('MemorySwap') == MEMORY and
            host.get('NanoCpus') == 4*10**9 and host.get('PidsLimit') == 256 and
            host.get('ReadonlyRootfs') is True and host.get('NetworkMode') == 'none' and
            not host.get('Privileged') and not host.get('PortBindings'), 'Container limits/isolation differ')
    require(config.get('User') == f'{value["registration"]["uid"]}:{value["registration"]["gid"]}',
            'Container principal differs')
    argv = docker_argv(value)
    require(config.get('Entrypoint') == ['/omc/endpoint'] and
            config.get('Cmd') == argv[argv.index(value['registration']['image'])+1:] and
            config.get('WorkingDir') == '/tmp', 'Container model/command/runtime differs')
    expected_env = dict(argv[i+1].split('=',1) for i,a in enumerate(argv) if a == '--env')
    env = config.get('Env')
    require(isinstance(env,list) and all(isinstance(x,str) and '=' in x for x in env),
            'Container environment unavailable')
    pairs = [x.split('=',1) for x in env]
    selected = [(k,v) for k,v in pairs if k in expected_env or k.startswith('LMCACHE_')]
    require(len({k for k,_ in selected}) == len(selected) and dict(selected) == expected_env,
            'Container cache/environment policy differs')
    gpu = host.get('DeviceRequests')
    require(isinstance(gpu,list) and len(gpu) == 1 and
            gpu[0].get('DeviceIDs') == [value['registration']['gpu_uuid']] and
            gpu[0].get('Count') == 0, 'Container GPU assignment differs')
    require(host.get('CapDrop') == ['ALL'] and not host.get('CapAdd') and
            host.get('SecurityOpt') == ['no-new-privileges'] and
            host.get('RestartPolicy',{}).get('Name') == 'no' and
            host.get('ShmSize') == 512*1024**2 and
            host.get('Tmpfs') == {'/tmp':TMPFS_OPTIONS} and
            host.get('LogConfig') == {'Type':'local','Config':{'max-size':'10m','max-file':'2'}},
            'Container bounded runtime storage/security policy differs')
    mounts = observed.get('Mounts', [])
    expected = {'/models': (value['registration']['model_cache'], False),
                '/run/omc': (value['directory']+'/run', True),
                '/disk': (value['directory']+'/disk', True),
                '/omc/endpoint': (value['registration']['native_entry'], False)}
    binds = [m for m in mounts if m.get('Type') == 'bind']
    require(len(binds) == 4 and {m.get('Destination') for m in binds} == set(expected) and
            all((m.get('Source'), m.get('RW')) == expected[m['Destination']] for m in binds),
            'Container mount identity differs')
    return observed['Id']


def metadata(row):
    """Same canonical projection as the native controller; excludes secrets."""
    config = {k: row['Config'].get(k) for k in ('User','Entrypoint','Cmd','WorkingDir')}
    names = {'HOME','XDG_CACHE_HOME','HF_HOME','HF_HUB_OFFLINE','TRANSFORMERS_OFFLINE','PYTHONDONTWRITEBYTECODE'}
    config['Env'] = sorted(s for s in row['Config']['Env']
                           if s.split('=',1)[0] in names or s.startswith('LMCACHE_'))
    host = {k: row['HostConfig'].get(k) for k in ('Memory','MemorySwap','NanoCpus','PidsLimit',
        'ShmSize','Tmpfs','Privileged','ReadonlyRootfs','NetworkMode','CapAdd','CapDrop','SecurityOpt',
        'RestartPolicy','DeviceRequests','LogConfig','PortBindings')}
    mounts = sorted(({k:r[k] for k in ('Source','Destination','RW')}
                     for r in row['Mounts'] if r['Type']=='bind'), key=lambda r:r['Destination'])
    return {'Image':row['Image'],'Config':config,'HostConfig':host,'Mounts':mounts}
