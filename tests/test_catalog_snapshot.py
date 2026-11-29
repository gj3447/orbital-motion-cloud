import copy
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from scripts import program_launch as launch
from scripts import versioned_rollout as rollout


MIB = 1024 ** 2


def catalog(*, runner='a'):
    node = {
        'uid': 'host:fixture', 'adapter': 'cluster-job', 'authority': 'Dimension Walker',
        'ssh': ['fixture'], 'python': '/usr/bin/python3', 'runner': '/opt/runner-' + runner + '.py',
        'config': '/opt/owner.json', 'state_root': '/var/lib/fixture', 'reserve_bytes': 1024 * MIB,
        'max_job_bytes': 512 * MIB, 'source_ref': 'test:catalog-snapshot',
        'source_scope': {'purpose': 'FIXED_COMMIT_CI_ONLY', 'projects': ['gj3447/HOH'],
                         'decision_ref': 'urn:omc:fixture:catalog-snapshot'},
        'python_sha256': 'c' * 64, 'runner_sha256': runner * 64, 'policy_sha256': 'd' * 64,
        'physical_host_uid': 'physical:fixture',
    }
    return {
        'schema': 'omc-program-catalog/1', 'authority': 'OWNER_LOCAL_CONFIGURATION',
        'source_refs': ['test:catalog-snapshot'], 'nodes': {'fixture': node},
        'programs': {'check': {
            'kind': 'batch', 'memory_bytes': 128 * MIB, 'timeout_seconds': 30,
            'max_output_bytes': MIB, 'max_disk_bytes': 4 * MIB, 'stdin': 'workload-data',
            'source_ref': 'test:catalog-snapshot',
            'profiles': {'fixture': {'argv': ['/usr/bin/python3', node['runner'], '--task', 'check'],
                                     'cwd': '/var/lib/fixture', 'executable_sha256': 'c' * 64}},
        }},
    }


