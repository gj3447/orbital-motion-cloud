"""Pure assessment of a bounded, local K01 timing measurement.

This module never starts a worker.  It re-checks a measurement produced by the
fixed local harness and emits a proposal only; it is deliberately unsuitable
for accepting an arbitrary benchmark command or a remote result.
"""
from decimal import Decimal
from fractions import Fraction
import hashlib
import math
from pathlib import Path
import statistics

from research.k01_workload_contract import workload as w
from scripts import execution_plan as p
from scripts import execution_variants as v


MEASUREMENT_FIELDS = (
    'schema registry_sha256 request_sha256 semantic_sha256 artifact_sha256 '
    'harness_sha256 host_uid boot_id capabilities_sha256 started_at_epoch '
    'finished_at_epoch measurement_ttl_seconds environment protocol discovery '
    'holdout discovery_winner_uid'
)


def _sha_file(name):
    return hashlib.sha256((Path(__file__).parent / name).read_bytes()).hexdigest()


def _finite_epoch(value, label):
    p.require(type(value) in (int, float) and 0 <= value <= p.MAX_INTEGER and math.isfinite(value),
              label + ' timestamp')


def _nonnegative(value, label):
    p.integer(value, label)


def _sample(sample, candidate_uids, loops, samples_per_round):
    p.fields(sample, 'candidate_uid sample_index execute_ns verify_ns cpu_ns loops', 'measurement sample')
    p.token(sample['candidate_uid'])
    p.require(sample['candidate_uid'] in candidate_uids, 'unknown measurement candidate')
    p.integer(sample['sample_index'], 'sample index', 0, samples_per_round - 1)
    p.integer(sample['execute_ns'], 'execute duration', 1)
    p.integer(sample['verify_ns'], 'verify duration', 1)
    _nonnegative(sample['cpu_ns'], 'CPU duration')
    p.require(sample['loops'] == loops and type(sample['loops']) is int, 'sample loops mismatch')


def _round(row, phase, round_index, candidate_uids, protocol, artifact_sha256, harness_sha256,
           variant_artifacts=None, dispatcher_sha256=None):
    extra = ' variant_artifacts dispatcher_sha256' if variant_artifacts is not None else ''
    p.fields(row, 'phase round_index samples preflight_passed correctness_cases worker_peak_rss_bytes affinity_cpu artifact_sha256 harness_sha256' + extra,
             'measurement round')
    p.require(row['phase'] == phase and row['round_index'] == round_index and
              type(row['round_index']) is int, 'measurement round identity')
    p.require(row['preflight_passed'] is True, 'measurement preflight failed')
    p.require(row['correctness_cases'] == 12 and type(row['correctness_cases']) is int,
              'unexpected correctness corpus')
    p.integer(row['worker_peak_rss_bytes'], 'worker peak RSS', 1)
    p.integer(row['affinity_cpu'], 'round affinity CPU', 0)
    p.require(row['artifact_sha256'] == artifact_sha256 and row['harness_sha256'] == harness_sha256,
              'round source pin mismatch')
    if variant_artifacts is not None:
        p.require(row['dispatcher_sha256'] == dispatcher_sha256 and
                  p.canonical(row['variant_artifacts']) == p.canonical(variant_artifacts),
                  'round variant artifact pin mismatch')
    samples = row['samples']
    expected = len(candidate_uids) * protocol['samples_per_round']
    p.require(type(samples) is list and len(samples) == expected, 'measurement sample count')
    found = set()
    for sample in samples:
        _sample(sample, candidate_uids, protocol['loops'], protocol['samples_per_round'])
        key = (sample['candidate_uid'], sample['sample_index'])
        p.require(key not in found, 'duplicate measurement sample')
        found.add(key)
    p.require(found == {(uid, i) for uid in candidate_uids
                        for i in range(protocol['samples_per_round'])}, 'incomplete measurement samples')


def _medians(rows, candidate_uid, loops):
    """One Fraction duration per worker/round, keeping integer nanoseconds exact."""
    result = []
    for row in rows:
        values = [Fraction(s['execute_ns'] + s['verify_ns'], loops)
                  for s in row['samples'] if s['candidate_uid'] == candidate_uid]
        result.append(Fraction(statistics.median(values)))
    return result


