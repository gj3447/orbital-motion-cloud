#!/usr/bin/env python3
"""Bounded local native K01 adapter; builds only the owned C kernel."""
import argparse
import ctypes
import hashlib
import json
import os
from pathlib import Path
import platform
import shutil
import stat
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from research.k01_workload_contract import workload as w
from scripts.execution_observation import cpu_features


CACHE = ROOT / '.local' / 'native'
KERNEL = ROOT / 'native' / 'sum_i64.c'
COMPILER = Path('/usr/bin/gcc')
NATIVE_VARIANTS = ('native-i128-generic-v1', 'native-i128-host-v1')
_BASE_FLAGS = ('-std=c11', '-O3', '-fPIC', '-shared', '-Wall', '-Wextra', '-Werror')
_FLAGS = {
    'native-i128-generic-v1': _BASE_FLAGS + ('-march=x86-64', '-mtune=generic'),
    'native-i128-host-v1': _BASE_FLAGS + ('-march=native', '-mtune=native'),
}
_HANDLES = {}
_BOUND = {}


class NativeError(ValueError):
    pass


def _require(value, message):
    if not value:
        raise NativeError(message)


def _canonical(value):
    try:
        return json.dumps(value, sort_keys=True, ensure_ascii=True, separators=(',', ':'),
                          allow_nan=False).encode('ascii')
    except (TypeError, ValueError) as error:
        raise NativeError('canonical JSON value required') from error


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _file_sha(path):
    try:
        return _sha(path.read_bytes())
    except OSError as error:
        raise NativeError('required owned file is unavailable') from error


def _capabilities():
    return {'architecture': platform.machine(), 'system': platform.system(),
            'python_implementation': platform.python_implementation(),
            'python_version': [int(value) for value in platform.python_version_tuple()],
            'cpu_features': cpu_features(), 'execution_scope': 'OS_VISIBLE_ONLY'}


def _validate_platform():
    caps = _capabilities()
    _require(caps['system'] == 'Linux' and caps['architecture'] in ('x86_64', 'amd64'),
             'native variants require Linux x86_64')
    _require(caps['cpu_features'] is not None, 'CPU capability observation unavailable')
    return caps


def _compiler_version():
    _require(COMPILER.is_file(), 'fixed compiler is unavailable')
    try:
        result = subprocess.run([str(COMPILER), '--version'], capture_output=True, check=True,
                                timeout=5, cwd=str(ROOT), env=_clean_env())
    except (OSError, subprocess.SubprocessError) as error:
        raise NativeError('fixed compiler version is unavailable') from error
    return result.stdout.decode('utf-8', errors='strict').strip()


def _clean_env():
    # GCC needs a linker lookup; provide a fixed minimal search path rather than
    # inheriting a caller-controlled one along with compiler injection variables.
    return {'PATH': '/usr/bin:/bin', 'LC_ALL': 'C'}


def _identity(descriptor):
    stable = dict(descriptor)
    stable.pop('build_elapsed_ns', None)
    stable.pop('build_reused', None)
    stable.pop('build_sha256', None)
    return _sha(_canonical(stable))


def _validate_uid(variant_uid):
    _require(variant_uid in NATIVE_VARIANTS, 'unregistered native variant')


def _artifact_path(variant_uid, artifact_sha256):
    _validate_uid(variant_uid)
    _require(type(artifact_sha256) is str and len(artifact_sha256) == 64 and
             all(char in '0123456789abcdef' for char in artifact_sha256), 'invalid artifact digest')
    return CACHE / variant_uid / (artifact_sha256 + '.so')


def _descriptor_path(variant_uid):
    _validate_uid(variant_uid)
    return CACHE / variant_uid / 'artifact.json'


