"""Route an explicit launch ID to one of two enrolled cluster-runner revisions."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import subprocess
import sys

from . import cluster_owner
from . import program_launch as launch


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
    directory = root / key
    if not directory.exists() and not directory.is_symlink():
        old, new = previous['nodes'][node], current['nodes'][node]
        launch.require(old['uid'] == new['uid'] and old.get('physical_host_uid') and
                       old['physical_host_uid'] == new.get('physical_host_uid') and
                       old['runner_sha256'] != new['runner_sha256'], 'Expected two runner revisions on one physical owner')
        return 'current', None
    record = launch.saved_run_record(launch.run_directory(root, key, create=False))
    request = record['request']
    launch.require(record.get('schema') == 'omc-program-run/1' and record.get('run_id') == key and
                   request.get('program') == name and request.get('on') in (None, node) and
                   record.get('node') in (None, node), 'Existing request has a different route, ID or program')
    if launch.digest(previous) == launch.digest(current):
        launch.require(request.get('catalog_sha256') == launch.digest(current) and
                       request.get('program_sha256') == launch.digest(current['programs'][name]) and
                       request.get('execution_binding_sha256') == launch.execution_binding(current, name, request['on']),
                       'Current catalog does not match the original request')
        return 'current', record
    old, new = previous['nodes'][node], current['nodes'][node]
    launch.require(old['uid'] == new['uid'] and old.get('physical_host_uid') and
                   old['physical_host_uid'] == new.get('physical_host_uid') and
                   old['runner_sha256'] != new['runner_sha256'], 'Expected two runner revisions on one physical owner')
    matches = []
    for label, catalog in (('previous', previous), ('current', current)):
        if request.get('binding_schema') == 'omc-launch-intent/2':
            matched = request.get('execution_binding_sha256') == launch.execution_binding(catalog, name, request['on'])
        else:
            matched = 'binding_schema' not in request and request.get('catalog_sha256') == launch.digest(catalog)
        if matched and request.get('program_sha256') == launch.digest(catalog['programs'][name]):
            matches.append(label)
    launch.require(len(matches) == 1, 'No unique enrolled revision matches the original request')
    original_catalog = previous if matches[0] == 'previous' else current
    launch.require(request.get('catalog_sha256') == launch.digest(original_catalog),
                   'Selected catalog digest differs from the original request')
    return matches[0], record


def previous_for_record(current, root, key):
    """Use the recorded immutable catalog when an explicit previous file is omitted."""
    directory = launch.run_directory(root, key, create=False)
    record = launch.saved_run_record(directory)
    request = record.get('request')
    launch.require(isinstance(request, dict) and isinstance(request.get('catalog_sha256'), str) and
                   launch.SHA.fullmatch(request['catalog_sha256']),
                   'Existing request has no catalog digest')
    if request['catalog_sha256'] == launch.digest(current):
        return current, None
    previous, path = launch.load_catalog_snapshot(root.parent, request['catalog_sha256'])
    return previous, path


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
    parser.add_argument('action', choices=('select', 'run'))
    parser.add_argument('program')
    parser.add_argument('--id', required=True)
    parser.add_argument('--on', required=True)
    parser.add_argument('--previous-catalog', type=Path)
    parser.add_argument('--catalog', type=Path, default=launch.DEFAULT)
    parser.add_argument('--input', type=Path)
    parser.add_argument('--memory', type=launch.size)
    parser.add_argument('--expected-stdout-sha256')
    parser.add_argument('--new-request', action='store_true', help='Allow creation of an independent request on the current runner')
    args = parser.parse_args(argv)
    try:
        current = launch.validate(launch.load(args.catalog))
        root = args.catalog.absolute().parent / 'runs'
        if args.previous_catalog is None:
            launch.require(not args.new_request, 'A new request requires --previous-catalog')
            previous, snapshot_path = previous_for_record(current, root, args.id)
        else:
            previous = launch.validate(launch.load(args.previous_catalog))
            snapshot_path = None
        common = (previous, current, root, args.program, args.id, args.on)
        if args.action == 'select':
            launch.require(not args.new_request and args.input is None and args.memory is None and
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
