import contextlib
import copy
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from scripts import program_launch as launch
from scripts import versioned_rollout as rollout


MIB = 1024 ** 2


def catalog(*, runner='a', uid='host:fixture', policy='d'):
    node = {
        'uid': uid, 'adapter': 'cluster-job', 'authority': 'Dimension Walker',
        'ssh': ['fixture'], 'python': '/usr/bin/python3', 'runner': '/opt/runner-' + runner + '.py',
        'config': '/opt/owner.json', 'state_root': '/var/lib/fixture', 'reserve_bytes': 1 * 1024 ** 3,
        'max_job_bytes': 2 * 1024 ** 3, 'source_ref': 'test:rollout-review',
        'source_scope': {'purpose': 'FIXED_COMMIT_CI_ONLY', 'projects': ['gj3447/HOH'],
                         'decision_ref': 'urn:omc:fixture:rollout-review'},
        'python_sha256': 'c' * 64, 'runner_sha256': runner * 64, 'policy_sha256': policy * 64,
        'physical_host_uid': 'physical:fixture',
    }
    return launch.validate({
        'schema': 'omc-program-catalog/1', 'authority': 'OWNER_LOCAL_CONFIGURATION',
        'source_refs': ['test:rollout-review'], 'nodes': {'fixture': node},
        'programs': {'check': {
            'kind': 'batch', 'memory_bytes': 128 * MIB, 'timeout_seconds': 30,
            'max_output_bytes': MIB, 'max_disk_bytes': 4 * MIB, 'stdin': 'workload-data',
            'source_ref': 'test:rollout-review',
            'profiles': {'fixture': {'argv': ['/usr/bin/python3', node['runner'], '--task', 'check'],
                                     'cwd': '/var/lib/fixture', 'executable_sha256': 'c' * 64}},
        }},
    })


