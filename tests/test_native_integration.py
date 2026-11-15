import base64
import copy
from contextlib import contextmanager
import unittest
from unittest import mock

from research.k01_workload_contract import workload as w
from scripts import execution_assessment as a
from scripts import execution_measure as m
from scripts import execution_plan as p
from scripts import execution_variants as v
from tests.test_execution_assessment import fixture
from tests.test_execution_measure import protocol


NATIVE = 'native-i128-generic-v1'
NATIVE_ARTIFACT = 'a' * 64
NATIVE_BUILD = 'b' * 64
DISPATCHER = 'd' * 64


def native_case():
    registry, request, observations, payload, measurement = fixture()
    host_caps = registry['hosts'][0]['capabilities_sha256']
    registry['variants'][1]['variant_uid'] = NATIVE
    registry['variants'][1]['artifact_sha256'] = NATIVE_ARTIFACT
    registry['estimates'][1]['variant_uid'] = NATIVE
    registry['estimates'][1]['estimate_uid'] = 'estimate:' + NATIVE
    registry['estimates'][1]['settings'] = {}
    request['candidates'][1]['estimate_uid'] = 'estimate:' + NATIVE
    infos = {
        'scalar-exact-v1': {
            'artifact_sha256': w.artifact_digest(), 'build_sha256': w.artifact_digest(),
            'build_elapsed_ns': 7, 'capabilities_sha256': host_caps,
        },
        NATIVE: {
            'artifact_sha256': NATIVE_ARTIFACT, 'build_sha256': NATIVE_BUILD,
            'build_elapsed_ns': 101, 'capabilities_sha256': host_caps,
        },
    }
    return registry, request, observations, payload, measurement, infos


def pins(infos, uids):
    return {uid: {key: infos[uid][key] for key in ('artifact_sha256', 'build_sha256', 'build_elapsed_ns')}
            for uid in sorted(set(uids))}


def native_measurement(registry, request, measurement, infos):
    result = copy.deepcopy(measurement)
    result['schema'] = 'omc-fit-measurement/2'
    all_pins = pins(infos, ('scalar-exact-v1', NATIVE))
    result['variant_artifacts'] = all_pins
    result['dispatcher_sha256'] = DISPATCHER
    for row in result['discovery']:
        row['variant_artifacts'] = copy.deepcopy(all_pins)
        row['dispatcher_sha256'] = DISPATCHER
    for row in result['holdout']:
        row['variant_artifacts'] = copy.deepcopy(all_pins)
        row['dispatcher_sha256'] = DISPATCHER
    result['registry_sha256'] = p.digest(registry)
    result['request_sha256'] = p.digest(request)
    return result


@contextmanager
def mocked_native(infos):
    with mock.patch.object(v, 'describe', side_effect=lambda uid: copy.deepcopy(infos[uid])), \
         mock.patch.object(v, 'artifact_pins', side_effect=lambda uids: pins(infos, uids)), \
         mock.patch.object(v, 'source_digest', return_value=DISPATCHER):
        yield


class NativeRegistrationTests(unittest.TestCase):
    def test_registered_native_uses_empty_settings_and_bound_hardware_artifact(self):
        registry, request, observations, payload, _, infos = native_case()
        with mocked_native(infos):
            result = p.plan(registry, request, observations, payload, now=100.)
        native = next(row for row in result['candidates'] if row['candidate_uid'] == 'alternative')
        self.assertTrue(native['eligible'])
        self.assertEqual(native['variant_uid'], NATIVE)
        self.assertEqual(native['settings'], {})
        self.assertEqual(native['artifact_sha256'], NATIVE_ARTIFACT)

    def test_unsupported_native_variant_changed_artifact_and_hardware_pin_are_refused(self):
        registry, request, observations, payload, _, infos = native_case()
        unsupported = copy.deepcopy(registry)
        unsupported['variants'][1]['variant_uid'] = 'native-not-registered-v1'
        unsupported['estimates'][1]['variant_uid'] = 'native-not-registered-v1'
        with mocked_native(infos), self.assertRaises(p.Refused):
            p.plan(unsupported, request, observations, payload, now=100.)
        changed = copy.deepcopy(infos)
        changed[NATIVE]['artifact_sha256'] = 'c' * 64
        with mocked_native(changed), self.assertRaisesRegex(p.Refused, 'artifact'):
            p.plan(registry, request, observations, payload, now=100.)
        wrong_hardware = copy.deepcopy(infos)
        wrong_hardware[NATIVE]['capabilities_sha256'] = 'e' * 64
        with mocked_native(wrong_hardware), self.assertRaisesRegex(p.Refused, 'hardware'):
            p.plan(registry, request, observations, payload, now=100.)


