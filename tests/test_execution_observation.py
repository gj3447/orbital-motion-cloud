import hashlib
import json
import unittest
from unittest.mock import patch

from scripts import execution_observation as observation


class CpuFeatureTests(unittest.TestCase):
    def test_cpu_features_intersects_each_record(self):
        text = 'processor : 0\nflags : aes avx sse\n\nprocessor : 1\nflags : aes sse svm\n'
        with patch.object(observation.Path, 'read_text', return_value=text):
            self.assertEqual(observation.cpu_features(), ['aes', 'sse'])

    def test_cpu_features_missing_or_heterogeneous(self):
        with patch.object(observation.Path, 'read_text', return_value='processor : 0\n'):
            self.assertIsNone(observation.cpu_features())
        mixed = 'processor : 0\nflags : aes avx\n\nprocessor : 1\nmodel name : unknown\n'
        with patch.object(observation.Path, 'read_text', return_value=mixed):
            self.assertIsNone(observation.cpu_features())
        empty = 'processor : 0\nFeatures : \n'
        with patch.object(observation.Path, 'read_text', return_value=empty):
            self.assertIsNone(observation.cpu_features())
        text = 'processor : 0\nFeatures : neon aes\n\nprocessor : 1\nFeatures : aes crc32\n'
        with patch.object(observation.Path, 'read_text', return_value=text):
            self.assertEqual(observation.cpu_features(), ['aes'])

    def test_cpu_features_empty_intersection_is_known_empty(self):
        text = 'processor : 0\nflags : aes\n\nprocessor : 1\nflags : sse\n\nHardware : ARM metadata\n'
        with patch.object(observation.Path, 'read_text', return_value=text):
            self.assertEqual(observation.cpu_features(), [])


class ObservationTests(unittest.TestCase):
    def test_memory_failure_is_partial(self):
        with patch.object(observation, 'cpu_features', return_value=None), \
             patch.object(observation.Path, 'read_text', return_value='boot\n'), \
             patch.object(observation.placement, 'memory', side_effect=OSError('unavailable')), \
             patch.object(observation.shutil, 'disk_usage') as disk:
            disk.return_value.free = 123
            result = observation.observe('host:test')
        self.assertEqual(result['status'], 'PARTIAL')
        self.assertIsNone(result['memory_available_bytes'])
        self.assertIsNone(result['memory_basis'])
        self.assertEqual(result['outside_namespace_constraints'], 'UNKNOWN')
        self.assertIn({'source': 'memory', 'error': 'OSError'}, result['errors'])

    def test_boot_and_disk_failures_are_partial(self):
        memory = {'available_bound_bytes': 1, 'basis': 'test', 'outside_namespace_constraints': 'UNKNOWN'}
        with patch.object(observation, 'cpu_features', return_value=None), \
             patch.object(observation.Path, 'read_text', side_effect=OSError('boot unavailable')), \
             patch.object(observation.placement, 'memory', return_value=memory), \
             patch.object(observation.shutil, 'disk_usage', side_effect=OSError('disk unavailable')):
            result = observation.observe('host:test')
        self.assertEqual(result['status'], 'PARTIAL')
        self.assertIsNone(result['boot_id'])
        self.assertIsNone(result['disk_available_bytes'])
        self.assertIn({'source': 'boot_id', 'error': 'OSError'}, result['errors'])
        self.assertIn({'source': 'disk', 'error': 'OSError'}, result['errors'])

    def test_host_and_ttl_must_be_bounded_tokens(self):
        for host_uid, ttl_seconds in [('bad host', 90), ('host:test', 0), ('host:test', 91), ('host:test', True)]:
            with self.subTest(host_uid=host_uid, ttl_seconds=ttl_seconds):
                with self.assertRaises(ValueError):
                    observation.observe(host_uid, ttl_seconds=ttl_seconds)

    def test_time_is_captured_before_reads(self):
        calls = []
        def now():
            calls.append('time')
            return 12.5
        def boot():
            calls.append('boot')
            return 'boot\n'
        def memory():
            calls.append('memory')
            return {'available_bound_bytes': 5, 'basis': 'test', 'outside_namespace_constraints': 'UNKNOWN'}
        with patch.object(observation, 'cpu_features', side_effect=lambda: calls.append('cpu') or None), \
             patch.object(observation.time, 'time', side_effect=now), \
             patch.object(observation.Path, 'read_text', side_effect=boot), \
             patch.object(observation.placement, 'memory', side_effect=memory), \
             patch.object(observation.shutil, 'disk_usage') as disk:
            disk.side_effect = lambda path: calls.append('disk') or type('Disk', (), {'free': 9})()
            result = observation.observe('host:test')
        self.assertEqual(result['observed_at_epoch'], 12.5)
        self.assertEqual(calls[0], 'time')

    def test_digest_is_stable_and_canonical(self):
        value = {'z': ['x'], 'a': 1}
        expected = hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=True,
                                             separators=(',', ':'), allow_nan=False).encode('ascii')).hexdigest()
        self.assertEqual(observation.digest(value), expected)
        self.assertEqual(observation.digest(value), observation.digest({'a': 1, 'z': ['x']}))

    def test_observation_never_uses_subprocess(self):
        with patch.object(observation, 'cpu_features', return_value=None), \
             patch.object(observation.Path, 'read_text', return_value='boot\n'), \
             patch.object(observation.placement, 'memory', return_value={
                 'available_bound_bytes': 1, 'basis': 'test', 'outside_namespace_constraints': 'UNKNOWN'}), \
             patch.object(observation.shutil, 'disk_usage') as disk, \
             patch('subprocess.run', side_effect=AssertionError('must not execute')):
            disk.return_value.free = 2
            self.assertEqual(observation.observe('host:test')['status'], 'OK')


if __name__ == '__main__':
    unittest.main()
