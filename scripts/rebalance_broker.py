#!/usr/bin/env python3
"""Run OMC's bounded placement proposer through the owner's shared resource broker.

This executes a real, registered inference job.  The model selects a candidate
ID; it cannot dispatch a placement or edit graph/HSWM state.  Submit, atomic
reservation/dispatch, reconcile and cancel remain with the live Dashboard broker.
"""
import argparse
import copy
import hashlib
import itertools
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time

try:
    from . import rebalance
    from . import rebalance_learning as learning
    from . import rebalance_finalize as feedback_state
    from .placement import Refused, atomic, canonical, digest, load, require
    from .rebalance_runtime import locked
except ImportError:
    import rebalance
    import rebalance_learning as learning
    import rebalance_finalize as feedback_state
    from placement import Refused, atomic, canonical, digest, load, require
    from rebalance_runtime import locked

TEMPLATE = 'omc-placement-proposal/v1'
INPUT_SCHEMA = 'omc-placement-proposal-input/1'
RESULT_SCHEMA = 'omc-placement-proposal-result/1'
TERMINAL = {'SUCCEEDED', 'FAILED', 'CANCELLED', 'REJECTED'}
OWNER_FILES = ('scripts/resource_broker.py', 'scripts/resource_remote.py',
               'scripts/resource_remote_controller.py', 'scripts/resource_remote_worker.py',
               'scripts/resource_remote_proposal.py', 'scripts/resource_runner.py',
               'scripts/resource_health.py', 'scripts/resource_workloads.py',
               'scripts/resource_planner.py', 'scripts/fleet.py',
               'scripts/shared_storage.py', 'graph/hosts.json', 'graph/resource-policy.json')


def verify_shared_owner(root):
    """Follow the live owner, rather than creating a second empty ledger in a clone."""
    result = subprocess.run(['systemctl', '--user', 'show', 'resource-dispatch.service',
                             'resource-observe.service', '--property=WorkingDirectory', '--value'],
                            capture_output=True, text=True, timeout=5)
    roots = [row.strip() for row in result.stdout.splitlines() if row.strip()]
    require(result.returncode == 0 and len(roots) == 2 and all(Path(row).resolve() == Path(root).resolve() for row in roots),
            'Selected checkout is not the live shared broker owner; refusing a separate reservation ledger')


def pins(root):
    root = Path(root)
    require(root.is_absolute() and root.resolve() == root, 'Direct owner checkout required')
    result = {}
    for name in OWNER_FILES:
        path = root / name
        require(path.is_file() and not path.is_symlink(), 'Missing registered owner implementation')
        result[name] = hashlib.sha256(path.read_bytes()).hexdigest()
    return result


def owner_call(root, *args, timeout=55, max_output_bytes=2*1024**2):
    # No shell, no AI argv, and no alternative state directory. Every OMC job
    # shares the real owner's default reservation ledger with its other jobs.
    verify_shared_owner(root)
    require(type(max_output_bytes) is int and 0 < max_output_bytes <= 8*1024**2, 'Owner output bound invalid')
    result = subprocess.run([sys.executable, str(Path(root) / 'scripts/resource_broker.py'), *args],
                            cwd=root, capture_output=True, timeout=timeout,
                            env={k: v for k, v in os.environ.items() if k != 'METAHUMOTONIC_SHARED_ROOT'})
    require(len(result.stdout) <= max_output_bytes and len(result.stderr) <= 65536, 'Owner output exceeds bound')
    require(result.returncode == 0, 'Owner broker refused: ' + result.stderr.decode(errors='replace')[-1500:])
    return json.loads(result.stdout)


def context_digest(registry, state, observations, history, knowledge_context=None):
    value = {'registry': digest(registry), 'state': digest(state),
             'observations': {uid: digest(row) for uid, row in observations.items()},
             'history': digest(history)}
    # Preserve existing decision identities when research context is absent.
    if knowledge_context is not None:
        value['knowledge_context'] = digest(knowledge_context)
    return digest(value)


def knowledge_summary(context):
    """Accept only the compact, typed graph projection for the existing prompt."""
    try:
        from . import rebalance_knowledge
    except ImportError:
        import rebalance_knowledge
    return copy.deepcopy(rebalance_knowledge.validate_context(context))


