import base64
import hashlib
import importlib.util
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
SPEC = importlib.util.spec_from_file_location('network_chu_native', ROOT / 'scripts/network_chu_native.py')
network = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(network)
CORE_SPEC = importlib.util.spec_from_file_location('network_chu', ROOT / 'scripts/network_chu.py')
core = importlib.util.module_from_spec(CORE_SPEC)
sys.modules[CORE_SPEC.name] = core
CORE_SPEC.loader.exec_module(core)
ACTUAL_CHU_ROOT = ROOT.parent / 'CHU_OS'


def cid(raw):
    return 'urn:sha256:' + hashlib.sha256(raw).hexdigest()


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False).encode()


def input_data():
    return {
        'schema': 'omc-chu-network-input/1',
        'entities': [{'uid': 'host:a', 'kind': 'Host'}],
        'observations': [{'host_uid': 'host:a', 'boot_id': 'boot-a',
                          'observed_at_epoch': 100, 'ttl_seconds': 90}],
        'links': [],
        'admission': {'host:a': {'cpu': 'UNKNOWN', 'memory': 'UNKNOWN', 'gpu': 'UNKNOWN'}},
        'non_additivity': [],
        'registered_relations': [],
    }


def fake_root(directory):
    root = Path(directory)
    pins = {}
    for name in network.REQUIRED_FILES:
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        raw = ('fixture:' + name).encode()
        path.write_bytes(raw)
        pins[name] = hashlib.sha256(raw).hexdigest()
    return root, {'owner': 'CHU_OS', 'head': 'f' * 40, 'files': pins}


def bundle(root, reference):
    return core.project(input_data(), reference, 'omc:network:test')


class NetworkChuBundleTests(unittest.TestCase):
    def test_validate_bundle_accepts_exact_native_group_contract(self):
        with TemporaryDirectory() as directory:
            root, reference = fake_root(directory)
            checked = network.validate_bundle(bundle(root, reference), root)
            self.assertEqual(checked['identity']['network_uid'], 'omc:network:test')
            self.assertGreaterEqual(len(checked['edges']), 2)

    def test_rejects_non_native_role_and_wrong_state(self):
        with TemporaryDirectory() as directory:
            root, reference = fake_root(directory)
            bad = bundle(root, reference)
            bad['edges'][0]['record']['participants'][1]['role'] = 'network-link'
            with self.assertRaisesRegex(ValueError, 'role'):
                network.validate_bundle(bad, root)
            bad = bundle(root, reference)
            bad['state']['nodes'].reverse()
            with self.assertRaisesRegex(ValueError, 'sorted'):
                network.validate_bundle(bad, root)

    def test_rejects_source_pin_or_content_mutation(self):
        with TemporaryDirectory() as directory:
            root, reference = fake_root(directory)
            bad = bundle(root, reference)
            bad['reference']['files']['scripts/chu_model.py'] = '0' * 64
            with self.assertRaisesRegex(ValueError, 'source changed'):
                network.validate_bundle(bad, root)
            bad = bundle(root, reference)
            bad['objects'][0]['byte_length'] = '99'
            with self.assertRaisesRegex(ValueError, 'byte length'):
                network.validate_bundle(bad, root)

    def test_native_reference_model_when_optional_dependencies_exist(self):
        if not all((ACTUAL_CHU_ROOT / name).is_file() for name in network.REQUIRED_FILES):
            self.skipTest('NOT_HYDRATED: CHU_OS reference source is unavailable')
        try:
            report = network.verify(bundle(ACTUAL_CHU_ROOT, core.reference_pins(ACTUAL_CHU_ROOT)), ACTUAL_CHU_ROOT)
        except ModuleNotFoundError as error:
            if error.name in {'pyshacl', 'rdflib'}:
                self.skipTest('CHU_OS optional reference-model dependencies are unavailable in this interpreter')
            raise
        self.assertEqual(report['status'], 'REFERENCE_MODEL_ACCEPTED')
        self.assertEqual(report['admission'], 'NOT_SUBMITTED')
        self.assertTrue(report['native']['idempotent_link_replay'])

    def test_native_verifier_rejects_domain_semantic_mutation_before_import(self):
        with TemporaryDirectory() as directory:
            root, reference = fake_root(directory)
            bad = bundle(root, reference)
            bad['boundaries']['admission'] = 'GRANTED'
            with self.assertRaisesRegex(Exception, 'boundary'):
                network.verify(bad, root)


if __name__ == '__main__':
    unittest.main()
