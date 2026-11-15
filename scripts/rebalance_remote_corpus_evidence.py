"""Independent proof checks for the registered DGX CPU corpus route."""
import hashlib
import json
from datetime import datetime
from pathlib import Path, PurePosixPath

try:
    from .placement import canonical, require
    from . import rebalance_workload_evidence as common
except ImportError:
    from placement import canonical, require
    import rebalance_workload_evidence as common


CODE_FILES = ("resource_runner.py", "resource_remote_controller.py", "resource_remote_worker.py",
              "resource_remote_proposal.py", "resource_remote_corpus_worker.py")
LIMITS = {"memory_max_bytes": 1 << 30, "memory_high_bytes": 768 << 20, "memory_swap_max_bytes": 0,
          "cpu_quota_percent": 100, "tasks_max": 16, "runtime_max_seconds": 30}
PHASE_SCOPE = "Worker gate wait, input integrity, staging and payload; excludes external queue"


def _pinned_json(root, allocation, prefix):
    raw = common._regular_bytes(allocation.get(prefix + "_uri"), common.MAX_BUNDLE_BYTES,
                                prefix, confined_to=root / '.cache/resource-broker/observations')
    require(hashlib.sha256(raw).hexdigest() == allocation.get(prefix + "_file_sha256"), prefix + " bytes changed")
    return json.loads(raw)


