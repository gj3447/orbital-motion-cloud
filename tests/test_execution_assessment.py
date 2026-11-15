import copy
import hashlib
import unittest
from fractions import Fraction

from research.k01_workload_contract import workload as w
from scripts import execution_plan as p
from scripts import execution_assessment as a
from scripts import execution_measure as m


def fixture():
    payload = w.encode_input([2, -1, 7])
    spec = w.make_spec('work:assessment', payload)
    capabilities = {'architecture': 'x86_64', 'system': 'Linux',
                    'python_implementation': 'CPython', 'python_version': [3, 11, 0],
                    'cpu_features': ['sse2'], 'execution_scope': 'OS_VISIBLE_ONLY'}
    host = {'host_uid': 'host:one', 'boot_id': 'boot:one', 'capabilities_sha256': p.digest(capabilities),
            'memory_reserve_bytes': 1, 'disk_reserve_bytes': 1,
            'memory_limit_bytes': 256 * 1024**2, 'disk_limit_bytes': 2000}
    requirements = {'architectures': ['x86_64'], 'system': 'Linux',
                    'python_implementation': 'CPython', 'python_min_version': [3, 10, 0],
                    'cpu_features': []}
    variants = []
    estimates = []
    for uid, settings in [('scalar-exact-v1', {}), ('chunked-exact-v1', {'chunk_size': 2})]:
        variants.append({'variant_uid': uid, 'artifact_sha256': w.artifact_digest(),
                         'definition_sha256': w.DEFINITION_SHA256, 'contract_uid': w.CONTRACT_UID,
                         'contract_revision': 1, 'requirements': requirements,
                         'memory_required_bytes': 1, 'disk_required_bytes': 1})
        estimates.append({'estimate_uid': 'estimate:' + uid, 'semantic_sha256': w.semantic_digest(spec),
                          'host_uid': 'host:one', 'variant_uid': uid,
                          'capabilities_sha256': host['capabilities_sha256'], 'settings': settings,
                          'cost_ms': {'transfer': 0, 'build': 0, 'queue': 0, 'execute': 1,
                                      'verify': 0, 'rebind': 0}, 'basis': 'test owner estimate'})
    registry = {'schema': 'omc-fit-registry/1', 'hosts': [host], 'variants': variants,
                'estimates': estimates, 'minimum_improvement_fraction': .1, 'minimum_improvement_ms': 1}
    request = {'schema': 'omc-fit-request/1', 'spec': spec, 'baseline_candidate_uid': 'baseline',
               'candidates': [{'candidate_uid': 'baseline', 'estimate_uid': 'estimate:scalar-exact-v1'},
                              {'candidate_uid': 'alternative', 'estimate_uid': 'estimate:chunked-exact-v1'}]}
    observation = {'schema': 'omc-execution-observation/1', 'host_uid': 'host:one', 'boot_id': 'boot:one',
                   'observed_at_epoch': 100., 'ttl_seconds': 30, 'status': 'OK', 'errors': [],
                   'capabilities': capabilities, 'capabilities_sha256': p.digest(capabilities),
                   'memory_available_bytes': 256 * 1024**2, 'disk_available_bytes': 2000,
                   'memory_basis': 'OS_VISIBLE_AND_VISIBLE_LIMITS_ONLY',
                   'outside_namespace_constraints': 'UNKNOWN', 'disk_scope': '/'}
    protocol = {'discovery_rounds': 3, 'holdout_rounds': 5, 'samples_per_round': 1,
                'warmups': 1, 'loops': 1, 'seed': 1, 'max_seconds': 60}
    def row(phase, index, uids, slow=False):
        samples = []
        for uid in uids:
            # Alternative wins discovery and every independent holdout round.
            duration = 3_000_000 if uid == 'baseline' else 1_000_000
            if slow and uid == 'alternative':
                duration = 3_000_000
            samples.append({'candidate_uid': uid, 'sample_index': 0, 'execute_ns': duration,
                            'verify_ns': 1, 'cpu_ns': duration, 'loops': 1})
        return {'phase': phase, 'round_index': index, 'samples': samples, 'preflight_passed': True,
                'correctness_cases': 12, 'worker_peak_rss_bytes': 1, 'affinity_cpu': 0,
                'artifact_sha256': w.artifact_digest(), 'harness_sha256': m.source_digest()}
    discovery = [row('discovery', index, ['baseline', 'alternative']) for index in range(3)]
    holdout = [row('holdout', index, ['baseline', 'alternative']) for index in range(5)]
    measurement = {'schema': 'omc-fit-measurement/1', 'registry_sha256': p.digest(registry),
                   'request_sha256': p.digest(request), 'semantic_sha256': w.semantic_digest(spec),
                   'artifact_sha256': w.artifact_digest(), 'harness_sha256': m.source_digest(),
                   'host_uid': 'host:one', 'boot_id': 'boot:one',
                   'capabilities_sha256': host['capabilities_sha256'],
                   'started_at_epoch': 98., 'finished_at_epoch': 99., 'measurement_ttl_seconds': 300,
                   'environment': {'affinity_cpu': 0, 'allowed_cpus': [0],
                                   'timing_scope': 'WARM_IN_PROCESS_EXECUTE_AND_VERIFY',
                                   'clock': 'perf_counter_ns', 'timer_resolution_ns': 1,
                                   'worker_memory_limit_bytes': 256 * 1024**2}, 'protocol': protocol,
                   'discovery': discovery, 'holdout': holdout,
                   'discovery_winner_uid': 'alternative'}
    return registry, request, [observation], payload, measurement


