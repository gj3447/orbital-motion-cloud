import copy
from pathlib import Path
import tempfile
import unittest

from research.k01_workload_contract import workload as w
from scripts import execution_plan as p


def fixture():
    """A valid, deliberately small owner registry and one fresh observation."""
    payload = w.encode_input([2, -1, 7])
    spec = w.make_spec('work:one', payload)
    capabilities = {
        'architecture': 'x86_64', 'system': 'Linux',
        'python_implementation': 'CPython', 'python_version': [3, 11, 0],
        'cpu_features': ['sse2'], 'execution_scope': 'OS_VISIBLE_ONLY',
    }
    host = {
        'host_uid': 'host:one', 'boot_id': 'boot:one',
        'capabilities_sha256': p.digest(capabilities),
        'memory_reserve_bytes': 100, 'disk_reserve_bytes': 200,
        'memory_limit_bytes': 1000, 'disk_limit_bytes': 2000,
    }
    requirements = {
        'architectures': ['x86_64'], 'system': 'Linux',
        'python_implementation': 'CPython', 'python_min_version': [3, 10, 0],
        'cpu_features': [],
    }
    variants = [
        {'variant_uid': 'scalar-exact-v1', 'artifact_sha256': w.artifact_digest(),
         'definition_sha256': w.DEFINITION_SHA256, 'contract_uid': w.CONTRACT_UID,
         'contract_revision': 1, 'requirements': copy.deepcopy(requirements),
         'memory_required_bytes': 300, 'disk_required_bytes': 400},
        {'variant_uid': 'chunked-exact-v1', 'artifact_sha256': w.artifact_digest(),
         'definition_sha256': w.DEFINITION_SHA256, 'contract_uid': w.CONTRACT_UID,
         'contract_revision': 1, 'requirements': copy.deepcopy(requirements),
         'memory_required_bytes': 300, 'disk_required_bytes': 400},
    ]
    def estimate(uid, variant_uid, settings, costs):
        return {'estimate_uid': uid, 'semantic_sha256': w.semantic_digest(spec),
                'host_uid': host['host_uid'], 'variant_uid': variant_uid,
                'capabilities_sha256': host['capabilities_sha256'],
                'settings': settings, 'cost_ms': costs,
                'basis': 'owner supplied model, unmeasured'}
    costs = {'transfer': 0, 'build': 0, 'queue': 0, 'execute': 10, 'verify': 1, 'rebind': 0}
    registry = {'schema': 'omc-fit-registry/1', 'hosts': [host], 'variants': variants,
                'estimates': [estimate('estimate:scalar', 'scalar-exact-v1', {}, costs),
                              estimate('estimate:chunked', 'chunked-exact-v1', {'chunk_size': 32}, copy.deepcopy(costs))],
                'minimum_improvement_fraction': 0.1, 'minimum_improvement_ms': 1}
    request = {'schema': 'omc-fit-request/1', 'spec': spec,
               'baseline_candidate_uid': 'baseline', 'candidates': [
                   {'candidate_uid': 'baseline', 'estimate_uid': 'estimate:scalar'},
                   {'candidate_uid': 'chunked', 'estimate_uid': 'estimate:chunked'},
               ]}
    observation = {'schema': 'omc-execution-observation/1', 'host_uid': 'host:one',
                   'boot_id': 'boot:one', 'observed_at_epoch': 100.0, 'ttl_seconds': 30,
                   'status': 'OK', 'errors': [], 'capabilities': capabilities,
                   'capabilities_sha256': p.digest(capabilities),
                   'memory_available_bytes': 1000, 'disk_available_bytes': 2000,
                   'memory_basis': 'OS_VISIBLE_AND_VISIBLE_LIMITS_ONLY',
                   'outside_namespace_constraints': 'UNKNOWN', 'disk_scope': '/'}
    return registry, request, [observation], payload


def candidate(result, uid):
    return next(item for item in result['candidates'] if item['candidate_uid'] == uid)