def _request_candidates(registry, request):
    hosts, variants, estimates = p.registration(registry)
    p.fields(request, 'schema spec baseline_candidate_uid candidates', 'request')
    p.require(request['schema'] == 'omc-fit-request/1', 'request schema')
    candidates = p.index(request['candidates'], 'candidate_uid', 'candidates')
    p.token(request['baseline_candidate_uid'])
    p.require(request['baseline_candidate_uid'] in candidates, 'baseline must be a candidate')
    for candidate in candidates.values():
        p.fields(candidate, 'candidate_uid estimate_uid', 'candidate')
        p.require(type(candidate['estimate_uid']) is str and candidate['estimate_uid'] in estimates,
                  'candidate estimate is not registered')
    p.require(len(candidates) <= 8, 'at most eight measured candidates')
    return hosts, variants, estimates, candidates


def _overhead_ns(estimate):
    return sum(estimate['cost_ms'][name] for name in ('transfer', 'build', 'queue', 'rebind')) * 1_000_000


def discovery_winner(registry, request, rounds, loops):
    """Return the predetermined discovery winner; never inspect holdout data."""
    _, _, estimates, candidates = _request_candidates(registry, request)
    p.integer(loops, 'loops', 1, 64)
    p.require(type(rounds) is list and rounds, 'discovery rounds required')
    totals = {}
    for uid, candidate in candidates.items():
        medians = _medians(rounds, uid, loops)
        p.require(len(medians) == len(rounds), 'discovery candidate omitted')
        totals[uid] = Fraction(statistics.median(medians)) + _overhead_ns(estimates[candidate['estimate_uid']])
    baseline = request['baseline_candidate_uid']
    return min(totals, key=lambda uid: (totals[uid], 0 if uid == baseline else 1, uid))


def _validate_measurement(registry, request, measurement, now):
    hosts, variants, estimates, candidates = _request_candidates(registry, request)
    p.require(type(measurement) is dict, 'measurement object')
    extended = measurement.get('schema') == 'omc-fit-measurement/2'
    p.fields(measurement, MEASUREMENT_FIELDS + (' variant_artifacts dispatcher_sha256' if extended else ''), 'measurement')
    p.require(measurement['schema'] in ('omc-fit-measurement/1', 'omc-fit-measurement/2'), 'measurement schema')
    variant_uids = {estimates[candidate['estimate_uid']]['variant_uid'] for candidate in candidates.values()}
    p.require(extended or not variant_uids & set(v.NATIVE_VARIANTS), 'native measurement requires artifact pins')
    if extended:
        p.require(measurement['dispatcher_sha256'] == v.source_digest(), 'variant dispatcher changed')
        p.require(p.canonical(measurement['variant_artifacts']) == p.canonical(v.artifact_pins(variant_uids)),
                  'measurement variant artifact mismatch')
    for key, value in (('registry_sha256', p.digest(registry)), ('request_sha256', p.digest(request)),
                       ('semantic_sha256', w.semantic_digest(request['spec'])),
                       ('artifact_sha256', w.artifact_digest()),
                       ('harness_sha256', _sha_file('execution_measure.py'))):
        p.require(measurement[key] == value, key + ' mismatch')
    p.token(measurement['host_uid']); p.token(measurement['boot_id']); p.sha(measurement['capabilities_sha256'])
    host = hosts.get(measurement['host_uid'])
    p.require(host is not None and host['boot_id'] == measurement['boot_id'] and
              host['capabilities_sha256'] == measurement['capabilities_sha256'], 'measurement host pin mismatch')
    p.require(all(estimates[candidate['estimate_uid']]['host_uid'] == measurement['host_uid']
                  for candidate in candidates.values()), 'measurement candidate host mismatch')
    _finite_epoch(measurement['started_at_epoch'], 'measurement start')
    _finite_epoch(measurement['finished_at_epoch'], 'measurement finish')
    p.integer(measurement['measurement_ttl_seconds'], 'measurement TTL', 1, 300)
    p.require(measurement['measurement_ttl_seconds'] == 300, 'measurement TTL must be 300 seconds')
    p.require(measurement['started_at_epoch'] <= measurement['finished_at_epoch'] <= now,
              'measurement time order')
    p.require(now - measurement['finished_at_epoch'] <= measurement['measurement_ttl_seconds'],
              'stale measurement')
    environment = measurement['environment']
    p.fields(environment, 'affinity_cpu allowed_cpus timing_scope clock timer_resolution_ns worker_memory_limit_bytes',
             'measurement environment')
    p.integer(environment['affinity_cpu'], 'affinity CPU', 0)
    allowed = environment['allowed_cpus']
    p.require(type(allowed) is list and 1 <= len(allowed) <= 1024 and
              all(type(cpu) is int and cpu >= 0 for cpu in allowed) and
              len(allowed) == len(set(allowed)) and environment['affinity_cpu'] in allowed,
              'allowed CPU set')
    p.require(environment['timing_scope'] == 'WARM_IN_PROCESS_EXECUTE_AND_VERIFY' and
              environment['clock'] == 'perf_counter_ns', 'measurement timing scope')
    p.integer(environment['timer_resolution_ns'], 'timer resolution', 1)
    p.require(environment['worker_memory_limit_bytes'] == 256 * 1024**2 and
              type(environment['worker_memory_limit_bytes']) is int, 'worker memory limit mismatch')
    p.require(host['memory_limit_bytes'] >= environment['worker_memory_limit_bytes'],
              'host memory limit cannot admit measurement worker')
    protocol = measurement['protocol']
    p.fields(protocol, 'discovery_rounds holdout_rounds samples_per_round warmups loops seed max_seconds',
             'measurement protocol')
    p.integer(protocol['discovery_rounds'], 'discovery rounds', 3, 9)
    p.integer(protocol['holdout_rounds'], 'holdout rounds', 5, 25)
    p.integer(protocol['samples_per_round'], 'samples per round', 1, 9)
    p.integer(protocol['warmups'], 'warmups', 1, 8)
    p.integer(protocol['loops'], 'loops', 1, 64)
    p.integer(protocol['seed'], 'seed', 0, 2**32 - 1)
    p.integer(protocol['max_seconds'], 'maximum seconds', 1, 60)
    p.require(measurement['finished_at_epoch'] - measurement['started_at_epoch'] <= protocol['max_seconds'] + 1,
              'measurement duration exceeds protocol')
    all_uids = set(candidates)
    discovery = measurement['discovery']
    p.require(type(discovery) is list and len(discovery) == protocol['discovery_rounds'], 'discovery round count')
    for i, row in enumerate(discovery):
        _round(row, 'discovery', i, all_uids, protocol, measurement['artifact_sha256'], measurement['harness_sha256'],
               measurement['variant_artifacts'] if extended else None,
               measurement['dispatcher_sha256'] if extended else None)
        p.require(row['affinity_cpu'] == environment['affinity_cpu'], 'round affinity mismatch')
    winner = discovery_winner(registry, request, discovery, protocol['loops'])
    p.require(measurement['discovery_winner_uid'] == winner, 'discovery winner mismatch')
    holdout_uids = {request['baseline_candidate_uid'], winner}
    holdout = measurement['holdout']
    p.require(type(holdout) is list and len(holdout) == protocol['holdout_rounds'], 'holdout round count')
    for i, row in enumerate(holdout):
        selected_variants = {estimates[candidates[uid]['estimate_uid']]['variant_uid'] for uid in holdout_uids}
        _round(row, 'holdout', i, holdout_uids, protocol, measurement['artifact_sha256'], measurement['harness_sha256'],
               {uid: measurement['variant_artifacts'][uid] for uid in selected_variants} if extended else None,
               measurement['dispatcher_sha256'] if extended else None)
        p.require(row['affinity_cpu'] == environment['affinity_cpu'], 'round affinity mismatch')
    return estimates, candidates, winner


