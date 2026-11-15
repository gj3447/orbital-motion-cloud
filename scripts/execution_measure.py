#!/usr/bin/env python3
"""Measure registered local K01 variants; no arbitrary commands or deployment."""
import argparse
import base64
import hashlib
import json
import math
import os
from pathlib import Path
import random
import resource
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from research.k01_workload_contract import workload as w
from scripts import execution_plan as p
from scripts import execution_variants as v
from scripts.execution_observation import observe

WORKER_MEMORY_BYTES = 256 * 1024**2
TIMING_SCOPE = 'WARM_IN_PROCESS_EXECUTE_AND_VERIFY'


def source_digest():
    return hashlib.sha256(Path(__file__).read_bytes()).hexdigest()


def validate_protocol(protocol):
    p.fields(protocol, 'discovery_rounds holdout_rounds samples_per_round warmups loops seed max_seconds', 'measurement protocol')
    for key, lower, upper in [('discovery_rounds', 3, 9), ('holdout_rounds', 5, 25),
                              ('samples_per_round', 1, 9), ('warmups', 1, 8),
                              ('loops', 1, 64), ('seed', 0, 2**32 - 1), ('max_seconds', 1, 60)]:
        p.integer(protocol[key], key, lower, upper)


def invoke(spec, payload, candidate, attempt):
    result = v.execute(spec, payload, candidate['variant_uid'], attempt,
                       chunk_size=candidate['settings'].get('chunk_size', 32))
    v.verify_result(spec, payload, result)


def correctness_preflight(candidates):
    # Boundary/sign/cancellation-of-large-partials cases, separate from timed input.
    corpus = [[], [0], [-1, 1], [w.MIN_I64], [w.MAX_I64],
              [w.MAX_I64, 1, -1], [w.MIN_I64, -1, 1],
              [w.MAX_I64, w.MAX_I64, -w.MAX_I64],
              [w.MIN_I64, w.MIN_I64, w.MAX_I64, 1],
              [w.MAX_I64, 1], [w.MIN_I64, -1], [1, -2, 3, -4, 5]]
    for index, values in enumerate(corpus):
        payload = w.encode_input(values)
        spec = w.make_spec('omc:measurement:preflight', payload)
        for candidate in candidates:
            invoke(spec, payload, candidate, f'preflight:{index}')
    return len(corpus)


