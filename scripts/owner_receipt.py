"""Bind a native reply to the exact admitted request, including recovery."""
import hashlib
import json
from pathlib import Path


def require(ok,message):
    if not ok:raise ValueError(message)


def bind(node,request,input_sha256,adapter):
    encoded=json.dumps(request,sort_keys=True,separators=(',',':'),allow_nan=False).encode()
    fields={k:request[k] for k in ('key','task','policy_sha256','runner_sha256')}
    fields.update(host_uid=node['uid'],python_sha256=node['python_sha256'],input_sha256=input_sha256,
                  request_sha256=hashlib.sha256(encoded).hexdigest())
    if adapter=='cluster-job':
        fields.update({k:request[k] for k in ('archive_sha256','revision','memory_bytes','timeout_seconds')})
        if 'disk_bytes' in request:fields['disk_bytes']=request['disk_bytes']
        if 'rollout_scope_sha256' in request:fields['rollout_scope_sha256']=request['rollout_scope_sha256']
        limit=8*1024**2
    else:
        fields['memory_limit_bytes']=request['memory_bytes'];limit=request['output_limit']
    return {'schema':'omc-native-request-binding/1','adapter':adapter,'expected':fields,'output_limit':limit}


def persist(directory,binding):
    directory=Path(directory)
    identity=hashlib.sha256(json.dumps(binding,sort_keys=True,separators=(',',':')).encode()).hexdigest()
    path=directory/('native-request-'+identity+'.json')
    require(not path.is_symlink(),'Native request binding path changed')
    if path.exists():require(json.loads(path.read_text())==binding,'Native request binding changed')
    else:
        with path.open('x') as stream:
            path.chmod(0o600);json.dump(binding,stream,sort_keys=True);stream.flush()
            __import__('os').fsync(stream.fileno())


def from_record(value,adapter,directory=None):
    binding=value.get('native_request_binding')
    if binding is None and directory is not None:
        # A coordinator loaded before this protocol was introduced may still
        # dispatch through an upgraded adapter. Its pre-transport binding is
        # immutable on disk even if the older run.json has no embedded copy.
        selected=next((r for r in value.get('plan',{}).get('candidates',[]) if r.get('node')==value.get('node')), {})
        identity=selected.get('observation',{}).get('owner_identity',{})
        matches=[]
        for path in Path(directory).glob('native-request-*.json'):
            require(not path.is_symlink() and path.stat().st_size<=8192,'Native binding file changed')
            candidate=json.loads(path.read_text());expected=candidate.get('expected',{})
            if (candidate.get('adapter')==adapter and expected.get('key')==value['run_id'] and
                    expected.get('input_sha256')==value['request']['input_sha256'] and identity and
                    all(expected.get(k)==v for k,v in identity.items())):matches.append(candidate)
        require(len(matches)<=1,'Ambiguous original native request binding')
        if matches:binding=matches[0]
    if binding is None:
        # Legacy completed results may be compared with their previously saved
        # native receipt. An ambiguous start without an outbound binding cannot
        # manufacture intent from the newly received response.
        saved=value.get('owner_receipt') or {}
        keys=['key','task','host_uid','policy_sha256','runner_sha256','python_sha256','input_sha256','request_sha256']
        keys+=['archive_sha256','revision','memory_bytes','timeout_seconds'] if adapter=='cluster-job' else ['memory_limit_bytes']
        if adapter=='cluster-job' and 'disk_bytes' in saved:keys.append('disk_bytes')
        require(all(k in saved for k in keys),'Original native request binding unavailable; inspect legacy request')
        binding={'schema':'omc-native-request-binding/1','adapter':adapter,
                 'expected':{k:saved[k] for k in keys},'output_limit':8*1024**2,'legacy_receipt':True}
    require(binding.get('schema')=='omc-native-request-binding/1' and binding.get('adapter')==adapter,'Native request binding mismatch')
    require(binding['expected']['key']==value['run_id'] and
            binding['expected']['input_sha256']==value['request']['input_sha256'],'Original native job/input mismatch')
    return binding


