import copy
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from scripts import cluster_owner, owner_receipt, program_launch as launch


MIB = 1024 ** 2


class LegacyNativeReconcileTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.state = Path(self.temp.name).resolve()
        self.runs = self.state / 'runs'; self.runs.mkdir()
        self.identity = {'host_uid': 'host:mac-operator', 'policy_sha256': 'a' * 64,
                         'runner_sha256': 'b' * 64, 'python_sha256': 'c' * 64}
        self.node = {'uid': self.identity['host_uid'], 'adapter': 'cluster-job', 'authority': 'Dimension Walker',
                     'ssh': ['fixture'], 'python': '/usr/bin/python3', 'runner': '/opt/runner.py',
                     'config': '/opt/owner.json', 'state_root': '/var/lib/fixture', 'reserve_bytes': 1024 * MIB,
                     'max_job_bytes': 2 * 1024 * MIB, 'source_ref': 'test:legacy-wire',
                     **{key: value for key, value in self.identity.items() if key != 'host_uid'}}
        self.catalog = {
            'schema': 'omc-program-catalog/1', 'authority': 'OWNER_LOCAL_CONFIGURATION',
            'source_refs': ['test:legacy-wire'], 'nodes': {'mac-operator': self.node},
            'programs': {'hoh-ci-toolchain': {
                'kind': 'batch', 'memory_bytes': 1024 * MIB, 'timeout_seconds': 3600,
                'max_output_bytes': 8 * MIB, 'max_disk_bytes': 4 * MIB, 'stdin': 'workload-data',
                'source_ref': 'test:legacy-wire',
                'profiles': {'mac-operator': {'argv': ['/usr/bin/python3', '/opt/runner.py', '--task', 'toolchain'],
                                               'cwd': '/var/lib/fixture', 'executable_sha256': 'c' * 64}},
            }},
        }
        launch.capture_catalog_snapshot(self.state, self.catalog)

    def legacy_record(self):
        key = 'legacy-toolchain'
        archive, revision = 'd' * 64, 'e' * 40
        input_raw = json.dumps({'archive_sha256': archive, 'revision': revision}, sort_keys=True,
                               separators=(',', ':')).encode()
        input_sha = hashlib.sha256(input_raw).hexdigest()
        wire_request = {'archive_sha256': archive, 'revision': revision, 'key': key, 'task': 'toolchain',
                        'memory_bytes': 1024 * MIB, 'timeout_seconds': 3600, 'input_sha256': input_sha,
                        'policy_sha256': self.identity['policy_sha256'], 'runner_sha256': self.identity['runner_sha256']}
        binding = owner_receipt.bind(self.node, wire_request, input_sha, 'cluster-job')
        receipt = {**binding['expected'], 'schema': 'omc-cluster-run/1', 'status': 'SUCCEEDED',
                   'returncode': 0, 'stdout': 'native output', 'stderr': ''}
        directory = self.runs / key; wire = directory / 'wire'; wire.mkdir(parents=True)
        (directory / 'input').write_bytes(input_raw)
        (wire / 'request').write_text(json.dumps(wire_request))
        (wire / 'stdout').write_text(json.dumps(receipt))
        record = {'schema': 'omc-program-run/1', 'run_id': key, 'status': 'START_INTENT',
                  'node': 'mac-operator', 'execution_owner': 'cluster-job', 'execution_host_uid': self.identity['host_uid'],
                  'request': {'program': 'hoh-ci-toolchain', 'catalog_sha256': launch.digest(self.catalog),
                              'program_sha256': launch.digest(self.catalog['programs']['hoh-ci-toolchain']),
                              'input_sha256': input_sha, 'input_present': True, 'memory': 1024 * MIB, 'on': 'mac-operator',
                              'prefer': 'auto'},
                  'plan': {'candidates': [{'node': 'mac-operator', 'observation': {'owner_identity': self.identity}}]}}
        return directory, record, receipt

    def test_live_terminal_receipt_recovers_exact_legacy_wire_intent(self):
        directory, record, receipt = self.legacy_record()
        with patch.object(cluster_owner, 'query', return_value=copy.deepcopy(receipt)):
            result = cluster_owner.reconcile(self.node, record, directory)
        self.assertEqual((result['status'], result['returncode']), ('SUCCEEDED', 0))
        self.assertEqual((directory / 'stdout').read_text(), 'native output')
        self.assertTrue(result['owner_receipt']['status'] == 'SUCCEEDED')

    def test_preview_reconciliation_keeps_the_ledger_files_unchanged(self):
        directory, record, receipt = self.legacy_record()
        with patch.object(cluster_owner, 'query', return_value=copy.deepcopy(receipt)):
            result = cluster_owner.reconcile(self.node, record, directory, persist_outputs=False)
        self.assertEqual(result['status'], 'SUCCEEDED')
        self.assertFalse((directory / 'stdout').exists())
        self.assertFalse((directory / 'stderr').exists())

    def test_incomplete_or_contradictory_terminal_evidence_cannot_restore_outputs(self):
        directory, record, receipt = self.legacy_record()
        for change in ('missing-output', 'contradictory-exit', 'different-task-result'):
            with self.subTest(change=change):
                stored = copy.deepcopy(receipt)
                live = copy.deepcopy(receipt)
                if change == 'missing-output':
                    del stored['stdout'], live['stdout']
                elif change == 'contradictory-exit':
                    stored['returncode'] = live['returncode'] = 1
                else:
                    live['task_result'] = {'result': 'different'}
                (directory / 'wire/stdout').write_text(json.dumps(stored))
                with patch.object(cluster_owner, 'query', return_value=live), self.assertRaises(ValueError):
                    cluster_owner.reconcile(self.node, copy.deepcopy(record), directory)
                self.assertFalse((directory / 'stdout').exists())

    def test_local_wire_receipt_alone_never_promotes_success(self):
        directory, record, receipt = self.legacy_record()
        live = {**receipt, 'status': 'RUNNING'}
        with patch.object(cluster_owner, 'query', return_value=live):
            result = cluster_owner.reconcile(self.node, record, directory)
        self.assertEqual(result['status'], 'UNKNOWN')
        self.assertFalse((directory / 'stdout').exists())

    def test_missing_snapshot_or_any_modern_or_wire_mismatch_fails_closed(self):
        directory, record, receipt = self.legacy_record()
        snapshot = launch.catalog_snapshot_path(self.state, launch.digest(self.catalog))
        snapshot.unlink()
        with patch.object(cluster_owner, 'query', return_value=copy.deepcopy(receipt)):
            with self.assertRaisesRegex(ValueError, 'snapshot'):
                cluster_owner.reconcile(self.node, copy.deepcopy(record), directory)
        launch.capture_catalog_snapshot(self.state, self.catalog)
        for mutation, reason in (
                (lambda value: value['request'].update(input_sha256='0' * 64), 'input'),
                (lambda value: value.update(native_request_binding={'schema': 'wrong'}), 'Modern'),
                (lambda value: value.update(status='WAITING'), 'unresolved intent')):
            with self.subTest(reason=reason):
                value = copy.deepcopy(record); mutation(value)
                with patch.object(cluster_owner, 'query', return_value=copy.deepcopy(receipt)):
                    with self.assertRaises(ValueError):
                        cluster_owner.reconcile(self.node, value, directory)
                self.assertFalse((directory / 'stdout').exists())

    def test_live_receipt_request_digest_mismatch_is_rejected_before_outputs(self):
        directory, record, receipt = self.legacy_record()
        receipt['request_sha256'] = '0' * 64
        with patch.object(cluster_owner, 'query', return_value=receipt):
            with self.assertRaisesRegex(ValueError, 'request_sha256'):
                cluster_owner.reconcile(self.node, record, directory)
        self.assertFalse((directory / 'stdout').exists())

    def test_live_terminal_outputs_must_match_saved_wire_receipt(self):
        directory, record, receipt = self.legacy_record()
        receipt['stdout'] = 'different live output'
        with patch.object(cluster_owner, 'query', return_value=receipt):
            with self.assertRaisesRegex(ValueError, 'terminal receipt differs'):
                cluster_owner.reconcile(self.node, record, directory)
        self.assertFalse((directory / 'stdout').exists())

    def test_wire_directory_or_request_symlink_is_rejected_before_live_success(self):
        directory, record, receipt = self.legacy_record()
        wire = directory / 'wire'; stored = directory / 'wire-stored'; wire.rename(stored); wire.symlink_to(stored, target_is_directory=True)
        with patch.object(cluster_owner, 'query', return_value=copy.deepcopy(receipt)):
            with self.assertRaisesRegex(ValueError, 'wire directory'):
                cluster_owner.reconcile(self.node, record, directory)
        wire.unlink(); stored.rename(wire)
        request = wire / 'request'; target = wire / 'request-stored'; request.rename(target); request.symlink_to(target)
        with patch.object(cluster_owner, 'query', return_value=copy.deepcopy(receipt)):
            with self.assertRaisesRegex(ValueError, 'wire request'):
                cluster_owner.reconcile(self.node, record, directory)
        self.assertFalse((directory / 'stdout').exists())


if __name__ == '__main__':
    unittest.main()
