"""Fixed variant dispatch; the historical K01 Python artifact stays unchanged."""
import hashlib
from pathlib import Path

from research.k01_workload_contract import workload as w

NATIVE_VARIANTS = ('native-i128-generic-v1', 'native-i128-host-v1')
SUPPORTED_VARIANTS = w.SUPPORTED_VARIANTS + NATIVE_VARIANTS


def source_digest():
    return hashlib.sha256(Path(__file__).read_bytes()).hexdigest()


def describe(uid):
    if uid in w.SUPPORTED_VARIANTS:
        return {'artifact_sha256': w.artifact_digest(), 'build_sha256': w.artifact_digest(),
                'build_elapsed_ns': 0}
    w.require(uid in NATIVE_VARIANTS, 'unregistered variant')
    from scripts import execution_native as native
    return native.describe(uid)


def artifact_digest(uid):
    return describe(uid)['artifact_sha256']


def artifact_pins(uids):
    result = {}
    for uid in sorted(set(uids)):
        info = describe(uid)
        result[uid] = {key: info[key] for key in ('artifact_sha256', 'build_sha256', 'build_elapsed_ns')}
    return result


def prepare(uids):
    selected = sorted(set(uids) & set(NATIVE_VARIANTS))
    if not selected:
        return
    from scripts import execution_native as native
    for uid in selected:
        native.prepare(uid)


def execute(spec, payload, variant, attempt_uid, *, chunk_size=32):
    if variant in w.SUPPORTED_VARIANTS:
        return w.execute(spec, payload, variant, attempt_uid, chunk_size=chunk_size)
    w.require(variant in NATIVE_VARIANTS, 'unregistered variant')
    from scripts import execution_native as native
    return native.execute(spec, payload, variant, attempt_uid, chunk_size=chunk_size)


def verify_result(spec, payload, candidate, *, cancelled=False):
    w.require(type(candidate) is dict, 'result candidate object')
    if candidate.get('variant') in w.SUPPORTED_VARIANTS:
        return w.verify_result(spec, payload, candidate, cancelled=cancelled)
    w.require(candidate.get('variant') in NATIVE_VARIANTS, 'unregistered result variant')
    from scripts import execution_native as native
    return native.verify_result(spec, payload, candidate, cancelled=cancelled)