def _sign_p(successes, trials):
    return Fraction(sum(math.comb(trials, k) for k in range(successes, trials + 1)), 2 ** trials)


def assess(registry, request, observations, payload, measurement, *, now=None):
    """Assess one pinned measurement against the existing compatibility gates."""
    now = __import__('time').time() if now is None else now
    p.require(type(now) in (int, float) and 0 <= now <= p.MAX_INTEGER and math.isfinite(now), 'finite assessment time')
    estimates, candidates, winner = _validate_measurement(registry, request, measurement, now)
    proposal = p.plan(registry, request, observations, payload, now=now)
    proposal = dict(proposal)
    proposal.update({
        'schema': 'omc-fit-measured-proposal/1', 'observed_performance': True,
        'cost_basis': 'MEASURED_EXECUTE_VERIFY_PLUS_OWNER_ESTIMATES',
        'timing_scope': 'WARM_IN_PROCESS_EXECUTE_AND_VERIFY',
        'measurement_sha256': p.digest(measurement),
        'assessor_sha256': hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        'measurement_authenticated': False,
        'discovery_winner_uid': winner,
    })
    baseline = request['baseline_candidate_uid']
    eligible = {row['candidate_uid']: row['eligible'] for row in proposal['candidates']}
    if proposal['status'] != 'PROPOSED':
        proposal['selection_reason'] = 'BASELINE_INELIGIBLE'
        return proposal
    if winner == baseline or not eligible.get(winner, False):
        loops = measurement['protocol']['loops']
        base = _medians(measurement['holdout'], baseline, loops)
        proposal['measured_candidate_costs'] = []
        for uid, candidate in sorted(candidates.items()):
            estimate = estimates[candidate['estimate_uid']]
            proposal['measured_candidate_costs'].append({
                'candidate_uid': uid,
                'owner_estimated_other_cost_ms': {
                    key: estimate['cost_ms'][key] for key in ('transfer', 'build', 'queue', 'rebind')},
                'measured_execute_verify_holdout_median_ns': (
                    str(Fraction(statistics.median(base))) if uid == baseline else None),
            })
        proposal['selected_candidate_uid'] = baseline
        proposal['selection_reason'] = 'BASELINE_RETAINED'
        proposal['sign_test'] = {'successes': 0, 'trials': 0, 'p_value': '1'}
        return proposal
    loops = measurement['protocol']['loops']
    base = _medians(measurement['holdout'], baseline, loops)
    alternative = _medians(measurement['holdout'], winner, loops)
    base_overhead = _overhead_ns(estimates[candidates[baseline]['estimate_uid']])
    alternative_overhead = _overhead_ns(estimates[candidates[winner]['estimate_uid']])
    paired = [(a + base_overhead, b + alternative_overhead) for a, b in zip(base, alternative)]
    fraction = Fraction(Decimal(str(registry['minimum_improvement_fraction'])))
    min_gain = registry['minimum_improvement_ms'] * 1_000_000
    successes = sum(1 for b, a in paired if b - a > 0 and b - a >= min_gain and b - a >= b * fraction)
    trials = len(paired)
    probability = _sign_p(successes, trials)
    proposal['sign_test'] = {'successes': successes, 'trials': trials, 'p_value': str(probability)}
    proposal['holdout_round_medians_ns'] = [
        {'baseline': str(b), 'challenger': str(a)} for b, a in paired]
    proposal['overall_median_ns'] = {
        'baseline': str(Fraction(statistics.median([b for b, _ in paired]))),
        'challenger': str(Fraction(statistics.median([a for _, a in paired]))),
    }
    # Only execute+verify is observed here.  The remaining components retain
    # their owner estimates and are kept separate from the timing claim.
    proposal['measured_candidate_costs'] = []
    for uid, candidate in sorted(candidates.items()):
        estimate = estimates[candidate['estimate_uid']]
        item = {'candidate_uid': uid,
                'owner_estimated_other_cost_ms': {
                    key: estimate['cost_ms'][key] for key in ('transfer', 'build', 'queue', 'rebind')},
                'measured_execute_verify_holdout_median_ns': None}
        if uid == baseline:
            item['measured_execute_verify_holdout_median_ns'] = str(Fraction(statistics.median(base)))
        elif uid == winner:
            item['measured_execute_verify_holdout_median_ns'] = str(Fraction(statistics.median(alternative)))
        proposal['measured_candidate_costs'].append(item)
    if probability <= Fraction(1, 20):
        proposal['selected_candidate_uid'] = winner
        proposal['selection_reason'] = 'MEASURED_HOLDOUT_IMPROVEMENT'
    else:
        proposal['selected_candidate_uid'] = baseline
        proposal['selection_reason'] = 'BASELINE_RETAINED_NOISE_OR_THRESHOLD'
    if measurement['schema'] == 'omc-fit-measurement/2':
        pins = measurement['variant_artifacts']
        baseline_variant = estimates[candidates[baseline]['estimate_uid']]['variant_uid']
        winner_variant = estimates[candidates[winner]['estimate_uid']]['variant_uid']
        cold = max(0, pins[winner_variant]['build_elapsed_ns'] - pins[baseline_variant]['build_elapsed_ns'])
        all_builds = sum(item['build_elapsed_ns'] for item in pins.values())
        warm_gain = Fraction(statistics.median(base)) - Fraction(statistics.median(alternative))
        proposal['build_amortization'] = {
            'scope': 'COMPILER_TIME_ONLY; WARM_EXECUTE_VERIFY; EXCLUDES_STARTUP_LOAD_AND_SEARCH',
            'additional_selected_build_ns': cold, 'all_candidate_builds_ns': all_builds,
            'median_warm_gain_ns': str(warm_gain),
            'selected_build_break_even_calls': math.floor(Fraction(cold) / warm_gain) + 1 if warm_gain > 0 else None,
            'all_builds_break_even_calls': math.floor(Fraction(all_builds) / warm_gain) + 1 if warm_gain > 0 else None,
            'guaranteed': False}
    return proposal