class CatalogSnapshotTests(unittest.TestCase):
    def test_capture_is_immutable_idempotent_and_rejects_corruption(self):
        with tempfile.TemporaryDirectory() as temporary:
            state = Path(temporary).resolve()
            value = catalog()
            first = launch.capture_catalog_snapshot(state, value)
            self.assertEqual(first['status'], 'CAPTURED')
            self.assertEqual(first['catalog_sha256'], launch.digest(value))
            self.assertEqual(first['path'].read_bytes(), launch.canonical(value) + b'\n')
            self.assertEqual(launch.capture_catalog_snapshot(state, value)['status'], 'EXISTING')
            first['path'].write_text('{}')
            with self.assertRaisesRegex(ValueError, 'Catalog schema'):
                launch.capture_catalog_snapshot(state, value)

    def test_new_waiting_run_captures_before_durable_intent(self):
        with tempfile.TemporaryDirectory() as temporary:
            state = Path(temporary).resolve() / 'runs'
            state.mkdir()
            value = catalog()
            source = state.parent / 'input'; source.write_bytes(b'fixture')
            result = launch.run(value, 'check', state, 'waiting-id', source, on='fixture',
                                planner=lambda *_args: {'status': 'WAITING', 'selected': None, 'candidates': []})
            self.assertEqual(result['status'], 'WAITING')
            stored, path = launch.load_catalog_snapshot(state.parent, launch.digest(value))
            self.assertEqual(stored, value)
            self.assertTrue(path.is_file())

    def test_rollout_uses_exact_snapshot_and_preserves_explicit_v2_binding_semantics(self):
        with tempfile.TemporaryDirectory() as temporary:
            state = Path(temporary).resolve()
            runs = state / 'runs'; runs.mkdir()
            previous = catalog(runner='a')
            current = catalog(runner='b')
            launch.capture_catalog_snapshot(state, previous)
            request = {
                'program': 'check', 'on': 'fixture', 'memory': 128 * MIB,
                'input_sha256': 'e' * 64, 'input_present': True, 'prefer': 'auto',
                'catalog_sha256': launch.digest(previous), 'program_sha256': launch.digest(previous['programs']['check']),
                'binding_schema': 'omc-launch-intent/2',
                'execution_binding_sha256': launch.execution_binding(previous, 'check', 'fixture'),
            }
            run = runs / 'waiting-id'; run.mkdir()
            launch.atomic(run / 'run.json', {'schema': 'omc-program-run/1', 'run_id': 'waiting-id',
                                             'status': 'WAITING', 'request': request})
            resolved, snapshot = rollout.previous_for_record(current, runs, 'waiting-id')
            self.assertEqual((resolved, snapshot.name), (previous, launch.digest(previous) + '.json'))
            revision, record = rollout.select(resolved, current, runs, 'check', 'waiting-id', 'fixture')
            self.assertEqual((revision, record['status']), ('previous', 'WAITING'))
            wrong = copy.deepcopy(previous)
            wrong['source_refs'] = ['test:updated-description']
            self.assertEqual(rollout.select(wrong, current, runs, 'check', 'waiting-id', 'fixture')[0], 'previous')
            wrong['programs']['check']['timeout_seconds'] += 1
            with self.assertRaisesRegex(ValueError, 'No unique'):
                rollout.select(wrong, current, runs, 'check', 'waiting-id', 'fixture')

    def test_missing_snapshot_and_current_digest_fallback_are_distinct(self):
        with tempfile.TemporaryDirectory() as temporary:
            state = Path(temporary).resolve(); runs = state / 'runs'; runs.mkdir()
            previous = catalog(runner='a'); current = catalog(runner='b')
            request = {'program': 'check', 'catalog_sha256': launch.digest(previous)}
            run = runs / 'missing-id'; run.mkdir()
            launch.atomic(run / 'run.json', {'schema': 'omc-program-run/1', 'run_id': 'missing-id',
                                             'status': 'WAITING', 'request': request})
            with self.assertRaisesRegex(ValueError, 'snapshot is unavailable'):
                rollout.previous_for_record(current, runs, 'missing-id')
            request['catalog_sha256'] = launch.digest(current)
            launch.atomic(run / 'run.json', {'schema': 'omc-program-run/1', 'run_id': 'missing-id',
                                             'status': 'WAITING', 'request': request})
            resolved, snapshot = rollout.previous_for_record(current, runs, 'missing-id')
            self.assertIs(resolved, current)
            self.assertIsNone(snapshot)

    def test_current_catalog_select_reads_existing_request_without_dual_runner_dispatch(self):
        with tempfile.TemporaryDirectory() as temporary:
            state = Path(temporary).resolve(); runs = state / 'runs'; runs.mkdir()
            current = catalog(runner='b')
            request = {
                'program': 'check', 'on': 'fixture', 'memory': 128 * MIB,
                'input_sha256': 'e' * 64, 'input_present': True, 'prefer': 'auto',
                'catalog_sha256': launch.digest(current), 'program_sha256': launch.digest(current['programs']['check']),
                'binding_schema': 'omc-launch-intent/2',
                'execution_binding_sha256': launch.execution_binding(current, 'check', 'fixture'),
            }
            run = runs / 'current-id'; run.mkdir()
            launch.atomic(run / 'run.json', {'schema': 'omc-program-run/1', 'run_id': 'current-id',
                                             'status': 'WAITING', 'request': request})
            previous, snapshot = rollout.previous_for_record(current, runs, 'current-id')
            self.assertIs(previous, current)
            self.assertIsNone(snapshot)
            revision, record = rollout.select(previous, current, runs, 'check', 'current-id', 'fixture')
            self.assertEqual((revision, record['status']), ('current', 'WAITING'))
            with self.assertRaisesRegex(ValueError, 'two distinct'):
                rollout.dispatch(previous, current, runs, 'check', 'current-id', 'fixture')
            request.pop('binding_schema')
            request.pop('execution_binding_sha256')
            launch.atomic(run / 'run.json', dict(record, request=request))
            self.assertEqual(rollout.select(current, current, runs, 'check', 'current-id', 'fixture')[0], 'current')

    def test_embedded_ledger_keeps_history_inside_its_root(self):
        with tempfile.TemporaryDirectory() as temporary:
            parent = Path(temporary).resolve()
            ledger = parent / 'embedded-ledger'
            value = catalog()
            result = launch.run(value, 'check', ledger, 'pending', on='fixture',
                                planner=lambda *_: {'status': 'WAITING', 'selected': None, 'candidates': []})
            self.assertEqual(result['status'], 'WAITING')
            stored, path = launch.load_catalog_snapshot(launch.snapshot_state_for_runs(ledger), launch.digest(value))
            self.assertEqual(stored, value)
            self.assertTrue(path.is_relative_to(ledger))
            self.assertFalse((parent / 'catalogs').exists())

    def test_rollout_select_cli_uses_snapshot_when_previous_catalog_is_omitted(self):
        with tempfile.TemporaryDirectory() as temporary:
            state = Path(temporary).resolve(); runs = state / 'runs'; runs.mkdir()
            previous = catalog(runner='a'); current = catalog(runner='b')
            current_path = state / 'catalog.json'
            launch.atomic(current_path, current)
            launch.capture_catalog_snapshot(state, previous)
            request = {
                'program': 'check', 'on': 'fixture', 'memory': 128 * MIB,
                'input_sha256': 'e' * 64, 'input_present': True, 'prefer': 'auto',
                'catalog_sha256': launch.digest(previous), 'program_sha256': launch.digest(previous['programs']['check']),
                'binding_schema': 'omc-launch-intent/2',
                'execution_binding_sha256': launch.execution_binding(previous, 'check', 'fixture'),
            }
            run = runs / 'waiting-id'; run.mkdir()
            launch.atomic(run / 'run.json', {'schema': 'omc-program-run/1', 'run_id': 'waiting-id',
                                             'status': 'WAITING', 'request': request})
            result = subprocess.run(
                [sys.executable, '-B', 'cli.py', 'rollout', 'select', 'check', '--id', 'waiting-id',
                 '--on', 'fixture', '--catalog', str(current_path)],
                cwd=Path(__file__).parents[1], capture_output=True, text=True, check=True)
            value = json.loads(result.stdout)
            self.assertEqual(value['revision'], 'previous')
            self.assertEqual(Path(value['previous_catalog_snapshot']).name, launch.digest(previous) + '.json')


if __name__ == '__main__':
    unittest.main()