def _allocation(root, allocation, runner, policy, code, ttl):
    require(isinstance(allocation, dict) and allocation.get('schema') == 'resource-plan/1' and
            allocation.get('eligible') is True and allocation.get('host_uid') == 'host:dgx', 'Invalid DGX allocation')
    # The native broker appends its frozen submission data mode to every
    # non-hash template, including inline remote submissions (default stream).
    require(allocation.get('profile_uid') == policy['profile_uid'] + ':stream', 'DGX owner profile identity mismatch')
    require(allocation.get('devices') == [], 'CPU corpus allocation must not claim a GPU device')
    observation = _pinned_json(root, allocation, 'observation')
    capability = _pinned_json(root, allocation, 'capability')
    require(allocation.get('observation_uid') == 'resource-observation:' + hashlib.sha256(canonical(observation)).hexdigest(),
            'DGX observation identity mismatch')
    hosts = [row for row in observation.get('hosts', []) if row.get('host_uid') == 'host:dgx']
    require(len(hosts) == 1 and hosts[0].get('status') == 'OK', 'DGX physical observation missing')
    host = hosts[0]['observation']
    require(host.get('boot_id') == runner['boot_id'] == capability.get('boot_id'), 'DGX observation/run boot mismatch')
    require(capability.get('code_sha256') == code == capability.get('local_code_sha256') and
            capability.get('cpu_enforcement_available') is True, 'DGX deployed code/enforcement mismatch')
    require(common.REMOTE_TEMPLATE in capability.get('templates', []), 'DGX corpus capability missing')
    observed_at = host.get('observed_at', host.get('collected_at'))
    require(allocation.get('observed_at') == observed_at and isinstance(observed_at, str), 'DGX observation time mismatch')
    require(type(ttl) is int and 0 < ttl <= 300, 'DGX observation TTL invalid')
    for stamp in (observed_at, capability.get('observed_at')):
        try:
            start, seen = datetime.fromisoformat(runner['created_at']), datetime.fromisoformat(stamp)
        except (KeyError, TypeError, ValueError) as error:
            raise common.Refused('DGX admission timestamps invalid') from error
        require(start.tzinfo is not None and seen.tzinfo is not None and 0 <= (start - seen).total_seconds() <= ttl,
                'DGX admission observation stale/future at launch')
    context = capability.get('cgroup_context', {})
    require(context.get('self_cgroup_namespace') == context.get('pid1_cgroup_namespace') and
            bool(context.get('self_cgroup_namespace')) and context.get('pid1_cgroup') in {'0::/', '0::/init.scope'},
            'DGX cgroup namespace unverified')
    mount = context.get('cgroup2_mountinfo')
    require(isinstance(mount, str) and common.re.search(r'\s/\s+/sys/fs/cgroup\s+.*\s-\s+cgroup2\s', mount),
            'DGX cgroup mount root unverified')
    parent = capability.get('parent_cgroup')
    require(isinstance(parent, str) and parent.startswith('/') and parent != '/' and
            all(p not in {'', '.', '..'} for p in parent.split('/')[1:]) and
            len(parent.split('/')) <= 64 and runner.get('parent_cgroup') == parent, 'DGX runner ancestry mismatch')
    paths, path = [], parent
    while True:
        paths.append(path)
        if path == '/':
            break
        path = str(PurePosixPath(path).parent)
    ancestors = capability.get('ancestors')
    require(isinstance(ancestors, list) and all(isinstance(row, dict) for row in ancestors) and
            [row.get('path') for row in ancestors] == paths and ancestors[-1].get('scope') == 'ROOT_NOT_APPLICABLE',
            'DGX ancestor coverage mismatch')
    affinity = capability.get('scheduler_affinity')
    require(isinstance(affinity, list) and affinity and all(type(cpu) is int and cpu >= 0 for cpu in affinity),
            'DGX CPU affinity missing')
    expected_domains, expected_cpu = {}, {}
    for row in ancestors[:-1]:
        require(row.get('scope') == 'NON_ROOT', 'DGX ancestor scope invalid')
        values = [row.get('memory_max'), row.get('memory_high')]
        require(all(isinstance(v, str) and (v == 'max' or v.isdecimal()) for v in values) and
                isinstance(row.get('memory_current'), str) and row['memory_current'].isdecimal(), 'DGX ancestor memory unknown')
        caps = [int(v) for v in values if v != 'max']
        if caps:
            expected_domains['resource:cgroup:host:dgx:' + row['path']] = (
                'shared-cgroup-memory', max(0, min(caps) - int(row['memory_current'])), 0)
        try:
            quota, period = row['cpu_max'].split()
            quota, period = (None if quota == 'max' else int(quota)), int(period)
        except (KeyError, ValueError, AttributeError) as error:
            raise common.Refused('DGX ancestor CPU unknown') from error
        require(period > 0 and (quota is None or quota >= period), 'DGX ancestor CPU insufficient')
        expected_cpu['resource:cpu:host:dgx:' + row['path']] = (quota, period)
    memory = host.get('machine', {}).get('memory', {}).get('available_bytes', host.get('mem_available_bytes'))
    common._integer(memory, 'DGX physical memory')
    margin = policy.get('physical_margin_bytes')
    common._integer(margin, 'DGX physical margin')
    require(margin >= 2 << 30, 'DGX physical margin too small')
    expected_domains['resource:memory:host:dgx'] = ('physical-memory', memory, margin)
    domains = allocation.get('domains')
    require(isinstance(domains, list) and len(domains) == len(expected_domains) and
            {row.get('uid') for row in domains} == set(expected_domains), 'DGX memory domain coverage mismatch')
    for row in domains:
        kind, room, protected = expected_domains[row['uid']]
        require(row.get('host_uid') == 'host:dgx' and row.get('kind') == kind and
                row.get('headroom_bytes') == room and row.get('protected_bytes') == protected and
                row.get('reserved_bytes') == 0 and row.get('requested_memory_bytes') == LIMITS['memory_max_bytes'] and
                room - protected >= LIMITS['memory_max_bytes'], 'DGX memory debit mismatch')
    cpu = allocation.get('cpu_domains')
    require(isinstance(cpu, list) and len(cpu) == len(expected_cpu) and {row.get('uid') for row in cpu} == set(expected_cpu),
            'DGX CPU domain coverage mismatch')
    for row in cpu:
        require((row.get('quota_us'), row.get('period_us')) == expected_cpu[row['uid']] and
                row.get('requested_quota_percent') == 100, 'DGX CPU debit mismatch')
    return {'allocation_uid': allocation.get('uid'), 'host_uid': 'host:dgx', 'profile_uid': allocation['profile_uid'],
            'domains': domains, 'cpu_domains': cpu, 'observation_uid': allocation['observation_uid'],
            'observed_at': observed_at, 'parent_cgroup': parent}