class AssessmentMathTests(unittest.TestCase):
    def test_one_sided_exact_sign_probability(self):
        self.assertEqual(a._sign_p(5, 5).numerator, 1)
        self.assertEqual(a._sign_p(5, 5).denominator, 32)
        self.assertGreater(a._sign_p(4, 5), a._sign_p(5, 5))

    def test_assessment_uses_only_independent_holdout_and_requires_sign_evidence(self):
        registry, request, observations, payload, measurement = fixture()
        result = a.assess(registry, request, observations, payload, measurement, now=100.)
        self.assertEqual(result['selected_candidate_uid'], 'alternative')
        self.assertEqual(result['selection_reason'], 'MEASURED_HOLDOUT_IMPROVEMENT')
        self.assertEqual(result['sign_test'], {'successes': 5, 'trials': 5, 'p_value': '1/32'})
        self.assertTrue(result['observed_performance'])
        self.assertFalse(result['execution_permitted'])
        changed = copy.deepcopy(measurement)
        for row in changed['holdout']:
            row['samples'][1]['execute_ns'] = 3_000_000
        result = a.assess(registry, request, observations, payload, changed, now=100.)
        self.assertEqual(result['selected_candidate_uid'], 'baseline')

    def test_rejects_measurement_pin_and_duplicate_sample_tampering(self):
        registry, request, observations, payload, measurement = fixture()
        changed = copy.deepcopy(measurement); changed['harness_sha256'] = '0' * 64
        with self.assertRaises(p.Refused):
            a.assess(registry, request, observations, payload, changed, now=100.)

    def test_rejects_cross_host_bool_round_and_stale_or_future_measurements(self):
        registry, request, observations, payload, measurement = fixture()
        other = copy.deepcopy(registry['hosts'][0]); other['host_uid'] = 'host:other'
        registry['hosts'].append(other)
        registry['estimates'][1]['host_uid'] = 'host:other'
        measurement['registry_sha256'] = p.digest(registry)
        with self.assertRaises(p.Refused):
            a.assess(registry, request, observations, payload, measurement, now=100.)
        registry, request, observations, payload, measurement = fixture()
        measurement['discovery'][0]['round_index'] = False
        with self.assertRaises(p.Refused):
            a.assess(registry, request, observations, payload, measurement, now=100.)
        registry, request, observations, payload, measurement = fixture()
        measurement['finished_at_epoch'] = 101.
        with self.assertRaises(p.Refused):
            a.assess(registry, request, observations, payload, measurement, now=100.)
        registry, request, observations, payload, measurement = fixture()
        measurement['started_at_epoch'] = 10.
        measurement['finished_at_epoch'] = 20.
        with self.assertRaises(p.Refused):
            a.assess(registry, request, observations, payload, measurement, now=400.)

    def test_four_of_five_holdout_wins_do_not_clear_exact_sign_threshold(self):
        registry, request, observations, payload, measurement = fixture()
        measurement['holdout'][0]['samples'][1]['execute_ns'] = 3_000_000
        result = a.assess(registry, request, observations, payload, measurement, now=100.)
        self.assertEqual(result['selected_candidate_uid'], 'baseline')
        self.assertGreater(Fraction(result['sign_test']['p_value']), Fraction(1, 32))
        changed = copy.deepcopy(measurement)
        changed['holdout'][0]['samples'][1] = copy.deepcopy(changed['holdout'][0]['samples'][0])
        with self.assertRaises(p.Refused):
            a.assess(registry, request, observations, payload, changed, now=100.)


if __name__ == '__main__':
    unittest.main()
