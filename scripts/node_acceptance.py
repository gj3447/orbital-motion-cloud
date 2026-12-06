"""Publish one preinstalled owner profile after a verified, targeted canary."""
import base64
import copy
import fcntl
import json
import os
import tempfile
import time
from pathlib import Path

from . import cluster_owner, launch_pool, owner_receipt, program_launch as launch, windows_owner
from .memory_tier import read_regular
from .resource_judgment import verdict
from .placement import require


def proposed_catalog(active, candidate, name, program, authority):
    node = candidate['nodes'][name]
    require(node['authority'] == authority and node['adapter'] in {'windows-job', 'cluster-job'},
            'A pinned native owner in the declared authority is required')
    old = active['nodes'].get(name)
    if old is not None and old != node:
        require(verdict('nodes', {'discovery_only': old['adapter'] == 'connect-only',
                                  'same_owner': old['authority'] == authority and old['uid'] == node['uid']}) == 'ENROLL',
                'Existing executable owner or identity cannot be replaced by enrollment')
    enrolled = copy.deepcopy(active)
    enrolled['nodes'][name] = node
    profile = candidate['programs'][program]['profiles'][name]
    if node['adapter'] == 'cluster-job':
        enrolled['schema']='omc-program-catalog/2'
        require(node.get('physical_pool') and profile.get('require_writer_mount') is True
                and profile.get('require_write_budget') is True,
                'POSIX enrollment needs a physical pool, verified writer mount and enforced temporary budget')
    else:
        require(profile['argv'][-1] in {'sha256-stdin', 'gzip-stdin', 'python-version'},
                'Windows enrollment supports bounded hash, gzip and version canaries')
    work = enrolled['programs'][program]
    require(work['kind'] == 'batch' and work['profiles'].get(name, profile) == profile,
            'Enrollment requires an existing batch contract and cannot replace an active profile')
    work['profiles'][name] = profile
    require(enrolled == candidate, 'Candidate must add exactly the selected node/profile to the active catalog')
    return launch.validate(enrolled)


def stage(catalog_path, candidate_path, name, program, authority, node_file, profile_file):
    require(candidate_path.parent.resolve() != catalog_path.parent.resolve(),
            'Stage in a separate owner directory with its own run and snapshot files')
    active = launch.validate(launch.load(catalog_path))
    candidate = copy.deepcopy(active)
    node = json.loads(read_regular(node_file, 65536))
    profile = json.loads(read_regular(profile_file, 65536))
    if node['adapter'] == 'cluster-job':
        candidate['schema']='omc-program-catalog/2'
        profile['require_writer_mount'] = True
        profile['require_write_budget'] = True
    candidate['nodes'][name] = node
    candidate['programs'][program]['profiles'][name] = profile
    proposed_catalog(active, candidate, name, program, authority)
    candidate_path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=candidate_path.parent) as temp:
        private = Path(temp)/'catalog.json'
        launch.atomic(private, candidate)
        try:
            os.link(private, candidate_path)
        except FileExistsError:
            require(not candidate_path.is_symlink() and launch.load(candidate_path) == candidate,
                    'Another candidate already exists at this path')
    return {'status': 'STAGED', 'node': name, 'program': program, 'candidate_sha256': launch.digest(candidate),
            'catalog_published': False, 'next': 'Run the candidate program on the named node with expected stdout'}