def worker(bundle):
    """Fixed trusted worker, launched only by this module with bounded JSON."""
    p.require(type(bundle) is dict, 'worker input object')
    extended = bundle.get('schema') == 'omc-fit-worker-input/2'
    extra = ' variant_artifacts dispatcher_sha256' if extended else ''
    p.fields(bundle, 'schema spec payload_base64 candidates protocol phase round_index affinity_cpu' + extra, 'worker input')
    p.require(bundle['schema'] in ('omc-fit-worker-input/1', 'omc-fit-worker-input/2'), 'worker input schema')
    protocol = bundle['protocol']
    validate_protocol(protocol)
    p.require(bundle['phase'] in ('discovery', 'holdout'), 'measurement phase')
    rounds = protocol[bundle['phase'] + '_rounds']
    p.integer(bundle['round_index'], 'round index', 0, rounds - 1)
    p.integer(bundle['affinity_cpu'], 'affinity CPU')
    p.require(hasattr(os, 'sched_getaffinity') and bundle['affinity_cpu'] in os.sched_getaffinity(0),
              'selected CPU is outside process affinity')
    candidates = p.index(bundle['candidates'], 'candidate_uid', 'worker candidates')
    p.require(len(candidates) <= 8, 'at most eight local candidates')
    for candidate in candidates.values():
        p.fields(candidate, 'candidate_uid variant_uid settings', 'worker candidate')
        p.require(candidate['variant_uid'] in v.SUPPORTED_VARIANTS, 'unregistered worker variant')
        p.require(extended or candidate['variant_uid'] in w.SUPPORTED_VARIANTS, 'native worker requires artifact pins')
        p.settings(candidate['variant_uid'], candidate['settings'])
    p.require(type(bundle['payload_base64']) is str and len(bundle['payload_base64']) <= 700000,
              'bounded base64 payload required')
    payload = base64.b64decode(bundle['payload_base64'], validate=True)
    w.validate_spec(bundle['spec'], payload)
    os.sched_setaffinity(0, {bundle['affinity_cpu']})
    resource.setrlimit(resource.RLIMIT_AS, (WORKER_MEMORY_BYTES, WORKER_MEMORY_BYTES))
    resource.setrlimit(resource.RLIMIT_CPU, (protocol['max_seconds'] + 1, protocol['max_seconds'] + 1))
    resource.setrlimit(resource.RLIMIT_FSIZE, (0, 0))
    variant_uids = {row['variant_uid'] for row in candidates.values()}
    if extended:
        p.require(bundle['dispatcher_sha256'] == v.source_digest(), 'variant dispatcher changed')
        p.require(bundle['variant_artifacts'] == v.artifact_pins(variant_uids), 'worker variant artifact mismatch')
    v.prepare(variant_uids)
    correctness_cases = correctness_preflight(list(candidates.values()))
    for candidate in candidates.values():
        for warmup in range(protocol['warmups']):
            invoke(bundle['spec'], payload, candidate, f'warmup:{warmup}')
    # Shuffle within each block: slow drift cannot consistently favor one variant.
    seed = protocol['seed'] + bundle['round_index'] + (100000 if bundle['phase'] == 'holdout' else 0)
    rng = random.Random(seed)
    samples = []
    for sample_index in range(protocol['samples_per_round']):
        order = sorted(candidates)
        rng.shuffle(order)
        for uid in order:
            candidate = candidates[uid]
            execute_ns = verify_ns = 0
            cpu_start = time.process_time_ns()
            for loop in range(protocol['loops']):
                started = time.perf_counter_ns()
                result = v.execute(bundle['spec'], payload, candidate['variant_uid'],
                                   f'measure:{sample_index}:{loop}',
                                   chunk_size=candidate['settings'].get('chunk_size', 32))
                computed = time.perf_counter_ns()
                v.verify_result(bundle['spec'], payload, result)
                verified = time.perf_counter_ns()
                execute_ns += computed - started
                verify_ns += verified - computed
            samples.append({'candidate_uid': uid, 'sample_index': sample_index,
                            'execute_ns': execute_ns, 'verify_ns': verify_ns,
                            'cpu_ns': time.process_time_ns() - cpu_start, 'loops': protocol['loops']})
    row = {'phase': bundle['phase'], 'round_index': bundle['round_index'], 'samples': samples,
            'preflight_passed': True, 'correctness_cases': correctness_cases,
            'worker_peak_rss_bytes': resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * 1024,
            'affinity_cpu': bundle['affinity_cpu'], 'artifact_sha256': w.artifact_digest(),
            'harness_sha256': source_digest()}
    if extended:
        row.update(variant_artifacts=v.artifact_pins(variant_uids), dispatcher_sha256=v.source_digest())
        p.require(row['variant_artifacts'] == bundle['variant_artifacts'] and
                  row['dispatcher_sha256'] == bundle['dispatcher_sha256'], 'worker variant changed during measurement')
    return row


def run_worker(bundle, timeout):
    # The executable and arguments are fixed here; registry/request cannot supply argv.
    result = subprocess.run([sys.executable, '-I', '-B', '-S', str(Path(__file__).resolve()), '_worker'],
                            input=p.canonical(bundle), capture_output=True, timeout=timeout,
                            cwd=ROOT, env={key: value for key, value in os.environ.items()
                                           if key not in ('PYTHONPATH', 'PYTHONSTARTUP')})
    p.require(result.returncode == 0, 'measurement worker failed: ' + result.stderr.decode(errors='replace')[:500])
    p.require(len(result.stdout) <= p.JSON_LIMIT, 'worker output exceeds bound')
    return json.loads(result.stdout)


