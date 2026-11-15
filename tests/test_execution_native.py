import copy
import _ctypes
import platform
import shutil
import tempfile
import unittest
from unittest import mock

from research.k01_workload_contract import workload as w
from scripts import execution_native as n
from scripts import execution_observation as o


@unittest.skipUnless(platform.system() == 'Linux' and platform.machine() in ('x86_64', 'amd64') and
                     shutil.which('gcc') == '/usr/bin/gcc', 'fixed native compiler unavailable')
class NativeExecutionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._cache = n.CACHE
        cls._temporary_cache = tempfile.TemporaryDirectory(prefix='omc-native-test-')
        n.CACHE = n.Path(cls._temporary_cache.name)
        n._HANDLES.clear(); n._BOUND.clear()
        cls.descriptor = n.build('native-i128-generic-v1')

    @classmethod
    def tearDownClass(cls):
        cls._close_test_handles()
        n._HANDLES.clear(); n._BOUND.clear()
        n.CACHE = cls._cache
        cls._temporary_cache.cleanup()

    def tearDown(self):
        self._close_test_handles()
        n._HANDLES.clear()
        n._BOUND.clear()

    @classmethod
    def _close_test_handles(cls):
        # These tests load only their own temporary-cache libraries.  Explicit
        # dlclose prevents NFS's deferred .nfs files from blocking rmtree.
        seen = set()
        for entry in n._HANDLES.values():
            if not isinstance(entry, tuple) or len(entry) != 2:
                continue
            library, _ = entry
            handle = getattr(library, '_handle', None)
            if type(handle) is int and handle not in seen:
                _ctypes.dlclose(handle)
                seen.add(handle)

    def test_build_describe_and_execute_exact_contract(self):
        descriptor = n.describe('native-i128-generic-v1')
        self.assertEqual(descriptor['artifact_sha256'], n.artifact_digest('native-i128-generic-v1'))
        payload = w.encode_input([w.MAX_I64, 1, -1, w.MIN_I64, 2])
        spec = w.make_spec('work:native', payload)
        candidate = n.execute(spec, payload, 'native-i128-generic-v1', 'attempt:one')
        self.assertEqual(candidate['execution'], {})
        self.assertTrue(n.verify_result(spec, payload, candidate))

    def test_verifier_rejects_fabricated_result_and_pins(self):
        payload = w.encode_input([1, 2])
        spec = w.make_spec('work:native', payload)
        candidate = n.execute(spec, payload, 'native-i128-generic-v1', 'attempt:two')
        for mutate in (lambda c: c['result'].update(sum_decimal='9'),
                       lambda c: c.update(native_build_sha256='0' * 64),
                       lambda c: c.update(execution={'chunk_size': 1})):
            broken = copy.deepcopy(candidate)
            mutate(broken)
            if broken['result'] != candidate['result']:
                broken['result_sha256'] = w.sha256(n._canonical(broken['result']))
            with self.assertRaises(n.NativeError):
                n.verify_result(spec, payload, broken)

    def test_refuses_tampered_descriptor_before_loading(self):
        descriptor = n.describe('native-i128-generic-v1')
        broken = dict(descriptor); broken['flags'] = []
        with self.assertRaises(n.NativeError):
            n._validate_descriptor(broken, 'native-i128-generic-v1')

    def test_fixed_compiler_argv_and_clean_environment(self):
        environment = n._clean_env()
        self.assertNotIn('LD_PRELOAD', environment)
        self.assertNotIn('COMPILER_PATH', environment)
        self.assertEqual(n.COMPILER, n.Path('/usr/bin/gcc'))

    def test_native_capability_profile_matches_observer_exactly(self):
        with mock.patch.object(n.platform, 'machine', return_value='x86_64'), \
             mock.patch.object(n.platform, 'system', return_value='Linux'), \
             mock.patch.object(n.platform, 'python_implementation', return_value='CPython'), \
             mock.patch.object(n.platform, 'python_version_tuple', return_value=('3', '12', '1')), \
             mock.patch.object(n, 'cpu_features', return_value=['sse2']), \
             mock.patch.object(o, 'cpu_features', return_value=['sse2']):
            observed = o.observe('host:one')['capabilities']
            self.assertEqual(n._capabilities(), observed)
            self.assertEqual(n._sha(n._canonical(n._capabilities())), o.digest(observed))

    def test_same_binary_does_not_cross_profile_build_descriptor(self):
        generic = dict(self.descriptor)
        host = dict(self.descriptor)
        host['variant_uid'] = 'native-i128-host-v1'
        host['flags'] = list(n._FLAGS['native-i128-host-v1'])
        host['build_sha256'] = n._identity(host)
        library = mock.Mock()
        library.omc_sum_i64 = mock.Mock()
        n._HANDLES.clear(); n._BOUND.clear()
        with mock.patch.object(n, 'describe', side_effect=[generic, host]), \
             mock.patch.object(n.ctypes, 'CDLL', return_value=library) as loader:
            first = n.prepare('native-i128-generic-v1')
            second = n.prepare('native-i128-host-v1')
        self.assertEqual(loader.call_count, 1)
        self.assertEqual(first[0]['variant_uid'], 'native-i128-generic-v1')
        self.assertEqual(second[0]['variant_uid'], 'native-i128-host-v1')

    def test_execute_defers_oracle_check_to_verifier(self):
        payload = w.encode_input([1])
        spec = w.make_spec('work:native', payload)
        n._BOUND['native-i128-generic-v1'] = (self.descriptor, mock.Mock())
        with mock.patch.object(n, '_native_result', return_value={'outcome': 'OK', 'sum_decimal': '99', 'count': 1}), \
             mock.patch.object(n.w, 'oracle', side_effect=AssertionError('execute must not verify')):
            candidate = n.execute(spec, payload, 'native-i128-generic-v1', 'attempt:deferred')
        self.assertEqual(candidate['result']['sum_decimal'], '99')
        with self.assertRaises(n.NativeError):
            n.verify_result(spec, payload, candidate)

    def test_wire_aware_validator_matches_k01_spec_contract(self):
        payload = w.encode_input([w.MIN_I64, 0, w.MAX_I64])
        spec = w.make_spec('work:native', payload)
        self.assertEqual(n.validate_native_spec(spec, payload), 3)
        malformed = []
        wrong = copy.deepcopy(spec); wrong['input_sha256'] = '0' * 64; malformed.append((wrong, payload))
        wrong = copy.deepcopy(spec); wrong['input_items'] = 4; malformed.append((wrong, payload))
        wrong = copy.deepcopy(spec); wrong['contract_revision'] = True; malformed.append((wrong, payload))
        wrong = copy.deepcopy(spec); wrong['extra'] = 'no'; malformed.append((wrong, payload))
        malformed.append((spec, payload + b'\x00'))
        for invalid_spec, invalid_payload in malformed:
            with self.subTest(spec=invalid_spec, payload=invalid_payload):
                with self.assertRaises(n.NativeError):
                    n.validate_native_spec(invalid_spec, invalid_payload)


if __name__ == '__main__':
    unittest.main()