def accept(catalog_path, candidate_path, node_name, program, authority, run_id, input_hash, output_hash, apply=False):
    require(catalog_path.parent.resolve() != candidate_path.parent.resolve(), 'Use separate active and candidate directories')
    require(launch.SHA.fullmatch(input_hash) and launch.SHA.fullmatch(output_hash), 'Expected input and stdout SHA-256 required')
    active = launch.validate(launch.load(catalog_path))
    candidate = launch.validate(launch.load(candidate_path))
    proposed_catalog(active, candidate, node_name, program, authority)
    node = candidate['nodes'][node_name]
    pool = node.get('physical_pool')
    directory = launch.run_directory(candidate_path.parent/'runs', run_id, create=False)
    run = json.loads(read_regular(directory/'run.json', 2*1024**2))
    request = run['request']
    require(run['run_id'] == run_id and run['status'] == 'SUCCEEDED' and run['node'] == node_name and
            run['execution_host_uid'] == node['uid'] and run['execution_owner'] == node['adapter'] and
            request['on'] == node_name and request['program'] == program and request['catalog_sha256'] == launch.digest(candidate)
            and request['input_sha256'] == input_hash and request.get('expected_stdout_sha256') == output_hash,
            'Canary did not verify this exact node, catalog, input and expected output')
    require(run['lifecycle']['phases']['verification']['status'] == 'VERIFIED' and
            run['stdout_sha256'] == output_hash and launch.sha(read_regular(directory/'stdout',
                candidate['programs'][program]['max_output_bytes'])) == output_hash, 'Canary stdout did not verify')
    require(run.get('native_request_binding', {}).get('schema') == 'omc-native-request-binding/1',
            'The original pre-dispatch binding is required for enrollment')
    binding = owner_receipt.from_record(run, node['adapter'], directory)
    receipt = run['owner_receipt']
    owner_receipt.verify(receipt, binding)
    require(receipt.get('key') == run_id and receipt.get('host_uid') == node['uid'] and
            receipt.get('status') == 'SUCCEEDED' and receipt.get('input_sha256') == input_hash and
            all(receipt.get(k) == node[k] for k in ('policy_sha256','python_sha256','runner_sha256')),
            'Native receipt belongs to a different owner, input or run')
    if node['adapter'] == 'windows-job':
        require(receipt.get('active_processes_after') == 0, 'Canary process release not confirmed')
    if pool:
        claim = run.get('physical_pool_claim') or {}
        require(claim.get('pool_uuid') == pool['pool_uuid'] and claim.get('id'), 'Missing canary physical pool reservation')
        with launch_pool.locked(pool):
            state = launch_pool.read_claims(pool)
            view = launch_pool.assess(pool, 0, state)
            require(view['observed_at'] > run['updated_at'] and claim['id'] not in state['claims'],
                    'Await physical owner sample and reservation release')
    verified_at = (run.get('verified_timing') or {}).get('observed_at')
    require(type(verified_at) in (float, int) and 0 <= time.time()-verified_at <= 3600, 'Canary evidence expired')
    # Re-read the actual terminal result before trusting staged files to publish a node.
    windows = node['adapter'] == 'windows-job'
    result_owner = windows_owner if windows else cluster_owner
    live = result_owner.query(node, 'show', run_id)
    limit = owner_receipt.verify(live, binding)
    require(live.get('status') == 'SUCCEEDED' and live.get('returncode') == 0 and
            live.get('task') == candidate['programs'][program]['profiles'][node_name]['argv'][-1] and
            all(live.get(k) == receipt.get(k) for k in ('host_uid','policy_sha256','runner_sha256','python_sha256','request_sha256')),
            'Live owner did not confirm the tested profile and request')
    finished = live.get('at' if windows else 'finished_at_epoch')
    require(type(finished) in (int, float) and 0 <= time.time()-finished <= 3600, 'Native canary completion expired')
    if windows:
        require(type(live.get('active_processes_after')) is int and live['active_processes_after'] == 0,
                'Live Windows process release unconfirmed')
        output = base64.b64decode(live['stdout_base64'], validate=True)
    else:
        from . import bounded_tmp
        prog = candidate['programs'][program]
        budget = bounded_tmp.limits(min(prog['max_disk_bytes'],node['max_run_bytes']),request['memory'],prog.get('max_write_inodes'))
        require(live.get('write_budget') == {**budget,'helper_sha256':bounded_tmp.fingerprint()},
                'Native canary did not confirm the selected payload write limits')
        output = live['stdout'].encode()
    require(len(output) <= limit and launch.sha(output) == output_hash, 'Live canary output differs')
    plan = launch.plan(candidate, program, on=node_name, memory=request['memory'])
    require(plan['status'] == 'READY' and plan['selected'] == node_name, 'Owner no longer admits the canary profile')
    result = {'schema': 'omc-node-acceptance/1', 'status': 'QUALIFIED', 'node': node_name,
              'host_uid': node['uid'], 'authority': authority, 'program': program, 'run_id': run_id,
              'candidate_sha256': launch.digest(candidate), 'stdout_sha256': output_hash,
              'pool_uid': pool['pool_uuid'] if pool else None, 'catalog_published': False}
    if apply:
        with catalog_path.with_suffix('.lock').open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            current = launch.load(catalog_path)
            require(0 <= time.time()-verified_at <= 3600, 'Canary evidence expired before publication')
            require(launch.load(candidate_path) == candidate and current in (active, candidate),
                    'Catalog changed during qualification')
            if current != candidate:
                launch.atomic(catalog_path, candidate)
            result.update(status='ACCEPTED', catalog_published=True)
    return result