class RolloutReviewTests(unittest.TestCase):
    def make_record(self, root, *, state='WAITING', old=None):
        old = old or catalog()
        runs = root / 'runs'
        runs.mkdir()
        launch.capture_catalog_snapshot(root, old)
        request = {
            'binding_schema': 'omc-launch-intent/2', 'program': 'check', 'on': 'fixture',
            'memory': 128 * MIB, 'prefer': 'auto', 'input_present': True,
            'input_sha256': launch.sha(b'fixed input'), 'catalog_sha256': launch.digest(old),
            'program_sha256': launch.digest(old['programs']['check']),
            'execution_binding_sha256': launch.execution_binding(old, 'check', 'fixture'),
        }
        directory = runs / 'original'
        directory.mkdir()
        (directory / 'input').write_bytes(b'fixed input')
        record = {
            'schema': 'omc-program-run/1', 'run_id': 'original', 'status': state,
            'node': 'fixture', 'execution_owner': 'cluster-job', 'execution_host_uid': 'host:fixture',
            'execution_started': state != 'WAITING', 'request': request,
            'reason': 'PRESTART_GATE' if state == 'WAITING' else None,
            'plan': {'status': 'WAITING' if state == 'WAITING' else 'READY',
                     'selected': None if state == 'WAITING' else 'fixture',
                     'candidates': [{'node': 'fixture', 'host_uid': 'host:fixture',
                     'observation': {'owner_identity': {'host_uid': 'host:fixture',
                     'policy_sha256': old['nodes']['fixture']['policy_sha256'],
                     'runner_sha256': old['nodes']['fixture']['runner_sha256'],
                     'python_sha256': old['nodes']['fixture']['python_sha256']}}}]},
        }
        launch.atomic(directory / 'run.json', record)
        return old, record

    def test_review_reads_exact_snapshot_input_and_both_binding_pins(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            old, _ = self.make_record(root)
            current = catalog(runner='b', policy='e')
            plans = []

            def plan(value, name, memory, on, prefer):
                plans.append((value, name, memory, on, prefer))
                return {'status': 'READY', 'selected': on, 'reservation_created': False,
                        'candidates': [{'node': on, 'eligible': True}]}

            with patch.object(launch, 'plan', side_effect=plan), \
                    patch.object(launch, 'run', side_effect=AssertionError('review must not run')):
                result = rollout.review(current, root / 'runs', 'check', 'original', 'fixture', probe_owner=True)
            self.assertEqual(result['status'], 'REVIEWED')
            self.assertEqual(result['input']['status'], 'MATCH')
            self.assertTrue(result['originalCatalog']['binding']['requestMatches'])
            self.assertEqual(result['bindingDifference']['status'], 'CHANGED')
            self.assertIn('runner_sha256', result['bindingDifference']['fields']['node'])
            self.assertEqual([row[0] for row in plans], [old, current])
            self.assertTrue(all(row['plan']['reservation_created'] is False for row in result['preflight'].values()))

    def test_review_does_not_substitute_missing_or_corrupt_original_catalog(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            old, _ = self.make_record(root)
            snapshot = launch.catalog_snapshot_path(root, launch.digest(old))
            snapshot.unlink()
            result = rollout.review(catalog(runner='b'), root / 'runs', 'check', 'original', 'fixture')
            self.assertEqual(result['status'], 'UNVERIFIED_ORIGINAL_CATALOG')
            self.assertIn('snapshot', result['reason'])
            launch.capture_catalog_snapshot(root, old)
            snapshot.write_text('{}')
            corrupt = rollout.review(catalog(runner='b'), root / 'runs', 'check', 'original', 'fixture')
            self.assertEqual(corrupt['status'], 'UNVERIFIED_ORIGINAL_CATALOG')
            self.assertIn('Catalog schema', corrupt['reason'])

    def test_review_classifies_unsettled_terminal_and_input_mismatch_without_reconciling(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            self.make_record(root, state='START_INTENT')
            result = rollout.review(catalog(), root / 'runs', 'check', 'original', 'fixture')
            self.assertEqual(result['nextAction'], 'RECONCILE_SAME_ID_REQUIRED')
            source = root / 'changed'; source.write_bytes(b'not original')
            waiting = rollout.review(catalog(), root / 'runs', 'check', 'original', 'fixture',
                                     input_path=source)
            self.assertEqual(waiting['input']['status'], 'MISMATCH')
            (root / 'runs' / 'original' / 'input').unlink()
            missing = rollout.review(catalog(), root / 'runs', 'check', 'original', 'fixture')
            self.assertEqual(missing['input']['status'], 'MISSING_INPUT_SNAPSHOT')
            (root / 'runs' / 'original' / 'input').write_bytes(b'fixed input')
            record = launch.saved_run_record(root / 'runs' / 'original')
            launch.atomic(root / 'runs' / 'original' / 'run.json', {**record, 'status': 'SUCCEEDED'})
            terminal = rollout.review(catalog(), root / 'runs', 'check', 'original', 'fixture')
            self.assertEqual(terminal['nextAction'], 'TERMINAL_READ_ONLY')

    def test_review_blocks_owner_probe_when_current_catalog_changes_identity(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            self.make_record(root)
            current = catalog(runner='b', uid='host:other')
            with patch.object(launch, 'plan', return_value={'status': 'READY', 'selected': 'fixture',
                                                             'reservation_created': False, 'candidates': []}) as planner:
                result = rollout.review(current, root / 'runs', 'check', 'original', 'fixture', probe_owner=True)
            self.assertEqual(result['preflight']['current']['status'], 'OWNER_IDENTITY_MISMATCH')
            self.assertEqual(result['preflight']['original']['status'], 'READ')
            self.assertEqual(planner.call_count, 1)

    def test_review_keeps_identical_bindings_readable(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            old, _ = self.make_record(root)
            result = rollout.review(old, root / 'runs', 'check', 'original', 'fixture')
            self.assertEqual(result['bindingDifference'], {'status': 'SAME', 'fields': {}})
            self.assertTrue(result['currentCatalog']['binding']['requestMatches'])

    def test_review_exposes_program_only_changes_and_never_probes_a_damaged_request(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            self.make_record(root)
            current = catalog()
            current['programs']['check']['timeout_seconds'] += 1
            result = rollout.review(current, root / 'runs', 'check', 'original', 'fixture')
            self.assertEqual(result['bindingDifference']['status'], 'CHANGED')
            self.assertIn('program', result['bindingDifference']['fields'])
            self.assertEqual(result['nextAction'], 'PRESERVE_ORIGINAL_ROUTE_OR_OBTAIN_OWNER_REPLAN')
            (root / 'runs/original/input').write_bytes(b'changed')
            with patch.object(launch, 'plan', side_effect=AssertionError('unexpected owner probe')):
                result = rollout.review(current, root / 'runs', 'check', 'original', 'fixture', probe_owner=True)
            self.assertEqual(result['preflight']['status'], 'ORIGINAL_INTENT_UNVERIFIED')
            self.assertEqual(result['nextAction'], 'RECOVER_ORIGINAL_INPUT')

    def test_probe_option_cannot_dispatch_a_run(self):
        with patch.object(rollout, 'dispatch', side_effect=AssertionError('unexpected dispatch')), \
                contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(rollout.main(['run', 'check', '--id', 'original', '--on', 'fixture', '--probe-owner']), 2)

    def test_waiting_label_with_an_owner_receipt_requires_reconciliation(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            old, record = self.make_record(root)
            record['owner_receipt'] = {'status': 'RUNNING'}
            launch.atomic(root / 'runs/original/run.json', record)
            with patch.object(launch, 'plan', side_effect=AssertionError('unexpected owner probe')):
                result = rollout.review(old, root / 'runs', 'check', 'original', 'fixture', probe_owner=True)
            self.assertEqual(result['record']['waitingEvidence'], 'UNCONFIRMED_START_STATE')
            self.assertEqual(result['nextAction'], 'RECONCILE_SAME_ID_REQUIRED')

    def test_review_cli_is_read_only_and_accepts_an_exact_explicit_original_catalog(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            old, _ = self.make_record(root)
            current = catalog(runner='b')
            old_path, current_path = root / 'old.json', root / 'current.json'
            launch.atomic(old_path, old)
            launch.atomic(current_path, current)
            before = (root / 'runs' / 'original' / 'run.json').read_bytes()
            command = [sys.executable, '-B', 'cli.py', 'rollout', 'review', 'check',
                       '--id', 'original', '--on', 'fixture', '--catalog', str(current_path),
                       '--previous-catalog', str(old_path)]
            result = subprocess.run(command, cwd=Path(__file__).parents[1],
                                    capture_output=True, text=True, check=True)
            review = json.loads(result.stdout)
            self.assertEqual(review['status'], 'REVIEWED')
            self.assertEqual((root / 'runs' / 'original' / 'run.json').read_bytes(), before)
            changed = copy.deepcopy(old)
            changed['programs']['check']['timeout_seconds'] += 1
            launch.atomic(old_path, changed)
            rejected = subprocess.run(command, cwd=Path(__file__).parents[1],
                                      capture_output=True, text=True)
            self.assertEqual(rejected.returncode, 0, rejected.stderr)
            self.assertEqual(json.loads(rejected.stdout)['status'], 'UNVERIFIED_ORIGINAL_CATALOG')


if __name__ == '__main__':
    unittest.main()
