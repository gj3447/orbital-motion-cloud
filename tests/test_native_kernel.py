import _ctypes
import ctypes
import random
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from research.k01_workload_contract import workload as w


ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / 'native' / 'sum_i64.c'
HEADER = bytes.fromhex('4f4d434936340001')
OK, DOMAIN_ERROR, INVALID_INPUT = 0, 1, 2


class NativeKernelTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if shutil.which('gcc') is None:
            raise unittest.SkipTest('gcc is required for native kernel tests')
        cls.temporary_directory = tempfile.TemporaryDirectory()
        library_path = Path(cls.temporary_directory.name) / 'libomc_sum_i64.so'
        subprocess.run([
            'gcc', '-std=c11', '-O2', '-Wall', '-Wextra', '-Werror',
            '-shared', '-fPIC', str(SOURCE), '-o', str(library_path),
        ], check=True, cwd=ROOT, capture_output=True)
        cls.library = ctypes.CDLL(str(library_path))
        cls.function = cls.library.omc_sum_i64
        cls.function.argtypes = [
            ctypes.POINTER(ctypes.c_ubyte), ctypes.c_size_t,
            ctypes.POINTER(ctypes.c_int64), ctypes.POINTER(ctypes.c_uint32),
        ]
        cls.function.restype = ctypes.c_int

    @classmethod
    def tearDownClass(cls):
        library = cls.library
        cls.function = None
        cls.library = None
        try:
            # ctypes keeps dlopen handles live for the process lifetime.  On an
            # NFS TMPDIR that leaves an .nfs file behind and blocks rmdir.
            if sys.platform.startswith('linux'):
                _ctypes.dlclose(library._handle)
        finally:
            del library
            cls.temporary_directory.cleanup()

    @classmethod
    def call(cls, payload, *, null_payload=False, null_sum=False, null_count=False):
        buffer = None
        if not null_payload:
            buffer = (ctypes.c_ubyte * len(payload)).from_buffer_copy(payload)
        sum_out = ctypes.c_int64(0x12345678)
        count_out = ctypes.c_uint32(0x9ABCDEF0)
        status = cls.function(
            None if null_payload else buffer, len(payload),
            None if null_sum else ctypes.byref(sum_out),
            None if null_count else ctypes.byref(count_out),
        )
        return status, sum_out.value, count_out.value

    def assert_native_matches_oracle(self, values):
        payload = w.encode_input(values)
        expected = w.oracle(values)
        status, result, count = self.call(payload)
        if expected['outcome'] == 'OK':
            self.assertEqual((status, result, count), (OK, int(expected['sum_decimal']), len(values)))
        else:
            self.assertEqual(status, DOMAIN_ERROR)
            self.assertEqual(result, 0x12345678, 'overflow must not write sum')
            self.assertEqual(count, len(values), 'valid overflow reports its parsed count')

    def test_differential_cases_include_cancellation_and_final_overflow(self):
        cases = [
            [], [0], [1], [-1], [w.MIN_I64], [w.MAX_I64],
            [w.MAX_I64, 1, -1], [w.MIN_I64, -1, 1],
            [w.MAX_I64, w.MAX_I64, -w.MAX_I64],
            [w.MIN_I64, w.MIN_I64, w.MAX_I64, 1],
            [w.MAX_I64, 1], [w.MIN_I64, -1],
            [w.MAX_I64] * w.MAX_ITEMS,
            [w.MAX_I64, w.MAX_I64, -w.MAX_I64, -w.MAX_I64] * (w.MAX_ITEMS // 4),
        ]
        rng = random.Random(20261016)
        for _ in range(80):
            cases.append([rng.choice([w.MIN_I64, w.MAX_I64, -9, -1, 0, 1, 7, 1 << 53])
                          for _ in range(rng.randrange(0, 97))])
        for values in cases:
            with self.subTest(items=len(values), sample=values[:4]):
                self.assert_native_matches_oracle(values)

    def test_invalid_wire_never_writes_outputs(self):
        good = w.encode_input([4, -3])
        malformed = [
            b'', good[:11], good[:-1], good + b'\x00', b'X' + good[1:],
            HEADER + struct.pack('<I', w.MAX_ITEMS + 1),
            HEADER + struct.pack('<I', 2) + struct.pack('<q', 4),
        ]
        for payload in malformed:
            with self.subTest(length=len(payload), prefix=payload[:8]):
                status, result, count = self.call(payload)
                self.assertEqual(status, INVALID_INPUT)
                self.assertEqual(result, 0x12345678)
                self.assertEqual(count, 0x9ABCDEF0)

    def test_null_abi_arguments_are_invalid_and_do_not_write_present_outputs(self):
        payload = w.encode_input([1])
        for options in ({'null_payload': True}, {'null_sum': True}, {'null_count': True}):
            with self.subTest(options=options):
                status, result, count = self.call(payload, **options)
                self.assertEqual(status, INVALID_INPUT)
                self.assertEqual(result, 0x12345678)
                self.assertEqual(count, 0x9ABCDEF0)

    def test_ubsan_standalone_smoke(self):
        executable = Path(self.temporary_directory.name) / 'omc_sum_i64_ubsan'
        build = subprocess.run([
            'gcc', '-std=c11', '-O2', '-fsanitize=undefined', '-fno-sanitize-recover=undefined',
            '-DOMC_STANDALONE_TEST', str(SOURCE), '-o', str(executable),
        ], cwd=ROOT, capture_output=True, text=True)
        self.assertEqual(build.returncode, 0, build.stderr)
        run = subprocess.run([str(executable)], cwd=ROOT, capture_output=True, text=True)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(run.stderr, '', 'UBSan diagnostics are test failures')


if __name__ == '__main__':
    unittest.main()
