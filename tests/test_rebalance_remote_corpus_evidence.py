import copy
import hashlib
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from placement import canonical, digest, Refused
import rebalance_workload_evidence as common
import rebalance_remote_corpus_evidence as remote
import test_rebalance_workload_evidence as local_fixture


class RemoteCorpusEvidenceTests(unittest.TestCase):
    def setUp(self):
        local_fixture.WorkloadEvidenceTests.setUp(self)
        self.bundle.update(template=common.REMOTE_TEMPLATE, data_mode='inline')
        self.bundle['bundle_digest'] = digest({k: v for k, v in self.bundle.items() if k != 'bundle_digest'})
        self.policy.update(templates=[common.REMOTE_TEMPLATE], remote_corpus_audit={
            'host_uid': 'host:dgx', 'profile_uid': 'profile:dgx-corpus', 'limits': remote.LIMITS, 'physical_margin_bytes': 2 << 30})
        (self.root / 'graph/resource-policy.json').write_bytes(canonical(self.policy))
        for name in remote.CODE_FILES:
            (self.root / 'scripts' / name).write_text('# ' + name)
        modules = {name: hashlib.sha256((self.root / 'scripts' / name).read_bytes()).hexdigest() for name in remote.CODE_FILES}
        code = hashlib.sha256(canonical(modules)).hexdigest()
        source = {**self.bundle['input'], 'input_inline': self.input.read_text()}
        spec = {'template': common.REMOTE_TEMPLATE, 'code_sha256': code, 'input': source, 'limits': remote.LIMITS}
        spec_sha = hashlib.sha256(json.dumps(spec, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
        self.job.update(spec=spec, policy_sha256=hashlib.sha256(canonical(self.policy)).hexdigest())
        runner = self.job['runner']
        runner.update(spec=spec, spec_sha256=spec_sha, boot_id='boot-dgx', parent_cgroup='/user.slice/runner.slice',
                      created_at='2026-10-16T00:00:01+00:00')
        receipt = runner['receipt']
        receipt.update(boot_id='boot-dgx', input=source, code_sha256=code, spec_sha256=spec_sha)
        receipt.pop('module_sha256')
        receipt['workload'].update(template=common.REMOTE_TEMPLATE, staging=None)
        receipt['workload']['artifact'].update(path='/home/dgx/.cache/metahumotonic-resource/run-a.artifact.json',
                                              inline_json=(canonical(self.expected) + b'\n').decode())
        runner['limit_readback'].update(MemoryMax=str(1 << 30), MemoryHigh=str(768 << 20), RuntimeMaxUSec='30s',
            Description='resource-runner:run-a:' + spec_sha, ControlGroup=runner['parent_cgroup'] + '/' + runner['unit'])
        observed = '2026-10-16T00:00:00+00:00'
        self.obs = {'collected_at': observed, 'hosts': [{'host_uid': 'host:dgx', 'status': 'OK', 'observation': {
            'boot_id': 'boot-dgx', 'observed_at': observed, 'machine': {'memory': {'available_bytes': 8 << 30}}}}]}
        self.cap = {'templates': [common.REMOTE_TEMPLATE], 'enforcement_available': False, 'cpu_enforcement_available': True,
                    'observed_at': observed, 'code_sha256': code,
                    'local_code_sha256': code, 'boot_id': 'boot-dgx', 'parent_cgroup': runner['parent_cgroup'],
                    'scheduler_affinity': [0, 1], 'cgroup_context': {'self_cgroup_namespace': 'ns:1', 'pid1_cgroup_namespace': 'ns:1',
                    'pid1_cgroup': '0::/init.scope', 'cgroup2_mountinfo': '1 2 0:1 / /sys/fs/cgroup rw - cgroup2 cgroup2 rw'},
                    'ancestors': [{'path': path, 'scope': 'NON_ROOT', 'memory_max': str(4 << 30), 'memory_high': str(3 << 30),
                                    'memory_current': str(1 << 30), 'cpu_max': '100000 100000'}
                                   for path in ['/user.slice/runner.slice', '/user.slice']] + [{'path': '/', 'scope': 'ROOT_NOT_APPLICABLE'}]}
        alloc = self.job['allocation']
        alloc.update(host_uid='host:dgx', profile_uid='profile:dgx-corpus:stream', devices=[], observed_at=observed,
                     domains=[{'uid': 'resource:cgroup:host:dgx:' + row['path'], 'host_uid': 'host:dgx',
                        'kind': 'shared-cgroup-memory', 'headroom_bytes': 2 << 30, 'protected_bytes': 0,
                        'reserved_bytes': 0, 'requested_memory_bytes': 1 << 30} for row in self.cap['ancestors'][:-1]] + [
                        {'uid': 'resource:memory:host:dgx', 'host_uid': 'host:dgx', 'kind': 'physical-memory',
                         'headroom_bytes': 8 << 30, 'protected_bytes': 2 << 30, 'reserved_bytes': 0, 'requested_memory_bytes': 1 << 30}],
                     cpu_domains=[{'uid': 'resource:cpu:host:dgx:' + row['path'], 'quota_us': 100000, 'period_us': 100000,
                                   'requested_quota_percent': 100} for row in self.cap['ancestors'][:-1]])
        self.pin('observation', self.obs)
        self.pin('capability', self.cap)

    def pin(self, prefix, data):
        path = self.root / '.cache/resource-broker/observations' / (prefix + '.json')
        path.write_bytes(canonical(data))
        self.job['allocation'][prefix + '_uri'] = str(path)
        self.job['allocation'][prefix + '_file_sha256'] = hashlib.sha256(path.read_bytes()).hexdigest()
        if prefix == 'observation':
            self.job['allocation']['observation_uid'] = 'resource-observation:' + hashlib.sha256(canonical(data)).hexdigest()

    def tearDown(self):
        self.tmp.cleanup()

    def test_verified_remote_corpus_retains_same_result_context_and_no_gpu_lease(self):
        result = common.consume(self.bundle, self.job, self.root)
        self.assertEqual(result['result'], self.expected)
        self.assertEqual(result['semantic_context_digest'], self.bundle['semantic_context_digest'])
        self.assertEqual(result['allocation']['host_uid'], 'host:dgx')
        self.assertEqual(result['admission_grant'], 'NONE')
        self.assertEqual(result['policy_sha256'], self.job['policy_sha256'])

    def test_artifact_text_and_run_path_must_match_native_expected_bytes(self):
        original = copy.deepcopy(self.job)
        for field, value in [('inline_json', '{}\n'), ('path', '/home/dgx/.cache/metahumotonic-resource/other.artifact.json')]:
            self.job = copy.deepcopy(original)
            self.job['runner']['receipt']['workload']['artifact'][field] = value
            with self.subTest(field=field), self.assertRaisesRegex(Refused, 'artifact'):
                common.consume(self.bundle, self.job, self.root)

    def test_missing_parent_budget_boot_and_gpu_claim_are_rejected(self):
        original = copy.deepcopy(self.job)
        for kind in ('domain', 'boot', 'gpu', 'cpu'):
            self.job = copy.deepcopy(original)
            if kind == 'domain': self.job['allocation']['domains'].pop(0)
            if kind == 'boot': self.job['runner']['boot_id'] = 'new-boot'
            if kind == 'gpu': self.job['allocation']['devices'] = [{'uuid': 'GPU-made-up'}]
            if kind == 'cpu': self.job['allocation']['cpu_domains'][0]['quota_us'] = 50000
            with self.subTest(kind=kind), self.assertRaises(Refused):
                common.consume(self.bundle, self.job, self.root)

    def test_pinned_capability_recomputed_headroom_and_ancestor_chain(self):
        self.cap['ancestors'][0]['memory_current'] = str(3 << 30)
        self.pin('capability', self.cap)
        with self.assertRaisesRegex(Refused, 'memory debit'):
            common.consume(self.bundle, self.job, self.root)
        self.cap['ancestors'].pop(0)
        self.pin('capability', self.cap)
        with self.assertRaisesRegex(Refused, 'ancestor coverage'):
            common.consume(self.bundle, self.job, self.root)

    def test_policy_and_source_drift_rejected(self):
        (self.root / 'scripts/resource_remote_corpus_worker.py').write_text('# changed')
        with self.assertRaisesRegex(Refused, 'spec/source'):
            common.consume(self.bundle, self.job, self.root)

    def native_fixture(self):
        path = self.root / '.cache/resource-broker/observations/native.elf'
        path.write_bytes(b'\x7fELF\x02\x01\x01' + b'\x00' * 57)
        code = hashlib.sha256(path.read_bytes()).hexdigest()
        self.job['allocation'].update(code_digest_kind='FILE_BYTES', code_digest_uri=str(path), code_sources=[])
        self.job['spec']['code_sha256'] = code
        spec_sha = hashlib.sha256(json.dumps(self.job['spec'], sort_keys=True, separators=(',', ':')).encode()).hexdigest()
        runner = self.job['runner']; runner['spec_sha256'] = spec_sha
        runner['limit_readback']['Description'] = 'resource-runner:run-a:' + spec_sha
        runner['receipt'].update(code_sha256=code, spec_sha256=spec_sha)
        runner['receipt']['workload']['artifact']['path'] = '/var/lib/omc-worker/state/run-a.artifact.json'
        self.cap.update(code_sha256=code, local_code_sha256=code, native_boundary={
            'schema': 'omc-resource-native-boundary/1', 'code_delivery': 'NATIVE_EXECUTABLE',
            'dw_signature_required': True, 'runtime_uid': 994})
        self.pin('capability', self.cap)
        return path

    def test_native_binary_evidence_preserves_result_and_detects_artifact_drift(self):
        path = self.native_fixture()
        result = common.consume(self.bundle, self.job, self.root)
        self.assertEqual(result['result'], self.expected)
        self.assertEqual(result['module_sha256'], {})
        path.write_bytes(path.read_bytes() + b'changed')
        with self.assertRaisesRegex(Refused, 'spec/source'):
            common.consume(self.bundle, self.job, self.root)

    def test_native_evidence_requires_signed_boundary_and_dedicated_artifact_path(self):
        self.native_fixture()
        self.cap['native_boundary']['dw_signature_required'] = False
        self.pin('capability', self.cap)
        with self.assertRaisesRegex(Refused, 'boundary evidence'):
            common.consume(self.bundle, self.job, self.root)
        self.cap['native_boundary']['dw_signature_required'] = True
        self.pin('capability', self.cap)
        self.job['runner']['receipt']['workload']['artifact']['path'] = '/home/dgx/.cache/metahumotonic-resource/run-a.artifact.json'
        with self.assertRaisesRegex(Refused, 'artifact run path'):
            common.consume(self.bundle, self.job, self.root)

    def test_nonfinite_timing_rejected(self):
        self.job['runner']['receipt']['phase_seconds']['run'] = float('nan')
        with self.assertRaisesRegex(Refused, 'phase times'):
            common.consume(self.bundle, self.job, self.root)

    def test_old_or_future_capability_at_launch_rejected(self):
        for stamp in ('2026-10-15T00:00:00+00:00', '2026-10-16T00:00:03+00:00'):
            self.cap['observed_at'] = stamp
            self.pin('capability', self.cap)
            with self.subTest(stamp=stamp), self.assertRaisesRegex(Refused, 'stale/future'):
                common.consume(self.bundle, self.job, self.root)


if __name__ == '__main__':
    unittest.main()