def measure(registry, request, payload, host_uid, protocol, *, launcher=run_worker):
    """Execute only eligible, registered pure local variants, within a wall budget."""
    from scripts.execution_assessment import discovery_winner
    validate_protocol(protocol)
    p.token(host_uid)
    started = time.time()
    deadline = time.monotonic() + protocol['max_seconds']
    before = observe(host_uid)
    initial = p.plan(registry, request, [before], payload)
    p.require(len(initial['candidates']) <= 8, 'at most eight measured candidates')
    p.require(all(row['host_uid'] == host_uid and row['eligible'] for row in initial['candidates']),
              'all measured candidates must be eligible on this local host')
    host = next(row for row in registry['hosts'] if row['host_uid'] == host_uid)
    p.require(host['memory_limit_bytes'] >= WORKER_MEMORY_BYTES and
              before['memory_available_bytes'] >= WORKER_MEMORY_BYTES + host['memory_reserve_bytes'],
              'owner memory budget must cover the 256 MiB measurement worker')
    p.require(hasattr(os, 'sched_getaffinity'), 'Linux process affinity required')
    allowed = sorted(os.sched_getaffinity(0))
    p.require(allowed, 'no allowed CPUs')
    affinity_cpu = allowed[0]
    candidates = [{'candidate_uid': row['candidate_uid'], 'variant_uid': row['variant_uid'],
                   'settings': row['settings']} for row in initial['candidates']]
    harness_pin, artifact_pin = source_digest(), w.artifact_digest()
    variant_uids = {row['variant_uid'] for row in candidates}
    extended = bool(variant_uids & set(v.NATIVE_VARIANTS))
    variant_pins = v.artifact_pins(variant_uids) if extended else None
    dispatcher_pin = v.source_digest()
    discovery, holdout = [], []
    winner = None
    for phase, results in [('discovery', discovery), ('holdout', holdout)]:
        selected = candidates if phase == 'discovery' else [row for row in candidates
                    if row['candidate_uid'] in {request['baseline_candidate_uid'], winner}]
        for index in range(protocol[phase + '_rounds']):
            remaining = deadline - time.monotonic()
            p.require(remaining > 0, 'measurement wall budget exhausted')
            bundle = {'schema': 'omc-fit-worker-input/1', 'spec': request['spec'],
                      'payload_base64': base64.b64encode(payload).decode('ascii'),
                      'candidates': selected, 'protocol': protocol, 'phase': phase,
                      'round_index': index, 'affinity_cpu': affinity_cpu}
            if extended:
                bundle.update(schema='omc-fit-worker-input/2', dispatcher_sha256=dispatcher_pin,
                              variant_artifacts={uid: variant_pins[uid] for uid in {c['variant_uid'] for c in selected}})
            row = launcher(bundle, remaining)
            p.require(type(row) is dict and row.get('artifact_sha256') == artifact_pin and
                      row.get('harness_sha256') == harness_pin, 'worker source changed')
            if extended:
                p.require(row.get('dispatcher_sha256') == dispatcher_pin and
                          row.get('variant_artifacts') == bundle['variant_artifacts'], 'worker variant artifact changed')
            results.append(row)
        if phase == 'discovery':
            winner = discovery_winner(registry, request, discovery, protocol['loops'])
    after = observe(host_uid)
    final = p.plan(registry, request, [after], payload)
    p.require(all(row['eligible'] for row in final['candidates']), 'hardware eligibility changed during measurement')
    p.require(before['boot_id'] == after['boot_id'] and
              before['capabilities_sha256'] == after['capabilities_sha256'] and
              harness_pin == source_digest() and artifact_pin == w.artifact_digest(),
              'host or source changed during measurement')
    if extended:
        p.require(variant_pins == v.artifact_pins(variant_uids) and dispatcher_pin == v.source_digest(),
                  'variant artifacts changed during measurement')
    p.require(time.monotonic() <= deadline, 'measurement wall budget exhausted')
    measurement = {'schema': 'omc-fit-measurement/1', 'registry_sha256': p.digest(registry),
        'request_sha256': p.digest(request), 'semantic_sha256': w.semantic_digest(request['spec']),
        'artifact_sha256': artifact_pin, 'harness_sha256': harness_pin,
        'host_uid': host_uid, 'boot_id': before['boot_id'],
        'capabilities_sha256': before['capabilities_sha256'],
        'started_at_epoch': started, 'finished_at_epoch': time.time(), 'measurement_ttl_seconds': 300,
        'environment': {'affinity_cpu': affinity_cpu, 'allowed_cpus': allowed,
                        'timing_scope': TIMING_SCOPE, 'clock': 'perf_counter_ns',
                        'timer_resolution_ns': max(1, math.ceil(time.get_clock_info('perf_counter').resolution * 1e9)),
                        'worker_memory_limit_bytes': WORKER_MEMORY_BYTES},
        'protocol': dict(protocol), 'discovery': discovery, 'holdout': holdout,
        'discovery_winner_uid': winner}
    if extended:
        measurement.update(schema='omc-fit-measurement/2', variant_artifacts=variant_pins,
                           dispatcher_sha256=dispatcher_pin)
    # Run the same reader used by assess before publishing a successful measurement.
    from scripts.execution_assessment import assess
    assess(registry, request, [after], payload, measurement)
    p.require(len(p.canonical(measurement)) <= p.JSON_LIMIT, 'measurement output exceeds bound')
    return measurement


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if argv == ['_worker']:
        raw = sys.stdin.buffer.read(p.JSON_LIMIT + 1)
        p.require(len(raw) <= p.JSON_LIMIT, 'worker input exceeds bound')
        print(p.canonical(worker(json.loads(raw))).decode('ascii'))
        return 0
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='command', required=True)
    benchmark = sub.add_parser('benchmark', help='run bounded local discovery and independent holdout')
    assess_parser = sub.add_parser('assess', help='recheck measurement against current local hardware')
    for command in (benchmark, assess_parser):
        command.add_argument('--registry', type=Path, required=True)
        command.add_argument('--request', type=Path, required=True)
        command.add_argument('--input', type=Path, required=True)
        command.add_argument('--host', required=True)
    for flag, default in [('discovery-rounds', 3), ('holdout-rounds', 9), ('samples-per-round', 3),
                          ('warmups', 2), ('loops', 8), ('seed', 20261016), ('max-seconds', 60)]:
        benchmark.add_argument('--' + flag, type=int, default=default)
    assess_parser.add_argument('--measurement', type=Path, required=True)
    args = parser.parse_args(argv)
    registry, request = p.read_json(args.registry), p.read_json(args.request)
    payload = p.read_bytes(args.input, 12 + 8 * w.MAX_ITEMS)
    if args.command == 'benchmark':
        protocol = {key: getattr(args, key) for key in ('discovery_rounds', 'holdout_rounds',
                    'samples_per_round', 'warmups', 'loops', 'seed', 'max_seconds')}
        result = measure(registry, request, payload, args.host, protocol)
    else:
        from scripts.execution_assessment import assess
        result = assess(registry, request, [observe(args.host)], payload, p.read_json(args.measurement))
    print(p.canonical(result).decode('ascii'))
    return 2 if result.get('status') == 'BLOCKED' else 0


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        raise SystemExit(130)
    except (ValueError, OSError, RecursionError, subprocess.TimeoutExpired) as error:
        print(json.dumps({'ok': False, 'error': str(error)}), file=sys.stderr)
        raise SystemExit(1)
