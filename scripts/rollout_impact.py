"""Compare outstanding launch intents with the catalog a specific installer will publish."""
import copy

from scripts import program_launch as launch


def interpreter_catalog(catalog, alias, original, executable, policy):
    """Rebind the owner's interpreter and every profile that actually invokes it."""
    result = copy.deepcopy(catalog)
    node = result['nodes'][alias]
    launch.require(node == original, 'Competing catalog update')
    for program in result['programs'].values():
        profile = program.get('profiles', {}).get(alias)
        if profile and profile['argv'][0] == original['python']:
            launch.require(profile['executable_sha256'] == original['python_sha256'],
                           'Profile has independent interpreter pin')
            profile['executable_sha256'] = executable
    node.update(python_sha256=executable, policy_sha256=policy)
    return launch.validate(result)


def feedback_catalog(catalog, alias, policy_sha256, *, runner=None, runner_sha256=None):
    """Use the same profile and node changes for preflight and publication."""
    future = copy.deepcopy(catalog)
    node = future['nodes'][alias]
    node['policy_sha256'] = policy_sha256
    if runner is not None:
        old_runner = node['runner']
        node.update(runner=runner, runner_sha256=runner_sha256)
        for program in future['programs'].values():
            profile = program.get('profiles', {}).get(alias)
            if profile and profile['argv'][1] == old_runner:
                profile['argv'][1] = runner
    feedback = future['programs'].setdefault('hoh-feedback-browser', {
        'kind': 'batch', 'memory_bytes': 3 * 1024**3, 'timeout_seconds': 1200,
        'max_disk_bytes': 2 * 1024**3, 'max_output_bytes': 8 * 1024**2, 'stdin': 'workload-data',
        'profiles': {}, 'source_ref': 'HOH:backend/docs/FEEDBACK_CONTROLS.md',
    })
    feedback['profiles'][alias] = {
        'argv': [node['python'], node['runner'], '--task', 'feedback-browser'],
        'cwd': node['state_root'], 'executable_sha256': node['python_sha256'],
    }
    return future


def feedback_impact(catalog, alias, runs, *, fix_stage_capacity=False):
    node = catalog['nodes'][alias]
    # The hashes are symbolic changed values. No candidate is installed by this comparison.
    policy_pin = launch.digest({'replaces': node['policy_sha256']})
    future = feedback_catalog(catalog, alias, policy_pin,
                              runner=node['runner'] + '.next' if fix_stage_capacity else None,
                              runner_sha256=launch.digest({'replaces': node['runner_sha256']}) if fix_stage_capacity else None)
    return catalog_change_impact(catalog, future, alias, runs)


def feedback_recovery_impact(catalog, alias, runs, observed_python):
    node = catalog['nodes'][alias]
    if observed_python == node['python_sha256']:
        return 'FEEDBACK_WORKER_UPDATE', feedback_impact(catalog, alias, runs)
    # Only the owner can publish the resulting policy. This changed digest is for comparison.
    policy = launch.digest({'replaces': node['policy_sha256'], 'python': observed_python})
    future = interpreter_catalog(catalog, alias, node, observed_python, policy)
    return 'INTERPRETER_RENEWAL', catalog_change_impact(catalog, future, alias, runs)


def catalog_change_impact(catalog, future, node_name, runs):
    current = catalog['nodes'][node_name]
    affected, uncertain, previously_mismatched = [], [], []
    require = launch.require
    require(runs.absolute().resolve() == runs.absolute(), 'Launch state must be a direct path')
    require(not runs.exists() or runs.is_dir(), 'Launch state must be a directory')
    catalog_sha256 = launch.digest(catalog)
    directories = sorted(runs.iterdir()) if runs.exists() else []
    for directory in directories:
        require(not directory.is_symlink(), 'Indirect launch directory')
        if not directory.is_dir():
            continue
        path = directory / 'run.json'
        require(not path.is_symlink(), 'Indirect launch record')
        if not path.exists():
            continue
        require(path.is_file(), 'Launch record must be a regular file')
        require(path.stat().st_size <= 4 * 1024**2, 'Oversized launch record')
        record = launch.load(path)
        run_id, status = record['run_id'], record['status']
        require(record['schema'] == 'omc-program-run/1' and
                launch.NAME.fullmatch(run_id) and path.parent.name == run_id, 'Unexpected launch record')
        if status in {'SUCCEEDED', 'FAILED', 'CANCELLED'}:
            continue
        if status != 'WAITING' and (record.get('node') == node_name or
                                    record.get('execution_host_uid') == current['uid']):
            uncertain.append(run_id)
            continue
        request = record['request']
        program, on = request['program'], request.get('on')
        p = catalog['programs'].get(program)
        if not p or p['kind'] != 'batch' or (on and on not in p['profiles']):
            continue

        previous_binding = launch.execution_binding(catalog, program, on)
        future_binding = launch.execution_binding(future, program, on)
        if previous_binding == future_binding and 'binding_schema' in request:
            continue
        latest = {**request, 'program_sha256': launch.digest(p), 'catalog_sha256': catalog_sha256,
                  'binding_schema': 'omc-launch-intent/2', 'execution_binding_sha256': previous_binding}
        if not launch.same_intent(request, latest):
            previously_mismatched.append(run_id)
            continue
        if status == 'WAITING':
            affected.append(run_id)
        else:
            uncertain.append(run_id)
    return {'node': node_name, 'status': 'PENDING_REQUESTS' if affected or uncertain else 'CLEAR_AT_OBSERVATION',
            'affected_waiting': affected, 'unsettled': uncertain,
            'already_mismatched': previously_mismatched,
            'scope': 'PROSPECTIVE_LOCAL_REQUEST_IMPACT; OWNER_STATE_NOT_CHECKED'}