def legacy_cluster_wire_binding(value, directory):
    """Recover one pre-binding cluster intent from its saved outbound wire bytes.

    This is deliberately narrower than ``from_record``.  A legacy START_INTENT
    can be recovered only when its original catalog snapshot, input, outbound
    request, and locally saved native receipt all agree before a live owner
    terminal receipt is checked by the caller.
    """
    require(value.get('native_request_binding') is None and not value.get('owner_receipt'),
            'Modern or completed record cannot use legacy wire recovery')
    require(not list(Path(directory).glob('native-request-*.json')),
            'Persisted modern request binding prevents legacy wire recovery')
    require(value.get('status') in {'START_INTENT', 'UNKNOWN'}, 'Legacy wire recovery requires an unresolved intent')
    directory = Path(directory).absolute()
    require(directory.is_dir() and not directory.is_symlink() and directory.resolve() == directory,
            'Legacy run directory is invalid')
    run_id = value.get('run_id')
    request = value.get('request')
    require(isinstance(run_id, str) and isinstance(request, dict) and
            isinstance(request.get('input_sha256'), str) and isinstance(request.get('catalog_sha256'), str) and
            isinstance(request.get('program'), str) and isinstance(request.get('program_sha256'), str),
            'Original native request binding unavailable; inspect legacy request')
    require('binding_schema' not in request and 'execution_binding_sha256' not in request,
            'Modern request cannot use legacy wire recovery')
    wire = directory / 'wire'
    require(wire.is_dir() and not wire.is_symlink() and wire.resolve() == wire,
            'Legacy wire directory is invalid')
    input_path, request_path, receipt_path = directory / 'input', wire / 'request', wire / 'stdout'
    for path, label, limit in ((input_path, 'Legacy input', 8 * 1024**2),
                               (request_path, 'Legacy wire request', 64 * 1024),
                               (receipt_path, 'Legacy wire receipt', 8 * 1024**2)):
        require(path.is_file() and not path.is_symlink() and path.stat().st_size <= limit,
                label + ' must be a bounded regular file')
    input_raw = input_path.read_bytes()
    require(hashlib.sha256(input_raw).hexdigest() == request['input_sha256'],
            'Legacy input digest differs from the original intent')
    try:
        input_value = json.loads(input_raw)
        wire_request = json.loads(request_path.read_bytes())
        wire_receipt = json.loads(receipt_path.read_bytes())
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ValueError('Legacy wire evidence is not JSON') from error
    required = {'archive_sha256', 'revision', 'key', 'task', 'memory_bytes', 'timeout_seconds',
                'input_sha256', 'policy_sha256', 'runner_sha256'}
    require(isinstance(wire_request, dict) and set(wire_request) == required and
            wire_request['key'] == run_id and wire_request['input_sha256'] == request['input_sha256'],
            'Legacy wire request differs from the original intent')
    require(isinstance(input_value, dict) and set(input_value) == {'archive_sha256', 'revision'} and
            input_value['archive_sha256'] == wire_request['archive_sha256'] and
            input_value['revision'] == wire_request['revision'],
            'Legacy input differs from its wire request')
    from . import program_launch as launch
    catalog, _ = launch.load_catalog_snapshot(launch.snapshot_state_for_runs(directory.parent), request['catalog_sha256'])
    program = catalog['programs'].get(request['program'])
    node_name = value.get('node')
    require(isinstance(program, dict) and node_name in catalog['nodes'] and node_name in program.get('profiles', {}) and
            request['program_sha256'] == launch.digest(program) and request.get('on') == node_name,
            'Legacy catalog does not bind the original program route')
    profile = program['profiles'][node_name]
    node = catalog['nodes'][node_name]
    argv = profile.get('argv') if isinstance(profile, dict) else None
    require(isinstance(argv, list) and len(argv) == 4 and argv[:3] == [node['python'], node['runner'], '--task'] and
            wire_request['task'] == argv[3] and wire_request['memory_bytes'] == request.get('memory') == program['memory_bytes'] and
            wire_request['timeout_seconds'] == program['timeout_seconds'],
            'Legacy catalog profile differs from its wire request')
    selected = next((row for row in value.get('plan', {}).get('candidates', []) if row.get('node') == node_name), {})
    previous = selected.get('observation', {}).get('owner_identity', {})
    identity = {key: node.get(key) for key in ('policy_sha256', 'runner_sha256', 'python_sha256')}
    require(previous == {'host_uid': node['uid'], **identity} and
            wire_request['policy_sha256'] == node['policy_sha256'] and wire_request['runner_sha256'] == node['runner_sha256'],
            'Legacy catalog owner differs from the original execution identity')
    binding = bind(node, wire_request, request['input_sha256'], 'cluster-job')
    binding['output_limit'] = program['max_output_bytes']
    require(isinstance(wire_receipt, dict) and wire_receipt.get('status') in {'SUCCEEDED', 'FAILED', 'CANCELLED'} and
            wire_receipt.get('request_sha256') == binding['expected']['request_sha256'],
            'Legacy wire receipt does not bind the outbound request')
    verify(wire_receipt, binding)
    return {**binding, 'legacy_wire_recovery': True, 'legacy_wire_receipt': wire_receipt}