def prepare(registry, state, observations, service_uid, gpu_uuid, history=None, now=None, *, with_knowledge=False):
    """Build a bounded candidate menu from registered and independently checked slots."""
    history = learning.empty_history() if history is None else history
    now = time.time() if now is None else now
    require(type(with_knowledge) is bool, 'Knowledge selection must be explicit')
    knowledge_context = None
    if with_knowledge:
        try:
            from . import rebalance_knowledge
        except ImportError:
            import rebalance_knowledge
        knowledge_context = rebalance_knowledge.proposer_context(rebalance_knowledge.load_checked())
    # Validation also checks preserved native USL graph and owner HSWM read-set.
    current = rebalance.make_plan(registry, state, observations, history, now=now)
    count = 1
    for work in registry['workloads']:
        count *= len(work['profiles'])
    require(count <= rebalance.MAX_ASSIGNMENTS, 'Candidate preparation search bound exceeded')
    candidates = {'candidate:keep': copy.deepcopy(state['placements'])}
    metrics = {'candidate:keep': {'objective_ms': current['baseline_objective_ms'], 'moves': 0}}
    alternatives, rejected = [], {}
    ids = [work['uid'] for work in registry['workloads']]
    for values in itertools.product(*(work['profiles'] for work in registry['workloads'])):
        assignment = dict(zip(ids, map(rebalance.slot, values)))
        if assignment == state['placements']:
            continue
        try:
            value = rebalance.validate_assignment(registry, state, observations, assignment, history, now)
            alternatives.append((value['objective_ms'], digest(assignment), assignment, value))
        except Refused as error:
            rejected[str(error)] = rejected.get(str(error), 0) + 1
    for index, (_, _, assignment, value) in enumerate(sorted(alternatives, key=lambda row: row[:2])[:3], 1):
        uid = 'candidate:move-' + str(index)
        candidates[uid] = assignment
        metrics[uid] = {'objective_ms': round(value['objective_ms'], 3), 'moves': len(value['moves']),
                        'transfer_bytes': value['transfer_bytes']}
        if 'disk' in value:
            metrics[uid]['tightest_disk_remaining_bytes'] = min(
                pool['remaining_bytes'] for pool in value['disk']['pools'].values())
    context = context_digest(registry, state, observations, history, knowledge_context)
    hardware = {'host_count': len(registry['hosts']), 'workload_count': len(registry['workloads']),
                'unknown_or_rejected_paths': sum(rejected.values()), 'current_decision': current['status'],
                'baseline_constraint_violations': len(current['baseline_policy_violations'])}
    for host in registry['hosts']:
        uid, obs = host['uid'], observations[host['uid']]
        for key in ('capacity_millicores', 'available_millicores'):
            hardware[uid + '.cpu_' + key] = obs['cpu'].get(key, 'UNKNOWN')
        hardware[uid + '.memory_available_bytes'] = obs['memory'].get('available_bytes', 'UNKNOWN')
        hardware[uid + '.memory_topology'] = host['memory_topology']
        for resource in ('cpu', 'memory'):
            hardware[uid + '.' + resource + '_admission'] = obs.get('admission', {}).get(resource, 'UNKNOWN')
        hardware[uid + '.registered_measured_links'] = len(obs.get('topology', {}).get('links', []))
        for index, gpu in enumerate(obs.get('gpus', [])[:2]):
            # Index is only a summary key; device identity remains its UUID.
            prefix = uid + '.gpu' + str(index)
            hardware[prefix + '_uuid'] = gpu.get('uuid', 'UNKNOWN')
            hardware[prefix + '_available_bytes'] = gpu.get('available_bytes', 'UNKNOWN')
            hardware[prefix + '_allocation_state'] = gpu.get('allocation_state', 'UNKNOWN')
    if knowledge_context is not None:
        hardware.update(knowledge_summary(knowledge_context))
    require(len(hardware) <= 64 and all(len(key) <= 96 for key in hardware),
            'Hardware summary exceeds owner key budget')
    value = {'schema': INPUT_SCHEMA, 'uuid': gpu_uuid, 'service_uid': service_uid,
             'context_digest': context, 'hardware_summary': hardware,
             'candidates': [{'id': uid, 'summary': metrics[uid]} for uid in candidates]}
    require(len(canonical(value)) <= 4096, 'Bounded inference input exceeds 4 KiB')
    bundle = {'schema': 'omc-rebalance-proposer-bundle/1', 'input': value, 'candidates': candidates,
              'registry': registry, 'state': state, 'observations': observations, 'history': history,
              'semantic_context_digest': digest(state['semantic_context']), 'rejected_candidates': rejected,
              'created_at_epoch': now}
    if knowledge_context is not None:
        bundle['knowledge_context'] = knowledge_context
    bundle['bundle_digest'] = digest(bundle)
    require(len(canonical(bundle)) <= 2*1024**2, 'Proposer context bundle exceeds bound')
    return bundle