def consume(bundle, job, owner_root):
    root = Path(owner_root)
    require(root.is_absolute() and root.is_dir() and not root.is_symlink(), 'Direct owner root required')
    require(isinstance(job, dict) and job.get('state') == 'SUCCEEDED' and job.get('reservation_active') is False,
            'Owner job is not released terminal success')
    require(all(isinstance(job.get(k), str) and job[k] for k in ('job_id', 'run_id', 'reservation_id')), 'Missing owner run identity')
    policy, policy_sha = common._owner_policy(root)
    remote = policy.get('remote_corpus_audit', {})
    require(job.get('policy_sha256') == policy_sha and common.REMOTE_TEMPLATE in policy.get('templates', []) and
            remote.get('host_uid') == 'host:dgx' and remote.get('limits') == LIMITS, 'Owner remote policy pin mismatch')
    native = job.get('allocation', {}).get('code_digest_kind') == 'FILE_BYTES'
    if native:
        artifact = common._regular_bytes(job['allocation'].get('code_digest_uri'), 64 << 20,
            'Owner native artifact', confined_to=root / '.cache/resource-broker/observations')
        require(len(artifact) >= 64 and artifact[:7] == b'\x7fELF\x02\x01\x01', 'Native ELF evidence required')
        code = hashlib.sha256(artifact).hexdigest()
        modules = {}
        require(job['allocation'].get('code_sources') == [], 'Native artifact must not be relabeled as a source bundle')
        capability = _pinned_json(root, job['allocation'], 'capability')
        boundary = capability.get('native_boundary', {})
        require(boundary.get('schema') == 'omc-resource-native-boundary/1' and
                boundary.get('code_delivery') == 'NATIVE_EXECUTABLE' and boundary.get('dw_signature_required') is True and
                type(boundary.get('runtime_uid')) is int and boundary['runtime_uid'] > 0,
                'Native execution boundary evidence missing')
    else:
        modules = {name: hashlib.sha256(common._regular_bytes(root / 'scripts' / name, common.MAX_BUNDLE_BYTES,
                    'Owner remote module', confined_to=root)).hexdigest() for name in CODE_FILES}
        code = hashlib.sha256(canonical(modules)).hexdigest()
    spec, runner = job.get('spec', {}), job.get('runner', {})
    source = {**bundle['input'], 'input_inline': common._regular_bytes(bundle['input']['path'], 1 << 20, 'Corpus').decode('utf-8')}
    require(spec == {'template': common.REMOTE_TEMPLATE, 'code_sha256': code, 'input': source, 'limits': LIMITS},
            'DGX spec/source bundle mismatch')
    spec_sha = hashlib.sha256(json.dumps(spec, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
    require(runner.get('run_id') == job['run_id'] and runner.get('spec') == spec and runner.get('spec_sha256') == spec_sha and
            runner.get('status') == 'SUCCEEDED' and runner.get('termination_confirmed') is True and
            runner.get('execution_confirmed') is True and bool(runner.get('boot_id')) and bool(runner.get('invocation_id')),
            'DGX runner identity/termination mismatch')
    receipt = runner.get('receipt', {})
    expected_receipt = {'run_id': job['run_id'], 'boot_id': runner['boot_id'], 'invocation_id': runner['invocation_id'],
                        'spec_sha256': spec_sha, 'code_sha256': code, 'input': source, 'sha256': source['sha256'],
                        'size_bytes': source['size_bytes'], 'limits_verified': True, 'outcome': 'SUCCEEDED'}
    require(all(receipt.get(k) == v for k, v in expected_receipt.items()), 'DGX receipt pin mismatch')
    limit = runner.get('limit_readback', {})
    expected_limits = {'MemoryMax': str(1 << 30), 'MemoryHigh': str(768 << 20), 'MemorySwapMax': '0', 'TasksMax': '16',
                       'CPUQuotaPerSecUSec': '1s', 'RuntimeMaxUSec': '30s', 'KillMode': 'control-group',
                       'InvocationID': runner['invocation_id'], 'Description': 'resource-runner:' + job['run_id'] + ':' + spec_sha}
    require(all(limit.get(k) == v for k, v in expected_limits.items()) and isinstance(runner.get('unit'), str) and
            limit.get('ControlGroup') == runner.get('parent_cgroup', '') + '/' + runner['unit'], 'DGX unit limit proof mismatch')
    workload = receipt.get('workload', {})
    expected, artifact_pin = common._expected_worker_result(bundle['expected_result'])
    require(workload.get('template') == common.REMOTE_TEMPLATE and workload.get('validated') is True and
            workload.get('result') == expected and workload.get('staging') is None, 'DGX corpus result mismatch')
    artifact = workload.get('artifact', {})
    require(all(artifact.get(k) == v for k, v in artifact_pin.items()), 'DGX artifact pin mismatch')
    text = artifact.get('inline_json')
    require(isinstance(text, str) and text.encode('utf-8') == canonical(expected) + b'\n', 'DGX artifact bytes mismatch')
    path = PurePosixPath(artifact.get('path', ''))
    location = str(path.parent) == '/var/lib/omc-worker/state' if native else str(path.parent).endswith('/.cache/metahumotonic-resource')
    require(path.is_absolute() and path.name == job['run_id'] + '.artifact.json' and
            location and '..' not in path.parts, 'DGX artifact run path mismatch')
    allocation = _allocation(root, job.get('allocation'), runner, remote, code, policy.get('observation_ttl_seconds', 90))
    for mapping, keys in ((receipt.get('phase_seconds'), {'wait', 'stage', 'run', 'verify'}),
                          (workload.get('timings_seconds'), {'stage', 'run', 'total'})):
        require(isinstance(mapping, dict) and set(mapping) == keys and
                all(type(v) in (int, float) and 0 <= v < float('inf') for v in mapping.values()), 'Invalid DGX phase times')
    elapsed = receipt.get('elapsed_seconds')
    require(type(elapsed) in (int, float) and 0 <= elapsed < float('inf') and receipt.get('phase_scope') == PHASE_SCOPE,
            'Invalid DGX measured scope')
    return {'schema': 'omc-rebalance-workload-evidence/1', 'status': 'VERIFIED', 'workload_uid': bundle['workload_uid'],
            'job_id': job['job_id'], 'run_id': job['run_id'], 'reservation_id': job['reservation_id'],
            'template': common.REMOTE_TEMPLATE, 'data_mode': 'inline', 'input': {k: source[k] for k in ('sha256', 'size_bytes')},
            'result': expected, 'staging': None, 'code_sha256': code, 'module_sha256': modules,
            'policy_sha256': policy_sha, 'boot_id': runner['boot_id'], 'limits': LIMITS,
            'duration_seconds': elapsed, 'phase_seconds': receipt['phase_seconds'], 'phase_scope': PHASE_SCOPE,
            'transport_scope': 'Inline SSH input upload and external queue excluded from worker phases',
            'workload_timings_seconds': workload['timings_seconds'], 'allocation': allocation,
            'release_proof': {'state': 'SUCCEEDED', 'reservation_active': False, 'termination_confirmed': True},
            'semantic_context_digest': bundle['semantic_context_digest'], 'execution_performed': True,
            'placement_executed': False, 'admission_grant': 'NONE'}