def _validate_descriptor(descriptor, variant_uid):
    _validate_uid(variant_uid)
    fields = {'schema', 'variant_uid', 'artifact_sha256', 'build_sha256', 'build_elapsed_ns',
              'build_reused', 'kernel_sha256', 'adapter_sha256', 'definition_sha256',
              'compiler_sha256', 'compiler_version', 'flags', 'capabilities_sha256',
              'requirements'}
    _require(type(descriptor) is dict and set(descriptor) == fields, 'native descriptor fields')
    _require(descriptor['schema'] == 'omc-native-artifact/1' and descriptor['variant_uid'] == variant_uid,
             'native descriptor identity')
    _require(descriptor['flags'] == list(_FLAGS[variant_uid]), 'native compiler flags')
    _require(type(descriptor['build_elapsed_ns']) is int and descriptor['build_elapsed_ns'] >= 0,
             'native build duration')
    _require(type(descriptor['build_reused']) is bool, 'native reused flag')
    for field in ('artifact_sha256', 'build_sha256', 'kernel_sha256', 'adapter_sha256',
                  'definition_sha256', 'compiler_sha256', 'capabilities_sha256'):
        _require(type(descriptor[field]) is str and len(descriptor[field]) == 64 and
                 all(char in '0123456789abcdef' for char in descriptor[field]), 'native digest')
    _require(descriptor['build_sha256'] == _identity(descriptor), 'native build identity')
    _require(descriptor['kernel_sha256'] == _file_sha(KERNEL), 'native kernel source changed')
    _require(descriptor['adapter_sha256'] == _file_sha(Path(__file__)), 'native adapter source changed')
    _require(descriptor['definition_sha256'] == w.DEFINITION_SHA256, 'native definition changed')
    _require(descriptor['compiler_sha256'] == _file_sha(COMPILER) and
             descriptor['compiler_version'] == _compiler_version(), 'native compiler changed')
    caps = _validate_platform()
    _require(descriptor['capabilities_sha256'] == _sha(_canonical(caps)), 'native capabilities changed')
    requirements = {'architectures': ['x86_64'], 'system': 'Linux',
                    'capabilities_sha256': descriptor['capabilities_sha256']}
    _require(descriptor['requirements'] == requirements, 'native requirements changed')
    artifact = _artifact_path(variant_uid, descriptor['artifact_sha256'])
    _require(artifact.is_file() and not artifact.is_symlink() and
             stat.S_ISREG(artifact.stat().st_mode) and _file_sha(artifact) == descriptor['artifact_sha256'],
             'native binary changed or unavailable')


def describe(variant_uid):
    """Return a current, fully pinned descriptor without loading the library."""
    path = _descriptor_path(variant_uid)
    try:
        descriptor = json.loads(path.read_text(encoding='ascii'))
    except (OSError, ValueError, UnicodeError) as error:
        raise NativeError('native artifact descriptor is unavailable') from error
    _validate_descriptor(descriptor, variant_uid)
    return descriptor