class NativeMeasurementGateTests(unittest.TestCase):
    def test_worker_v1_cannot_load_native_variant(self):
        payload = w.encode_input([1])
        bundle = {
            'schema': 'omc-fit-worker-input/1', 'spec': w.make_spec('work:native-v1', payload),
            'payload_base64': base64.b64encode(payload).decode('ascii'),
            'candidates': [{'candidate_uid': 'native', 'variant_uid': NATIVE, 'settings': {}}],
            'protocol': protocol(samples_per_round=1), 'phase': 'discovery', 'round_index': 0,
            'affinity_cpu': 0,
        }
        with mock.patch.object(m.os, 'sched_getaffinity', return_value={0}), \
             mock.patch.object(m.os, 'sched_setaffinity') as affinity, \
             mock.patch.object(m.resource, 'setrlimit') as limits, \
             self.assertRaisesRegex(p.Refused, 'artifact pins'):
            m.worker(bundle)
        affinity.assert_not_called()
        limits.assert_not_called()

    def test_measurement_v1_cannot_claim_native_and_v2_rejects_each_pin_tamper(self):
        registry, request, observations, payload, original, infos = native_case()
        v1 = copy.deepcopy(original)
        v1['registry_sha256'] = p.digest(registry)
        v1['request_sha256'] = p.digest(request)
        with mocked_native(infos), self.assertRaisesRegex(p.Refused, 'native measurement requires artifact pins'):
            a.assess(registry, request, observations, payload, v1, now=100.)

        measurement = native_measurement(registry, request, original, infos)
        with mocked_native(infos):
            proposal = a.assess(registry, request, observations, payload, measurement, now=100.)
        self.assertEqual(proposal['selected_candidate_uid'], 'alternative')
        cases = []
        body = copy.deepcopy(measurement)
        body['variant_artifacts'][NATIVE]['build_sha256'] = 'f' * 64
        cases.append(body)
        dispatcher = copy.deepcopy(measurement)
        dispatcher['dispatcher_sha256'] = 'f' * 64
        cases.append(dispatcher)
        round_pin = copy.deepcopy(measurement)
        round_pin['discovery'][0]['variant_artifacts'][NATIVE]['artifact_sha256'] = 'f' * 64
        cases.append(round_pin)
        for changed in cases:
            with self.subTest(changed=changed['schema']):
                with mocked_native(infos), self.assertRaises(p.Refused):
                    a.assess(registry, request, observations, payload, changed, now=100.)

    def test_build_break_even_counts_only_compiler_time_and_warm_gain(self):
        registry, request, observations, payload, original, infos = native_case()
        measurement = native_measurement(registry, request, original, infos)
        with mocked_native(infos):
            proposal = a.assess(registry, request, observations, payload, measurement, now=100.)
        amortization = proposal['build_amortization']
        self.assertEqual(amortization['additional_selected_build_ns'], 94)
        self.assertEqual(amortization['all_candidate_builds_ns'], 108)
        self.assertEqual(amortization['median_warm_gain_ns'], '2000000')
        self.assertEqual(amortization['selected_build_break_even_calls'], 1)
        self.assertEqual(amortization['all_builds_break_even_calls'], 1)
        self.assertFalse(amortization['guaranteed'])
        self.assertEqual(amortization['scope'],
                         'COMPILER_TIME_ONLY; WARM_EXECUTE_VERIFY; EXCLUDES_STARTUP_LOAD_AND_SEARCH')


if __name__ == '__main__':
    unittest.main()