class ExecutionPlanTests(unittest.TestCase):
    def test_selects_only_a_total_cost_improvement_and_never_permits_execution(self):
        registry, request, observations, payload = fixture()
        registry['estimates'][1]['cost_ms']['execute'] = 4
        result = p.plan(registry, request, observations, payload, now=100.0)
        self.assertEqual(result['schema'], 'omc-fit-comparison-proposal/1')
        self.assertEqual(result['status'], 'PROPOSED')
        self.assertFalse(result['execution_permitted'])
        self.assertFalse(result['observed_performance'])
        self.assertFalse(result['reservation_created'])
        self.assertEqual(result['selected_candidate_uid'], 'chunked')
        self.assertEqual(result['selection_reason'], 'ESTIMATED_IMPROVEMENT')
        self.assertEqual(candidate(result, 'chunked')['estimated_total_ms'], 5)

    def test_six_cost_components_not_execute_time_alone_and_thresholds_are_strict(self):
        registry, request, observations, payload = fixture()
        # Faster execution loses once transfer/build/queue/verify/rebind are included.
        registry['estimates'][1]['cost_ms'] = {
            'transfer': 10, 'build': 0, 'queue': 0, 'execute': 1, 'verify': 1, 'rebind': 0}
        result = p.plan(registry, request, observations, payload, now=100.0)
        self.assertEqual(result['selected_candidate_uid'], 'baseline')
        self.assertEqual(result['selection_reason'], 'BASELINE_RETAINED')
        registry['estimates'][1]['cost_ms'] = {
            'transfer': 0, 'build': 0, 'queue': 0, 'execute': 9, 'verify': 1, 'rebind': 0}
        # One millisecond is not enough when the relative threshold is also unmet.
        result = p.plan(registry, request, observations, payload, now=100.0)
        self.assertEqual(result['selected_candidate_uid'], 'baseline')
        registry['estimates'][1]['cost_ms']['execute'] = 10  # tie
        self.assertEqual(p.plan(registry, request, observations, payload, now=100.0)['selected_candidate_uid'], 'baseline')

    def test_baseline_ineligible_blocks_comparison_even_when_alternative_fits(self):
        registry, request, observations, payload = fixture()
        registry['variants'][0]['memory_required_bytes'] = 950
        result = p.plan(registry, request, observations, payload, now=100.0)
        self.assertEqual(result['status'], 'BLOCKED')
        self.assertIsNone(result['selected_candidate_uid'])
        self.assertEqual(result['selection_reason'], 'BASELINE_INELIGIBLE')
        self.assertFalse(candidate(result, 'baseline')['eligible'])
        self.assertTrue(candidate(result, 'chunked')['eligible'])
        self.assertTrue(candidate(result, 'baseline')['rejection_reasons'])

    def test_stale_future_and_bad_boot_or_capability_pin_make_candidate_ineligible(self):
        registry, request, observations, payload = fixture()
        for mutate in (
            lambda o: o.update(observed_at_epoch=69.0),
            lambda o: o.update(observed_at_epoch=101.0),
            lambda o: o.update(boot_id='other-boot'),
            lambda o: o.update(capabilities_sha256='0' * 64),
        ):
            changed = copy.deepcopy(observations); mutate(changed[0])
            with self.subTest(observation=changed[0]):
                result = p.plan(registry, request, changed, payload, now=100.0)
                self.assertEqual(result['status'], 'BLOCKED')
                self.assertTrue(candidate(result, 'baseline')['rejection_reasons'])

    def test_ttl_exact_boundary_is_fresh_but_no_observation_blocks(self):
        registry, request, observations, payload = fixture()
        observations[0]['observed_at_epoch'] = 70.0  # now - ttl exactly
        result = p.plan(registry, request, observations, payload, now=100.0)
        self.assertEqual(result['status'], 'PROPOSED')
        self.assertTrue(candidate(result, 'baseline')['eligible'])
        result = p.plan(registry, request, [], payload, now=100.0)
        self.assertEqual(result['status'], 'BLOCKED')
        self.assertFalse(candidate(result, 'baseline')['eligible'])

    def test_workload_digest_mismatch_rejects_candidate_after_validating_input(self):
        registry, request, observations, payload = fixture()
        registry['estimates'][1]['semantic_sha256'] = '0' * 64
        result = p.plan(registry, request, observations, payload, now=100.0)
        item = candidate(result, 'chunked')
        self.assertFalse(item['eligible'])
        self.assertTrue(item['rejection_reasons'])

    def test_unsupported_runtime_isa_and_cpu_feature_are_rejected_with_reasons(self):
        registry, request, observations, payload = fixture()
        cases = [
            ('architectures', ['aarch64']),
            ('system', 'Darwin'),
            ('python_implementation', 'PyPy'),
            ('python_min_version', [3, 12, 0]),
            ('cpu_features', ['avx512f']),
        ]
        for field, value in cases:
            changed = copy.deepcopy(registry)
            changed['variants'][1]['requirements'][field] = value
            with self.subTest(field=field):
                result = p.plan(changed, request, observations, payload, now=100.0)
                item = candidate(result, 'chunked')
                self.assertFalse(item['eligible'])
                self.assertTrue(item['rejection_reasons'])

    def test_missing_none_and_insufficient_capacity_or_host_limit_are_not_zero_capacity(self):
        registry, request, observations, payload = fixture()
        for key, value in [('memory_available_bytes', None), ('disk_available_bytes', None),
                           ('memory_available_bytes', 399), ('disk_available_bytes', 599)]:
            changed = copy.deepcopy(observations); changed[0][key] = value
            with self.subTest(key=key, value=value):
                result = p.plan(registry, request, changed, payload, now=100.0)
                self.assertFalse(candidate(result, 'baseline')['eligible'])
        registry['hosts'][0]['memory_limit_bytes'] = 299
        self.assertFalse(candidate(p.plan(registry, request, observations, payload, now=100.0), 'baseline')['eligible'])

    def test_malformed_registry_request_spec_hashes_and_payload_are_refused(self):
        registry, request, observations, payload = fixture()
        cases = []
        broken = copy.deepcopy(registry); broken['extra'] = True; cases.append((broken, request, payload))
        broken = copy.deepcopy(registry); broken['variants'][0]['artifact_sha256'] = '0' * 64; cases.append((broken, request, payload))
        broken_request = copy.deepcopy(request); broken_request['spec']['input_sha256'] = '0' * 64
        cases.append((registry, broken_request, payload))
        broken_request = copy.deepcopy(request); broken_request['candidates'][1]['estimate_uid'] = 'unknown'
        cases.append((registry, broken_request, payload))
        for changed_registry, changed_request, changed_payload in cases:
            with self.subTest(changed_request=changed_request):
                with self.assertRaises(p.Refused):
                    p.plan(changed_registry, changed_request, observations, changed_payload, now=100.0)
        with self.assertRaises(p.Refused):
            p.plan(registry, request, observations, payload + b'junk', now=100.0)

    def test_invalid_settings_duplicate_uids_and_estimate_endpoints_are_refused(self):
        registry, request, observations, payload = fixture()
        cases = []
        for value in (0, True):
            changed = copy.deepcopy(registry)
            changed['estimates'][1]['settings']['chunk_size'] = value
            cases.append((changed, request))
        changed = copy.deepcopy(registry)
        changed['estimates'].append(copy.deepcopy(changed['estimates'][0]))
        cases.append((changed, request))
        changed_request = copy.deepcopy(request)
        changed_request['candidates'].append(copy.deepcopy(changed_request['candidates'][0]))
        cases.append((registry, changed_request))
        for endpoint in ('host_uid', 'variant_uid'):
            changed = copy.deepcopy(registry)
            changed['estimates'][0][endpoint] = []
            cases.append((changed, request))
        for changed_registry, changed_request in cases:
            with self.subTest(registry=changed_registry, request=changed_request):
                with self.assertRaises(p.Refused):
                    p.plan(changed_registry, changed_request, observations, payload, now=100.0)

    def test_duration_estimates_need_each_nonnegative_nonboolean_integer_component(self):
        registry, request, observations, payload = fixture()
        cases = []
        changed = copy.deepcopy(registry)
        del changed['estimates'][0]['cost_ms']['rebind']
        cases.append(changed)
        for value in (-1, True):
            changed = copy.deepcopy(registry)
            changed['estimates'][0]['cost_ms']['queue'] = value
            cases.append(changed)
        for changed in cases:
            with self.subTest(cost_ms=changed['estimates'][0]['cost_ms']):
                with self.assertRaises(p.Refused):
                    p.plan(changed, request, observations, payload, now=100.0)

    def test_both_thresholds_accept_exact_edge_and_zero_or_tied_cost_keeps_baseline(self):
        registry, request, observations, payload = fixture()
        # Baseline 20ms, alternative 18ms: gain is exactly its 10% relative bound.
        registry['estimates'][0]['cost_ms']['execute'] = 19
        registry['estimates'][1]['cost_ms']['execute'] = 17
        result = p.plan(registry, request, observations, payload, now=100.0)
        self.assertEqual(result['selected_candidate_uid'], 'chunked')
        for costs in ({name: 0 for name in p.COST_COMPONENTS},
                      {'transfer': 0, 'build': 0, 'queue': 0, 'execute': 10, 'verify': 1, 'rebind': 0}):
            changed = copy.deepcopy(registry)
            changed['estimates'][0]['cost_ms'] = copy.deepcopy(costs)
            changed['estimates'][1]['cost_ms'] = copy.deepcopy(costs)
            with self.subTest(costs=costs):
                result = p.plan(changed, request, observations, payload, now=100.0)
                self.assertEqual(result['selected_candidate_uid'], 'baseline')
                self.assertEqual(result['selection_reason'], 'BASELINE_RETAINED')

    def test_equal_cost_eligible_alternatives_select_deterministically_by_candidate_uid(self):
        registry, request, observations, payload = fixture()
        registry['estimates'][1]['cost_ms']['execute'] = 4
        request['candidates'].append({'candidate_uid': 'another', 'estimate_uid': 'estimate:chunked'})
        result = p.plan(registry, request, observations, payload, now=100.0)
        self.assertEqual(result['selected_candidate_uid'], 'another')

    def test_inputs_are_not_mutated(self):
        registry, request, observations, payload = fixture()
        before = copy.deepcopy((registry, request, observations, payload))
        p.plan(registry, request, observations, payload, now=100.0)
        self.assertEqual((registry, request, observations, payload), before)

    def test_cli_json_reader_rejects_duplicate_malformed_and_oversized_inputs(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            duplicate = root / 'duplicate.json'
            duplicate.write_bytes(b'{"x":1,"x":2}')
            malformed = root / 'malformed.json'
            malformed.write_bytes(b'{')
            oversized = root / 'oversized.json'
            oversized.write_bytes(b' ' * (p.JSON_LIMIT + 1))
            for path in (duplicate, malformed, oversized):
                with self.subTest(path=path.name), self.assertRaises((p.Refused, ValueError)):
                    p.read_json(path)


if __name__ == '__main__':
    unittest.main()