def validate_bundle(bundle):
    require(bundle.get('schema') == 'omc-rebalance-proposer-bundle/1', 'Unknown proposer bundle')
    require(bundle.get('bundle_digest') == digest({k: v for k, v in bundle.items() if k != 'bundle_digest'}),
            'Proposer bundle changed')
    knowledge_context = bundle.get('knowledge_context')
    require(bundle['input']['context_digest'] == context_digest(bundle['registry'], bundle['state'], bundle['observations'], bundle['history'], knowledge_context),
            'Inference context changed')
    expected_summary = {} if knowledge_context is None else knowledge_summary(knowledge_context)
    actual_summary = {key: value for key, value in bundle['input']['hardware_summary'].items()
                      if key.startswith('knowledge.')}
    require(actual_summary == expected_summary, 'Knowledge prompt context changed')
    require(bundle['semantic_context_digest'] == digest(bundle['state']['semantic_context']), 'Semantic binding context changed')
    require({row['id'] for row in bundle['input']['candidates']} == set(bundle['candidates']), 'Candidate menu changed')


def consume(bundle, job, now=None):
    """Validate actual owner evidence, then independently evaluate the AI choice."""
    validate_bundle(bundle)
    require(job.get('state') == 'SUCCEEDED' and job.get('reservation_active') is False, 'Owner job is not verified terminal success')
    require(job.get('run_id') and job.get('reservation_id'), 'Missing actual owner reservation/run identity')
    spec, runner = job['spec'], job['runner']
    require(spec['template'] == TEMPLATE and runner.get('termination_confirmed') is True, 'Unconfirmed inference termination')
    require(runner.get('spec') == spec and runner.get('run_id') == job['run_id'], 'Owner run/spec mismatch')
    source, receipt = spec['input'], runner['receipt']
    raw = source['input_inline'].encode()
    require(len(raw) <= 4096 and source['sha256'] == hashlib.sha256(raw).hexdigest() and source['size_bytes'] == len(raw),
            'Inference input pin mismatch')
    require(json.loads(raw) == bundle['input'], 'Owner executed a different decision context')
    require(receipt.get('run_id') == job['run_id'] and receipt.get('code_sha256') == spec['code_sha256'] and
            receipt.get('sha256') == source['sha256'] and receipt.get('size_bytes') == source['size_bytes'] and
            receipt.get('input') == source and receipt.get('limits_verified') is True and
            receipt.get('spec_sha256') == hashlib.sha256(json.dumps(spec, sort_keys=True, separators=(',', ':')).encode()).hexdigest(),
            'Owner worker evidence mismatch')
    result = receipt['workload']
    require(result.get('schema') == RESULT_SCHEMA and result.get('verified') is True, 'Unverified model result')
    require(result['context_digest'] == bundle['input']['context_digest'] and result['candidate_id'] in bundle['candidates'],
            'Model selected an unregistered/stale candidate')
    service = spec.get('service', {})
    require(service.get('service_uid') == bundle['input']['service_uid'], 'Different registered inference service')
    require(all(result.get(key) == service.get(key) and service.get(key) is not None for key in
                ('model_id', 'service_uid', 'container_id', 'container_started_at', 'boot_id', 'registration_digest')),
            'Owner service identity evidence mismatch')
    require(re.fullmatch('[a-f0-9]{64}', str(result.get('prompt_sha256', ''))) is not None,
            'Missing inference prompt pin')
    rebalance.integer(result.get('completion_tokens'), 'verified completion token count', 0, service['max_tokens'])
    rebalance.number(result['duration_ms'], 'measured inference duration', 0.000001, 30000)
    proposal = {'schema': 'omc-rebalance-proposal/1', 'state_digest': digest(bundle['state']),
                'registry_digest': digest(bundle['registry']), 'semantic_context_digest': bundle['semantic_context_digest'],
                'placements': bundle['candidates'][result['candidate_id']]}
    # Time-consuming inference may make source observations stale. A real GPU
    # success does not authorize a stale placement: make_plan must still reject.
    plan = rebalance.make_plan(bundle['registry'], bundle['state'], bundle['observations'],
                              bundle['history'], proposal, now)
    return {'schema': 'omc-rebalance-proposer-result/1', 'status': 'VERIFIED',
            'job_id': job['job_id'], 'run_id': job['run_id'], 'reservation_id': job['reservation_id'],
            'candidate_id': result['candidate_id'], 'inference_duration_ms': result['duration_ms'],
            'model_id': result['model_id'], 'context_digest': result['context_digest'],
            'semantic_context_digest': bundle['semantic_context_digest'], 'plan': plan,
            'inference_executed': True, 'placement_executed': False,
            'learning_scope': 'PROPOSER_LATENCY; NOT_WORKLOAD_SERVICE_TIME'}