def build(variant_uid):
    """Build the fixed owned source or return a verified immutable cached artifact."""
    _validate_uid(variant_uid)
    try:
        descriptor = describe(variant_uid)
        reused = dict(descriptor)
        reused['build_reused'] = True
        # Reuse is a reporting state, not part of the stable build identity.
        reused['build_sha256'] = _identity(reused)
        return reused
    except NativeError:
        pass
    caps = _validate_platform()
    kernel_sha, adapter_sha, compiler_sha = _file_sha(KERNEL), _file_sha(Path(__file__)), _file_sha(COMPILER)
    compiler_version = _compiler_version()
    target_dir = _descriptor_path(variant_uid).parent
    target_dir.mkdir(parents=True, exist_ok=True)
    # Compiler scratch follows TMPDIR.  Publishing uses a staging file below
    # the managed cache so the final content-addressed rename is atomic.
    with tempfile.TemporaryDirectory(prefix='omc-native-build-') as temp:
        output = Path(temp) / 'artifact.so'
        started = time.perf_counter_ns()
        try:
            result = subprocess.run([str(COMPILER), *_FLAGS[variant_uid], '-o', str(output), str(KERNEL)],
                                    capture_output=True, timeout=30, cwd=str(ROOT), env=_clean_env())
        except (OSError, subprocess.SubprocessError) as error:
            raise NativeError('native compiler failed') from error
        elapsed = time.perf_counter_ns() - started
        _require(result.returncode == 0 and output.is_file(), 'native compiler failed')
        artifact_sha = _file_sha(output)
        destination = _artifact_path(variant_uid, artifact_sha)
        if destination.exists():
            _require(_file_sha(destination) == artifact_sha, 'immutable native artifact collision')
        else:
            with tempfile.NamedTemporaryFile(dir=target_dir, prefix='.artifact-', suffix='.so.tmp', delete=False) as stream:
                staging = Path(stream.name)
            try:
                shutil.copyfile(output, staging)
                _require(_file_sha(staging) == artifact_sha, 'native staging changed')
                os.replace(staging, destination)
            finally:
                if staging.exists():
                    staging.unlink()
    descriptor = {'schema': 'omc-native-artifact/1', 'variant_uid': variant_uid,
                  'artifact_sha256': artifact_sha, 'build_sha256': '', 'build_elapsed_ns': elapsed,
                  'build_reused': False, 'kernel_sha256': kernel_sha, 'adapter_sha256': adapter_sha,
                  'definition_sha256': w.DEFINITION_SHA256, 'compiler_sha256': compiler_sha,
                  'compiler_version': compiler_version, 'flags': list(_FLAGS[variant_uid]),
                  'capabilities_sha256': _sha(_canonical(caps)),
                  'requirements': {'architectures': ['x86_64'], 'system': 'Linux',
                                   'capabilities_sha256': _sha(_canonical(caps))}}
    descriptor['build_sha256'] = _identity(descriptor)
    with tempfile.NamedTemporaryFile(dir=target_dir, prefix='.artifact-', suffix='.json.tmp', delete=False) as stream:
        temporary = Path(stream.name)
        stream.write(_canonical(descriptor))
    os.replace(temporary, _descriptor_path(variant_uid))
    _validate_descriptor(descriptor, variant_uid)
    return descriptor


def artifact_digest(variant_uid):
    return describe(variant_uid)['artifact_sha256']


def prepare(variant_uid):
    """Validate and bind once per process; timed calls use the cached immutable handle."""
    descriptor = describe(variant_uid)
    sha = descriptor['artifact_sha256']
    if sha not in _HANDLES:
        library = ctypes.CDLL(str(_artifact_path(variant_uid, sha)))
        function = library.omc_sum_i64
        function.argtypes = (ctypes.POINTER(ctypes.c_ubyte), ctypes.c_size_t,
                             ctypes.POINTER(ctypes.c_int64), ctypes.POINTER(ctypes.c_uint32))
        function.restype = ctypes.c_int
        _HANDLES[sha] = (library, function)
    # Identical binary bytes can have distinct generic/host provenance.  Share
    # the CDLL function only; preserve the descriptor by variant profile.
    _BOUND[variant_uid] = (descriptor, _HANDLES[sha][1])
    return _BOUND[variant_uid]


def _native_result(payload, function):
    raw = (ctypes.c_ubyte * len(payload)).from_buffer_copy(payload)
    total, count = ctypes.c_int64(), ctypes.c_uint32()
    code = function(raw, len(payload), ctypes.byref(total), ctypes.byref(count))
    _require(code in (0, 1, 2), 'native ABI status')
    _require(code != 2, 'native kernel rejected valid input')
    return ({'outcome': 'OK', 'sum_decimal': str(total.value), 'count': count.value}
            if code == 0 else {'outcome': 'DOMAIN_ERROR', 'code': 'SUM_OUT_OF_I64_RANGE'})


