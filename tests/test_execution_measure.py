import base64
import copy
import subprocess
import sys
import time
import unittest
from unittest import mock

from research.k01_workload_contract import workload as w
from scripts import execution_measure as m
from scripts import execution_plan as p
from tests.test_execution_plan import fixture


def protocol(**changes):
    result = {
        'discovery_rounds': 3, 'holdout_rounds': 5, 'samples_per_round': 2,
        'warmups': 1, 'loops': 1, 'seed': 7, 'max_seconds': 60,
    }
    result.update(changes)
    return result


def worker_bundle(*, candidates=None, affinity_cpu=0, **changes):
    payload = w.encode_input([2, -1, 7])
    result = {
        'schema': 'omc-fit-worker-input/1',
        'spec': w.make_spec('work:measure', payload),
        'payload_base64': base64.b64encode(payload).decode('ascii'),
        'candidates': candidates or [
            {'candidate_uid': 'baseline', 'variant_uid': 'scalar-exact-v1', 'settings': {}},
            {'candidate_uid': 'chunked', 'variant_uid': 'chunked-exact-v1', 'settings': {'chunk_size': 2}},
        ],
        'protocol': protocol(), 'phase': 'discovery', 'round_index': 0,
        'affinity_cpu': affinity_cpu,
    }
    result.update(changes)
    return result


class WorkerTests(unittest.TestCase):
    def safe_worker(self, bundle):
        with mock.patch.object(m.os, 'sched_getaffinity', return_value={0}), \
             mock.patch.object(m.os, 'sched_setaffinity') as affinity, \
             mock.patch.object(m.resource, 'setrlimit') as limit:
            result = m.worker(bundle)
        return result, affinity, limit

    def test_preflight_rejects_incorrect_k01_result(self):
        original = w.execute

        def incorrect(*args, **kwargs):
            result = original(*args, **kwargs)
            result['result'] = {'outcome': 'OK', 'sum_decimal': '999', 'count': 1}
            return result

        with mock.patch.object(m.os, 'sched_getaffinity', return_value={0}), \
             mock.patch.object(m.os, 'sched_setaffinity'), \
             mock.patch.object(m.resource, 'setrlimit'), \
             mock.patch.object(m.w, 'execute', side_effect=incorrect):
            with self.assertRaises(w.ContractError):
                m.worker(worker_bundle())

    def test_seeded_order_is_repeatable_and_covers_every_candidate_each_block(self):
        first, affinity, limits = self.safe_worker(worker_bundle())
        second, _, _ = self.safe_worker(worker_bundle())
        first_order = [row['candidate_uid'] for row in first['samples']]
        second_order = [row['candidate_uid'] for row in second['samples']]
        self.assertEqual(first_order, second_order)
        self.assertEqual(len(first_order), 4)
        for offset in range(0, len(first_order), 2):
            self.assertEqual(set(first_order[offset:offset + 2]), {'baseline', 'chunked'})
        affinity.assert_called_once_with(0, {0})
        self.assertEqual(limits.call_count, 3)

    def test_protocol_rejects_bool_and_out_of_bounds_values(self):
        for changes in ({'warmups': True}, {'max_seconds': 61}, {'discovery_rounds': 2}):
            with self.subTest(changes=changes):
                with self.assertRaises(p.Refused):
                    m.validate_protocol(protocol(**changes))

    def test_worker_refuses_untrusted_variant_settings_or_cpu(self):
        cases = (
            worker_bundle(candidates=[{'candidate_uid': 'x', 'variant_uid': 'anything', 'settings': {}}]),
            worker_bundle(candidates=[{'candidate_uid': 'x', 'variant_uid': 'scalar-exact-v1', 'settings': {'x': 1}}]),
            worker_bundle(affinity_cpu=3),
        )
        for bundle in cases:
            with self.subTest(bundle=bundle):
                with mock.patch.object(m.os, 'sched_getaffinity', return_value={0}), \
                     mock.patch.object(m.os, 'sched_setaffinity') as affinity, \
                     mock.patch.object(m.resource, 'setrlimit') as limit:
                    with self.assertRaises(p.Refused):
                        m.worker(bundle)
                affinity.assert_not_called()
                limit.assert_not_called()


class ParentRunnerTests(unittest.TestCase):
    def fresh_observation(self):
        registry, request, observations, payload = fixture()
        observations[0]['observed_at_epoch'] = time.time()
        registry['hosts'][0]['memory_limit_bytes'] = m.WORKER_MEMORY_BYTES
        observations[0]['memory_available_bytes'] = (
            m.WORKER_MEMORY_BYTES + registry['hosts'][0]['memory_reserve_bytes'])
        return registry, request, observations[0], payload

    def test_measure_refuses_ineligible_candidate_before_launching_worker(self):
        registry, request, observation, payload = self.fresh_observation()
        registry['variants'][1]['memory_required_bytes'] = m.WORKER_MEMORY_BYTES + 1
        launcher = mock.Mock(side_effect=AssertionError('worker must not start'))
        with mock.patch.object(m, 'observe', return_value=observation):
            with self.assertRaisesRegex(p.Refused, 'eligible'):
                m.measure(registry, request, payload, 'host:one', protocol(), launcher=launcher)
        launcher.assert_not_called()

    def test_measure_refuses_worker_source_mismatch(self):
        registry, request, observation, payload = self.fresh_observation()
        launcher = mock.Mock(return_value={'artifact_sha256': '0' * 64, 'harness_sha256': '0' * 64})
        with mock.patch.object(m, 'observe', return_value=observation):
            with self.assertRaisesRegex(p.Refused, 'source changed'):
                m.measure(registry, request, payload, 'host:one', protocol(), launcher=launcher)
        launcher.assert_called_once()

    def test_measure_refuses_when_wall_budget_is_exhausted_before_worker(self):
        registry, request, observation, payload = self.fresh_observation()
        launcher = mock.Mock(side_effect=AssertionError('worker must not start'))
        with mock.patch.object(m, 'observe', return_value=observation), \
             mock.patch.object(m.time, 'monotonic', side_effect=[0, 61]):
            with self.assertRaisesRegex(p.Refused, 'wall budget exhausted'):
                m.measure(registry, request, payload, 'host:one', protocol(), launcher=launcher)
        launcher.assert_not_called()

    def test_run_worker_uses_only_fixed_isolated_python_argv(self):
        bundle = worker_bundle()
        bundle['command'] = ['untrusted', 'shell', 'text']
        completed = subprocess.CompletedProcess(args=[], returncode=0, stdout=b'{}', stderr=b'')
        with mock.patch.object(m.subprocess, 'run', return_value=completed) as run:
            self.assertEqual(m.run_worker(bundle, 12.5), {})
        argv = run.call_args.args[0]
        self.assertEqual(argv[:4], [sys.executable, '-I', '-B', '-S'])
        self.assertEqual(argv[-1], '_worker')
        self.assertNotIn('untrusted', argv)
        self.assertEqual(run.call_args.kwargs['timeout'], 12.5)
        self.assertEqual(run.call_args.kwargs['cwd'], m.ROOT)


if __name__ == '__main__':
    unittest.main()