def run(root, operation_path, bundle, key, call=owner_call):
    """One bounded broker pass; caller resumes RUNNING/UNKNOWN with the same key."""
    started = time.monotonic()
    validate_bundle(bundle)
    require(re.fullmatch(r'[a-z0-9][a-z0-9-]{0,62}', key) is not None, 'Invalid operation key')
    root, operation_path = Path(root).resolve(), Path(operation_path).absolute()
    verify_shared_owner(root)
    with locked(operation_path):
        current_pins = pins(root)
        intent = load(operation_path) if operation_path.exists() else None
        if intent:
            require(intent['key'] == key and intent['bundle_digest'] == bundle['bundle_digest'], 'Operation key/context conflict')
            require(intent['owner_source_pins'] == current_pins, 'Owner code/policy changed; inspect the existing owner job')
        else:
            intent = {'schema': 'omc-rebalance-broker-operation/1', 'key': key,
                      'bundle_digest': bundle['bundle_digest'], 'owner_source_pins': current_pins,
                      'owner_repository': str(root), 'job_id': None, 'state': 'SUBMIT_INTENT'}
            atomic(operation_path, intent)
        if intent['job_id'] is None:
            raw = canonical(bundle['input'])
            input_path = root / '.cache/omc-placement-inputs' / (hashlib.sha256(raw).hexdigest() + '.json')
            require(input_path.parent.resolve() == input_path.parent and not input_path.is_symlink(), 'Owner input path changed')
            if input_path.exists():
                require(input_path.read_bytes() == raw + b'\n', 'Immutable owner input collision')
            else:
                atomic(input_path, bundle['input'])
            require(pins(root) == current_pins, 'Owner code/policy changed before submit')
            job = call(root, 'submit', '--input', str(input_path), '--key', 'omc:' + key, '--template', TEMPLATE)
            intent.update(job_id=job['job_id'], state=job['state'])
            atomic(operation_path, intent)
        else:
            job = call(root, 'show', intent['job_id'])
        if job['state'] == 'QUEUED':
            try:
                require(pins(root) == current_pins, 'Owner code/policy changed before dispatch')
                job = call(root, 'dispatch', job['job_id'], '--expected-revision', str(job['revision']))
            except Refused as error:
                # Dispatch may have written START_INTENT before an SSH reply
                # was lost. Inspect the same job; never submit an alternative.
                job = call(root, 'show', job['job_id'])
                intent['dispatch_message'] = str(error)
        elif job['state'] not in TERMINAL:
            job = call(root, 'reconcile', job['job_id'])
        intent.update(state=job['state'], job_id=job['job_id'], reservation_id=job.get('reservation_id'),
                      run_id=job.get('run_id'), reservation_active=job.get('reservation_active'))
        require(pins(root) == current_pins, 'Owner implementation changed during execution; inspect same job')
        atomic(operation_path, intent)
        return {'schema': 'omc-rebalance-broker-pass/1', 'operation': intent, 'job': job,
                'controller_pass_elapsed_ms': (time.monotonic() - started) * 1000,
                'placement_executed': False, 'next_action': 'CONSUME' if job['state'] == 'SUCCEEDED' else
                ('INSPECT_FAILURE' if job['state'] in TERMINAL else 'RECONCILE_SAME_JOB')}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='command', required=True)
    p = sub.add_parser('prepare')
    for name in ('registry', 'state', 'observations', 'service-uid', 'gpu-uuid', 'out'):
        p.add_argument('--' + name, required=True)
    history_source = p.add_mutually_exclusive_group()
    history_source.add_argument('--history')
    history_source.add_argument('--feedback', help='Single local duration+memory feedback state')
    p.add_argument('--knowledge', action='store_true',
                   help='include the checked research graph summary in the bounded proposer input')
    p = sub.add_parser('run')
    for name in ('owner', 'operation', 'bundle', 'key'):
        p.add_argument('--' + name, required=True)
    p.add_argument('--out')
    p = sub.add_parser('consume')
    for name in ('bundle', 'job'):
        p.add_argument('--' + name, required=True)
    p.add_argument('--out')
    args = parser.parse_args(argv)
    try:
        if args.command == 'prepare':
            registry = load(args.registry)
            history = load(args.history) if args.history else None
            if args.feedback:
                history, registry = feedback_state.planner_inputs(registry, feedback_state.load_feedback(args.feedback))
            result = prepare(registry, load(args.state), load(args.observations), args.service_uid,
                             args.gpu_uuid, history,
                             with_knowledge=args.knowledge)
        elif args.command == 'run':
            result = run(args.owner, args.operation, load(args.bundle), args.key)
        else:
            result = consume(load(args.bundle), load(args.job))
        if args.out:
            atomic(args.out, result)
        else:
            print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))
        return 0
    except (Refused, OSError, KeyError, TypeError, ValueError, subprocess.TimeoutExpired) as error:
        print(json.dumps({'status': 'BLOCKED', 'reason': str(error)}, ensure_ascii=False))
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