def verify_legacy_cluster_terminal(raw, binding):
    """Require the live terminal receipt to agree with the saved wire receipt."""
    if not binding.get('legacy_wire_recovery'):
        return
    previous = binding.get('legacy_wire_receipt')
    require(isinstance(previous, dict), 'Legacy wire receipt is unavailable')
    require(type(raw.get('returncode')) is int and
            (raw['returncode'] == 0) == (raw.get('status') == 'SUCCEEDED') and
            all(isinstance(raw.get(key), str) for key in ('stdout','stderr')),
            'Legacy terminal receipt has incomplete exit or output evidence')
    require(all(key in previous and raw[key] == previous[key] for key in ('status', 'returncode', 'stdout', 'stderr')) and
            ('task_result' in raw) == ('task_result' in previous) and raw.get('task_result') == previous.get('task_result'),
            'Live native terminal receipt differs from the saved wire receipt')


def verify_cluster_terminal(raw, expected):
    """Distinguish a terminal execution from a reply that only identifies the job."""
    if raw.get('status') not in {'SUCCEEDED', 'FAILED', 'CANCELLED'}:
        return
    if raw['status'] == 'SUCCEEDED':
        require(type(raw.get('returncode')) is int and raw['returncode'] == 0,
                'Successful cluster receipt needs exit code zero')
    termination = raw.get('termination')
    if 'termination' in raw:
        require(isinstance(termination, dict) and termination.get('confirmed') is True
                and ('cgroup_empty' not in termination or termination['cgroup_empty'] is True),
                'Cluster termination not confirmed')

    # A newly enrolled reader may return the old execution pins in the same response.
    # On WSL this is a systemd job. Older replies without release evidence cannot close it.
    current = raw.get('current_owner')
    if expected.get('host_uid') != 'host:windows-metahumo-wsl' or current is None:
        return
    require(isinstance(current, dict) and current.get('host_uid') == expected['host_uid'],
            'Current WSL reader differs from the original host')
    if all(current.get(key) == expected[key] for key in ('policy_sha256', 'runner_sha256', 'python_sha256')):
        return
    require(raw.get('enforcement') == 'SYSTEMD_CGROUP' and isinstance(termination, dict),
            'Changed WSL reader needs original systemd termination evidence')
    unit = termination.get('unit')
    require(isinstance(unit, dict), 'Original WSL unit observation missing')
    if termination.get('method') == 'BOOT_CHANGED_AND_UNIT_ABSENT':
        require(raw['status'] == 'FAILED' and raw.get('reason') == 'HOST_REBOOT'
                and raw.get('effect_status') == 'UNKNOWN' and unit.get('LoadState') == 'not-found'
                and raw.get('boot_id') and termination.get('previous_boot_id') == raw['boot_id']
                and termination.get('current_boot_id') and termination['current_boot_id'] != raw['boot_id'],
                'Unconfirmed WSL reboot outcome')
        return
    unit_ended = (unit.get('LoadState') == 'loaded' and unit.get('ActiveState') in {'failed', 'inactive'}
                  and unit.get('MainPID') == '0')
    unit_absent = (unit.get('LoadState') == 'not-found'
                   and bool(raw.get('unit_identity') or raw.get('client_wait_completed') is True))
    require(termination.get('cgroup_empty') is True and (unit_ended or unit_absent),
            'Original WSL unit and cgroup release unconfirmed')


def verify(raw,binding):
    for key,expected in binding['expected'].items():
        require(raw.get(key)==expected,'Native request/result mismatch: '+key)
    if binding.get('adapter') == 'cluster-job':
        verify_cluster_terminal(raw, binding['expected'])
    limit=binding['output_limit'];require(type(limit) is int and 0<limit<=8*1024**2,'Native output limit')
    return limit
