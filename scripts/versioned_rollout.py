"""Route an explicit launch ID to one of two enrolled cluster-runner revisions."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import subprocess
import sys

from . import cluster_owner
from . import program_launch as launch


def matches_request(catalog, name, request):
    if request.get('program_sha256') != launch.digest(catalog['programs'][name]):
        return False
    if 'binding_schema' not in request:
        return request.get('catalog_sha256') == launch.digest(catalog)
    return (request['binding_schema'] == 'omc-launch-intent/2' and
            request.get('execution_binding_sha256') == launch.execution_binding(catalog, name, request.get('on')))


def select(previous, current, root, name, key, node):
    """Select locally from persisted intent. An absent record is the only new request."""
    launch.token(key)
    launch.require(root.resolve() == root and root.is_dir(), 'Existing direct launch state root required')
    for catalog in (previous, current):
        program = catalog['programs'].get(name, {})
        owner = catalog['nodes'].get(node, {})
        launch.require(program.get('kind') == 'batch' and node in program['profiles'] and
                       owner.get('adapter') == 'cluster-job' and owner.get('authority') == 'Dimension Walker',
                       'Both catalogs must enroll this personal cluster program and route')
    same_catalog = launch.digest(previous) == launch.digest(current)
    if not same_catalog:
        old, new = previous['nodes'][node], current['nodes'][node]
        launch.require(old['uid'] == new['uid'] and old.get('physical_host_uid') and
                       old['physical_host_uid'] == new.get('physical_host_uid') and
                       old['runner_sha256'] != new['runner_sha256'], 'Expected two runner revisions on one physical owner')
    directory = root / key
    if not directory.exists() and not directory.is_symlink():
        launch.require(not same_catalog, 'Expected two runner revisions on one physical owner')
        return 'current', None
    record = launch.saved_run_record(launch.run_directory(root, key, create=False))
    request = record['request']
    launch.require(record.get('schema') == 'omc-program-run/1' and record.get('run_id') == key and
                   request.get('program') == name and request.get('on') in (None, node) and
                   record.get('node') in (None, node), 'Existing request has a different route, ID or program')
    if same_catalog:
        launch.require(request.get('catalog_sha256') == launch.digest(current) and
                       matches_request(current, name, request),
                       'Current catalog does not match the original request')
        return 'current', record
    matches = [label for label, catalog in (('previous', previous), ('current', current))
               if matches_request(catalog, name, request)]
    launch.require(len(matches) == 1, 'No unique enrolled revision matches the original request')
    return matches[0], record


def previous_for_record(current, root, key, record=None):
    """Use the recorded immutable catalog when an explicit previous file is omitted."""
    if record is None:
        record = launch.saved_run_record(launch.run_directory(root, key, create=False))
    request = record.get('request')
    launch.require(isinstance(request, dict) and isinstance(request.get('catalog_sha256'), str) and
                   launch.SHA.fullmatch(request['catalog_sha256']),
                   'Existing request has no catalog digest')
    if request['catalog_sha256'] == launch.digest(current):
        return current, None
    previous, path = launch.load_catalog_snapshot(launch.snapshot_state_for_runs(root), request['catalog_sha256'])
    return previous, path


REVIEW_NODE_FIELDS = ('uid', 'adapter', 'authority', 'physical_host_uid',
                      'policy_sha256', 'runner_sha256', 'python_sha256')
REVIEW_PROFILE_FIELDS = ('argv', 'cwd', 'executable_sha256', 'storage_profile')


def _review_binding(catalog, name, node, request):
    """Describe a catalog binding without making it eligible for execution."""
    program = catalog['programs'].get(name)
    owner = catalog['nodes'].get(node)
    if not isinstance(program, dict) or not isinstance(owner, dict):
        return {'status': 'PROGRAM_OR_NODE_UNAVAILABLE'}
    profile = program.get('profiles', {}).get(node)
    if not isinstance(profile, dict):
        return {'status': 'PROFILE_UNAVAILABLE'}
    try:
        binding = launch.execution_binding(catalog, name, request.get('on'))
    except (KeyError, TypeError, ValueError) as error:
        return {'status': 'BINDING_UNAVAILABLE', 'reason': str(error)[:200]}
    return {
        'status': 'READABLE',
        'catalogSha256': launch.digest(catalog),
        'programSha256': launch.digest(program),
        'executionBindingSha256': binding,
        'requestMatches': matches_request(catalog, name, request),
        'node': {field: owner.get(field) for field in REVIEW_NODE_FIELDS},
        'profile': {field: profile.get(field) for field in REVIEW_PROFILE_FIELDS if field in profile},
        'nodePin': launch.digest({field: owner.get(field) for field in REVIEW_NODE_FIELDS}),
        'profilePin': launch.digest({field: profile.get(field) for field in REVIEW_PROFILE_FIELDS if field in profile}),
    }


def _review_difference(previous, current):
    if previous.get('status') != 'READABLE' or current.get('status') != 'READABLE':
        return {'status': 'UNAVAILABLE'}
    changed = {
        group: [field for field in values
                if previous[group].get(field) != current[group].get(field)]
        for group, values in (('node', REVIEW_NODE_FIELDS), ('profile', REVIEW_PROFILE_FIELDS))
    }
    changed = {group: fields for group, fields in changed.items() if fields}
    if previous['programSha256'] != current['programSha256']:
        changed['program'] = ['programSha256']
    same = previous['executionBindingSha256'] == current['executionBindingSha256']
    return {'status': 'SAME' if same else 'CHANGED', 'fields': changed}


def _review_input(previous, name, directory, request, input_path):
    if request.get('input_present') is False and input_path is None:
        return {'status': 'NOT_REQUIRED' if request.get('input_sha256') == launch.sha(b'') else 'MISMATCH'}
    if request.get('input_present') is not True:
        return {'status': 'UNVERIFIED_INPUT_CONTRACT'}
    source = Path(input_path).absolute() if input_path is not None else directory / 'input'
    if not source.is_file() or source.is_symlink():
        return {'status': 'MISSING_INPUT_SNAPSHOT', 'path': str(source)}
    try:
        data = launch.workload_input(previous['programs'][name], source)
    except (OSError, TypeError, ValueError) as error:
        return {'status': 'INPUT_UNREADABLE', 'path': str(source), 'reason': str(error)[:200]}
    actual = launch.sha(data)
    return {'status': 'MATCH' if actual == request.get('input_sha256') else 'MISMATCH',
            'path': str(source), 'sha256': actual, 'expectedSha256': request.get('input_sha256')}


def _review_preflight(catalog, name, node, request, expected_uid):
    owner = catalog['nodes'].get(node)
    if (not isinstance(owner, dict) or owner.get('uid') != expected_uid or
            owner.get('adapter') != 'cluster-job' or owner.get('authority') != 'Dimension Walker'):
        return {'status': 'OWNER_IDENTITY_MISMATCH'}
    try:
        value = launch.plan(catalog, name, request.get('memory'), on=node, prefer=request.get('prefer', 'auto'))
        launch.require(value.get('reservation_created') is False, 'Review preflight created a reservation')
        return {'status': 'READ', 'plan': value}
    except (OSError, KeyError, TypeError, ValueError, subprocess.SubprocessError) as error:
        return {'status': 'REJECTED', 'reason': str(error)[:240]}


def review(current, root, name, key, node, *, previous_path=None, input_path=None, probe_owner=False):
    """Read one exact request and its two catalog contexts without dispatching it."""
    result = {'schema': 'omc-rollout-review/1', 'runId': key, 'program': name, 'node': node,
              'runtimeEffects': False}
    try:
        directory = launch.run_directory(root, key, create=False)
        record = launch.saved_run_record(directory)
        request = record.get('request')
        launch.require(record.get('schema') == 'omc-program-run/1' and record.get('run_id') == key and
                       isinstance(request, dict) and request.get('program') == name and
                       request.get('on') in (None, node) and record.get('node') in (None, node),
                       'Existing request has a different route, ID or program')
    except (OSError, KeyError, TypeError, ValueError) as error:
        return {**result, 'status': 'UNVERIFIED_RECORD', 'reason': str(error)[:240]}

    result['record'] = {
        'status': record.get('status'),
        'executionStarted': record.get('execution_started'),
        'admissionRefused': record.get('admission_refused') or record.get('reason'),
        'requestCatalogSha256': request.get('catalog_sha256'),
        'inputPresent': request.get('input_present'),
        'inputSha256': request.get('input_sha256'),
    }
    status = record.get('status')
    if status in {'UNKNOWN', 'START_INTENT'}:
        result['nextAction'] = 'RECONCILE_SAME_ID_REQUIRED'
    elif status in {'SUCCEEDED', 'FAILED', 'CANCELLED'}:
        result['nextAction'] = 'TERMINAL_READ_ONLY'
    elif status == 'WAITING':
        result['nextAction'] = 'WAITING_READ_ONLY'
        plan = record.get('plan', {})
        wait_kind = 'UNCONFIRMED_START_STATE'
        if not record.get('owner_receipt') and not record.get('transport_error') and record.get('execution_started') is not True:
            if record.get('execution_started') is False and record.get('admission_refused'):
                wait_kind = 'RECORDED_NATIVE_PRESTART_REFUSAL'
            elif plan.get('status') == 'WAITING' and plan.get('selected') is None:
                wait_kind = 'PLANNER_HELD_BEFORE_DISPATCH'
        result['record']['waitingEvidence'] = wait_kind
    else:
        result['nextAction'] = 'UNRECOGNIZED_STATE'

    try:
        if previous_path is None:
            previous, snapshot = previous_for_record(current, root, key, record)
            result['originalCatalog'] = {'source': 'RECORDED_SNAPSHOT' if snapshot else 'EXACT_CURRENT_CATALOG',
                                         **({'path': str(snapshot)} if snapshot else {})}
        else:
            previous = launch.validate(launch.load(previous_path))
            launch.require(launch.digest(previous) == request.get('catalog_sha256'),
                           'Explicit previous catalog digest differs from the original request')
            result['originalCatalog'] = {'source': 'EXPLICIT', 'path': str(previous_path.absolute())}
    except (OSError, KeyError, TypeError, ValueError) as error:
        return {**result, 'status': 'UNVERIFIED_ORIGINAL_CATALOG', 'reason': str(error)[:240]}

    original = _review_binding(previous, name, node, request)
    candidate = _review_binding(current, name, node, request)
    result['originalCatalog'].update(binding=original)
    result['currentCatalog'] = {'binding': candidate}
    result['bindingDifference'] = _review_difference(original, candidate)
    result['input'] = _review_input(previous, name, directory, request, input_path)
    try:
        original_owner = launch.original_node(previous, record)
        result['originalOwner'] = {'uid': original_owner['uid'], 'adapter': original_owner['adapter']}
    except (KeyError, TypeError, ValueError) as error:
        result['originalOwner'] = {'status': 'UNVERIFIED', 'reason': str(error)[:200]}

    if status == 'WAITING':
        if result['record']['waitingEvidence'] == 'UNCONFIRMED_START_STATE':
            result['nextAction'] = 'RECONCILE_SAME_ID_REQUIRED'
        elif original.get('requestMatches') is not True:
            result['nextAction'] = 'VERIFY_ORIGINAL_BINDING'
        elif result['input']['status'] not in {'MATCH', 'NOT_REQUIRED'}:
            result['nextAction'] = 'RECOVER_ORIGINAL_INPUT'
        elif candidate.get('requestMatches') is not True:
            result['nextAction'] = 'PRESERVE_ORIGINAL_ROUTE_OR_OBTAIN_OWNER_REPLAN'
        else:
            result['nextAction'] = 'RECHECK_ORIGINAL_ADMISSION'

    if probe_owner:
        owner = result['originalOwner']
        if status != 'WAITING' or result['nextAction'] == 'RECONCILE_SAME_ID_REQUIRED':
            result['preflight'] = {'status': 'NOT_A_WAITING_REQUEST'}
        elif original.get('requestMatches') is not True or result['input']['status'] not in {'MATCH','NOT_REQUIRED'}:
            result['preflight'] = {'status': 'ORIGINAL_INTENT_UNVERIFIED'}
        elif owner.get('status') == 'UNVERIFIED':
            result['preflight'] = {'status': 'OWNER_IDENTITY_UNVERIFIED'}
        else:
            old_plan = _review_preflight(previous, name, node, request, owner['uid'])
            result['preflight'] = {
                'original': old_plan,
                'current': old_plan if launch.digest(previous) == launch.digest(current)
                           else _review_preflight(current, name, node, request, owner['uid']),
            }
    result['status'] = 'REVIEWED'
    return result


def shared_scope(previous, current, node):
    scopes = []
    for catalog in (previous, current):
        owner = catalog['nodes'][node]
        status = cluster_owner.query(owner)
        cluster_owner.verify(owner, status)
        cluster_owner.require_fresh_observation(status)
        scope = status.get('rollout_scope_sha256')
        launch.require(type(status.get('rollout_guard_version')) is int and status['rollout_guard_version'] == 1 and
                       status.get('ledger_scope_schema') == 'omc-cluster-ledger-scope/1' and
                       isinstance(scope, str) and launch.SHA.fullmatch(scope), 'Fresh guard-capable owner ledger required')
        scopes.append(scope)
    launch.require(scopes[0] == scopes[1], 'Runner revisions have different owner ledgers or admission limits')
    return scopes[0]


def dispatch(previous, current, root, name, key, node, input_path=None, *, new_request=False,
             memory=None, expected_stdout_sha256=None):
    launch.require(launch.digest(previous) != launch.digest(current),
                   'rollout run requires two distinct enrolled revisions')
    revision, record = select(previous, current, root, name, key, node)
    launch.require(record is not None or new_request, 'Unknown request ID; a separate new request requires --new-request')
    launch.require(not new_request or revision == 'current', 'Existing request belongs to the previous runner')
    catalog = previous if revision == 'previous' else current
    request = record['request'] if record else {}
    directory = root / key
    if record:
        launch.require(memory is None or memory == request.get('memory'), 'Memory differs from original request')
        launch.require(expected_stdout_sha256 is None or expected_stdout_sha256 == request.get('expected_stdout_sha256'),
                       'Output contract differs from original request')
        if input_path is not None:
            data = launch.workload_input(catalog['programs'][name], input_path)
            launch.require(request['input_present'] and launch.sha(data) == request['input_sha256'], 'Original input differs')
    if record and record['status'] != 'WAITING':
        # A concurrent reconciliation may already have finished. Re-read under the same launch lock.
        with launch.run_lock(directory / '.lock'):
            locked_revision, record = select(previous, current, root, name, key, node)
            launch.require(locked_revision == revision and record is not None, 'Run binding changed before reconciliation')
            if record['status'] in ('UNKNOWN', 'START_INTENT'):
                owner = launch.original_node(catalog, record)
                record = cluster_owner.reconcile(owner, record, directory)
                launch.save_reconciled(directory / 'run.json', record)
                action = 'RECONCILE'
            else:
                launch.require(record['status'] in ('SUCCEEDED', 'FAILED', 'CANCELLED'), 'Unrecognized run state')
                action = 'REPLAY'
        return {'revision': revision, 'action': action, 'record': record}

    scope = shared_scope(previous, current, node)
    if record and input_path is None and request['input_present']:
        input_path = directory / 'input'
        launch.require(input_path.is_file() and not input_path.is_symlink(),
                       'Waiting request needs its original input bytes')

    def plan_on_owner(planning, program, required_memory, on, prefer):
        launch.require(node in planning['programs'][program]['profiles'], 'Original route is deferred')
        decision = launch.plan(planning, program, required_memory, on, prefer, admission_label=launch.owner_label(key))
        launch.require(decision['selected'] in (node, None), 'Original placement selected a different node')
        return decision

    result = launch.run(catalog, name, root, key, input_path, request.get('memory', memory),
                        request.get('on', node), request.get('prefer', 'auto'), planner=plan_on_owner,
                        expected_input_sha256=request.get('input_sha256'), timing_runs=request.get('timing_run_ids', ()),
                        expected_stdout_sha256=request.get('expected_stdout_sha256', expected_stdout_sha256),
                        plan_ticket=record.get('consumed_plan_ticket') if record else None, rollout_scope_sha256=scope)
    return {'revision': revision, 'action': 'REPLAY' if result.get('replayed') else 'RUN', 'record': result}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('select', 'run', 'review'))
    parser.add_argument('program')
    parser.add_argument('--id', required=True)
    parser.add_argument('--on', required=True)
    parser.add_argument('--previous-catalog', type=Path)
    parser.add_argument('--catalog', type=Path, default=launch.DEFAULT)
    parser.add_argument('--input', type=Path)
    parser.add_argument('--memory', type=launch.size)
    parser.add_argument('--expected-stdout-sha256')
    parser.add_argument('--new-request', action='store_true', help='Allow creation of an independent request on the current runner')
    parser.add_argument('--probe-owner', action='store_true',
                        help='Read original and current owner preflight plans without reserving or dispatching')
    args = parser.parse_args(argv)
    try:
        launch.require(not args.probe_owner or args.action == 'review', '--probe-owner requires review')
        current = launch.validate(launch.load(args.catalog))
        root = args.catalog.absolute().parent / 'runs'
        if args.action == 'review':
            launch.require(not args.new_request and args.expected_stdout_sha256 is None and args.memory is None,
                           'Review accepts only an optional original input and owner probe')
            result = review(current, root, args.program, args.id, args.on,
                            previous_path=args.previous_catalog, input_path=args.input,
                            probe_owner=args.probe_owner)
            result['currentCatalogPath'] = str(args.catalog.absolute())
            print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))
            return 0
        if args.previous_catalog is None:
            launch.require(not args.new_request, 'A new request requires --previous-catalog')
            previous, snapshot_path = previous_for_record(current, root, args.id)
        else:
            previous = launch.validate(launch.load(args.previous_catalog))
            snapshot_path = None
        common = (previous, current, root, args.program, args.id, args.on)
        if args.action == 'select':
            launch.require(not args.new_request and args.input is None and args.memory is None and not args.probe_owner and
                           args.expected_stdout_sha256 is None, 'Execution options require the run command')
            revision, record = select(*common)
            result = {'revision': revision, 'run_id': args.id, 'status': record['status'] if record else 'NEW',
                      **({'previous_catalog_snapshot': str(snapshot_path)} if snapshot_path else {})}
            exit_code = 0
        else:
            result = dispatch(*common, args.input, new_request=args.new_request, memory=args.memory,
                              expected_stdout_sha256=args.expected_stdout_sha256)
            exit_code = {'SUCCEEDED': 0, 'WAITING': 3, 'UNKNOWN': 4, 'START_INTENT': 4}.get(result['record']['status'], 1)
        print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))
        return exit_code
    except (OSError, KeyError, TypeError, ValueError, subprocess.SubprocessError) as error:
        print(json.dumps({'status': 'REJECTED', 'reason': str(error)[:400]}, ensure_ascii=False), file=sys.stderr)
        return 2