def validate_native_spec(spec, payload):
    """Validate the K01 wire/spec without materializing all Python integers.

    The C ABI parses the integer records. Full independent decoding and the
    oracle remain in the separately timed verification stage, included in the
    reported execute-plus-verify duration.
    """
    _require(type(payload) is bytes and 12 <= len(payload) <= 12 + 8 * w.MAX_ITEMS,
             'payload bounds/type')
    _require(payload[:8] == w.HEADER, 'input encoding revision')
    count = int.from_bytes(payload[8:12], 'little')
    _require(count <= w.MAX_ITEMS and len(payload) == 12 + 8 * count,
             'count or trailing/truncated bytes')
    _require(type(spec) is dict and type(spec.get('workload_uid')) is str and
             w.TOKEN.fullmatch(spec['workload_uid']), 'workload UID')
    expected = {'schema': 'omc-workload-spec/1', 'workload_uid': spec['workload_uid'],
                'contract_uid': w.CONTRACT_UID, 'contract_revision': 1,
                'definition_sha256': w.DEFINITION_SHA256, 'model': 'TASK', 'effect': 'PURE',
                'input_encoding': 'omc-i64le/1', 'input_sha256': w.sha256(payload),
                'input_items': count}
    _require(_canonical(spec) == _canonical(expected), 'spec contract/input mismatch')
    return count


def execute(spec, payload, variant_uid, attempt_uid, *, chunk_size=32):
    validate_native_spec(spec, payload)
    _require(type(attempt_uid) is str and w.TOKEN.fullmatch(attempt_uid), 'attempt identity')
    _require(chunk_size == 32, 'native variants have no execution settings')
    # Measurement workers call prepare at their pin boundary.  This fast path
    # deliberately avoids source/capability reads in each timed invocation.
    binding = _BOUND.get(variant_uid)
    descriptor, function = prepare(variant_uid) if binding is None else binding
    result = _native_result(payload, function)
    return {'schema': 'omc-native-result-candidate/1', 'semantic_sha256': w.semantic_digest(spec),
            'input_sha256': w.sha256(payload), 'definition_sha256': w.DEFINITION_SHA256,
            'variant': variant_uid, 'artifact_sha256': descriptor['artifact_sha256'],
            'native_build_sha256': descriptor['build_sha256'], 'attempt_uid': attempt_uid,
            'execution': {}, 'result': result, 'result_sha256': w.sha256(_canonical(result))}


def verify_result(spec, payload, candidate, *, cancelled=False):
    _require(type(cancelled) is bool and not cancelled, 'cancelled or invalid cancellation state')
    values = w.validate_spec(spec, payload)
    fields = {'schema', 'semantic_sha256', 'input_sha256', 'definition_sha256', 'variant',
              'artifact_sha256', 'native_build_sha256', 'attempt_uid', 'execution', 'result', 'result_sha256'}
    _require(type(candidate) is dict and set(candidate) == fields, 'candidate fields')
    _require(candidate['schema'] == 'omc-native-result-candidate/1', 'candidate schema')
    _require(candidate['semantic_sha256'] == w.semantic_digest(spec) and
             candidate['input_sha256'] == spec['input_sha256'] and
             candidate['definition_sha256'] == w.DEFINITION_SHA256, 'candidate identity')
    # As above, the caller's pin boundary has already validated a prepared
    # immutable library.  Standalone verification prepares (and validates) it.
    binding = _BOUND.get(candidate['variant'])
    descriptor, _ = prepare(candidate['variant']) if binding is None else binding
    _require(candidate['artifact_sha256'] == descriptor['artifact_sha256'] and
             candidate['native_build_sha256'] == descriptor['build_sha256'], 'native artifact pin')
    _require(type(candidate['attempt_uid']) is str and w.TOKEN.fullmatch(candidate['attempt_uid']),
             'attempt identity')
    _require(candidate['execution'] == {}, 'native execution settings')
    _require(candidate['result_sha256'] == w.sha256(_canonical(candidate['result'])), 'result bytes changed')
    _require(_canonical(candidate['result']) == _canonical(w.oracle(values)), 'result violates contract')
    return True


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='command', required=True)
    for command in ('build', 'show'):
        item = sub.add_parser(command)
        item.add_argument('--variant', required=True, choices=NATIVE_VARIANTS)
    args = parser.parse_args(argv)
    try:
        result = build(args.variant) if args.command == 'build' else describe(args.variant)
    except (NativeError, OSError) as error:
        status = 'NOT_BUILT' if args.command == 'show' else 'BUILD_FAILED'
        print(_canonical({'status': status, 'error': str(error)}).decode('ascii'), file=sys.stderr)
        return 1
    print(_canonical(result).decode('ascii'))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
