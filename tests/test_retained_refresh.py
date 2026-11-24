import json
import io
from pathlib import Path
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

from scripts import cluster_job as job


class RetainedRefreshTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name).resolve()
        for name in ('runs', 'packages', 'workspace', 'cache'):
            (self.root / name).mkdir()
        self.policy = {
            'root': str(self.root),
            'work_root': str(self.root / 'workspace'),
            'cache_root': str(self.root / 'cache'),
            'max_retained_bytes': 1024 * 1024,
            'max_run_bytes': 1024 * 1024,
            'max_memory_bytes': 1024 * 1024,
            'disk_reserve_bytes': 0,
            'aggregate_memory_bytes': 1024 * 1024,
            'reserve_bytes': 0,
            'max_parallel': 1,
            'cpu_cores': 1,
            'max_seconds': 60,
            'policy_sha256': 'a' * 64,
            'host_uid': 'host:inspect-eval-01',
            'python_sha256': 'b' * 64,
        }

    def expected(self):
        return {name: job.identity(self.policy)[name]
                for name in ('host_uid', 'policy_sha256', 'runner_sha256', 'python_sha256')}

    def test_scan_writes_exact_owner_cache_and_status_advertises_capability(self):
        (self.root / 'packages' / 'input.tar').write_bytes(b'input')
        (self.root / 'workspace' / 'result').write_bytes(b'result')
        (self.root / 'cache' / 'answer').write_bytes(b'cache')
        before = job.retained_bytes(self.policy)
        value = job.refresh_retained(self.policy, self.expected())
        self.assertEqual(value['status'], 'REFRESHED')
        self.assertEqual(value['source'], 'OWNER_SCAN')
        self.assertEqual(value['retained_bytes'], before)
        self.assertGreater(value['entries_scanned'], 0)
        stored = json.loads((self.root / 'storage-accounting.json').read_text())
        self.assertEqual(stored['bytes'], value['retained_bytes'])
        self.assertEqual(stored['policy_sha256'], self.policy['policy_sha256'])
        with patch.object(job, 'active', return_value=[]), \
                patch.object(job, 'memory_available', return_value=1):
            self.assertEqual(job.status(self.policy)['retained_refresh_version'], 1)

    def test_fresh_cache_avoids_tree_walk(self):
        now = time.time()
        (self.root / 'storage-accounting.json').write_text(json.dumps({
            'bytes': 123, 'observed_at_epoch': now, 'policy_sha256': self.policy['policy_sha256'],
        }))
        with patch.object(job, 'retained_roots', side_effect=AssertionError('tree walk')):
            value = job.refresh_retained(self.policy, self.expected())
        self.assertEqual(value['status'], 'REFRESHED')
        self.assertEqual(value['source'], 'FRESH_CACHE')
        self.assertEqual(value['retained_bytes'], 123)
        self.assertEqual(value['entries_scanned'], 0)

    def test_active_or_incomplete_scan_preserves_old_cache(self):
        cache = self.root / 'storage-accounting.json'
        cache.write_text(json.dumps({
            'bytes': 77, 'observed_at_epoch': time.time() - 301,
            'policy_sha256': self.policy['policy_sha256'],
        }))
        run = self.root / 'runs' / 'busy'
        run.mkdir()
        (run / 'run.json').write_text(json.dumps({'status': 'RUNNING'}))
        value = job.refresh_retained(self.policy, self.expected())
        self.assertEqual(value['status'], 'INCOMPLETE')
        self.assertEqual(value['reason'], 'ACTIVE_OWNER_RUN')
        self.assertEqual(json.loads(cache.read_text())['bytes'], 77)
        (run / 'run.json').write_text(json.dumps({'status': 'SUCCEEDED'}))
        with patch.object(job, 'bounded_tree_bytes',
                          side_effect=job.RetainedRefreshIncomplete('TIME_LIMIT')):
            value = job.refresh_retained(self.policy, self.expected())
        self.assertEqual(value['status'], 'INCOMPLETE')
        self.assertEqual(value['reason'], 'TIME_LIMIT')
        self.assertEqual(json.loads(cache.read_text())['bytes'], 77)

    def test_identity_and_tree_binding_fail_closed_without_changing_cache(self):
        cache = self.root / 'storage-accounting.json'
        cache.write_text(json.dumps({
            'bytes': 77, 'observed_at_epoch': time.time() - 301,
            'policy_sha256': self.policy['policy_sha256'],
        }))
        wrong = {**self.expected(), 'policy_sha256': 'c' * 64}
        with self.assertRaisesRegex(ValueError, 'identity'):
            job.refresh_retained(self.policy, wrong)
        self.assertEqual(json.loads(cache.read_text())['bytes'], 77)
        with patch.object(job, 'bounded_tree_bytes', side_effect=OSError('slow mount')):
            value = job.refresh_retained(self.policy, self.expected())
        self.assertEqual(value['status'], 'INCOMPLETE')
        self.assertEqual(value['reason'], 'STORAGE_READ_ERROR')
        self.assertEqual(json.loads(cache.read_text())['bytes'], 77)
        workspace = self.root / 'workspace'
        workspace.rmdir()
        workspace.symlink_to(self.root / 'cache')
        with self.assertRaisesRegex(ValueError, 'root changed'):
            job.bounded_tree_bytes(workspace, deadline=time.monotonic() + 1, entry_limit=10)

    def test_directory_links_match_existing_retained_policy_and_entry_budget(self):
        target = self.root / 'target'
        target.mkdir()
        (target / 'hidden').write_bytes(b'not-counted-through-link')
        (self.root / 'packages' / 'target-link').symlink_to(target, target_is_directory=True)
        legacy = job.retained_bytes(self.policy)
        counted, entries = job.bounded_tree_bytes(
            self.root, deadline=time.monotonic() + 1, entry_limit=100,
        )
        self.assertEqual(counted, legacy)
        self.assertGreater(entries, 0)
        with self.assertRaisesRegex(job.RetainedRefreshIncomplete, 'ENTRY_LIMIT'):
            job.bounded_tree_bytes(self.root, deadline=time.monotonic() + 1, entry_limit=1)

    def test_busy_lock_and_final_deadline_do_not_publish_a_new_sample(self):
        cache = self.root / 'storage-accounting.json'
        cache.write_text(json.dumps({
            'bytes': 77, 'observed_at_epoch': time.time() - 301,
            'policy_sha256': self.policy['policy_sha256'],
        }))
        with patch.object(job, 'Lock', side_effect=BlockingIOError):
            value = job.refresh_retained(self.policy, self.expected())
        self.assertEqual(value['status'], 'INCOMPLETE')
        self.assertEqual(value['reason'], 'OWNER_OR_STAGE_BUSY')
        self.assertEqual(json.loads(cache.read_text())['bytes'], 77)
        with self.assertRaisesRegex(job.RetainedRefreshIncomplete, 'TIME_LIMIT'):
            job.save_retained_sample(cache, {
                'bytes': 88, 'observed_at_epoch': time.time(),
                'policy_sha256': self.policy['policy_sha256'],
            }, time.monotonic() - 1)
        self.assertEqual(json.loads(cache.read_text())['bytes'], 77)

    def test_invalid_or_oversized_cache_never_avoids_a_safe_rescan(self):
        cache = self.root / 'storage-accounting.json'
        cache.write_bytes(b'{' + b' ' * job.RETAINED_REFRESH_MAX_CACHE_BYTES)
        with patch.object(job, 'bounded_tree_bytes', side_effect=OSError('permission denied')):
            value = job.refresh_retained(self.policy, self.expected())
        self.assertEqual(value['status'], 'INCOMPLETE')
        self.assertEqual(value['reason'], 'STORAGE_READ_ERROR')
        self.assertGreater(cache.stat().st_size, job.RETAINED_REFRESH_MAX_CACHE_BYTES)

    def test_normal_config_status_and_refresh_cli_keep_the_owner_contract(self):
        policy = {
            **self.policy,
            'schema': 'omc-cluster-owner/1',
            'enabled': True,
            'authority': 'Dimension Walker',
            'python': sys.executable,
            'python_sha256': job.sha(sys.executable),
            'max_memory_bytes': 4 * 1024 * job.MIB,
            'aggregate_memory_bytes': 4 * 1024 * job.MIB,
            'reserve_bytes': 2 * 1024 * job.MIB,
            'cpu_cores': 1,
            'max_seconds': 60,
            'max_parallel': 1,
            'tasks': {'check': 'true'},
            'max_archive_bytes': 1024 * 1024,
            'max_package_bytes': 1024 * 1024,
        }
        path = self.root / 'owner.json'
        path.write_text(json.dumps(policy))
        configured = job.config(path)
        def invoke(arguments):
            output = io.StringIO()
            with patch.object(sys, 'argv', ['cluster_job.py', '--config', str(path), *arguments]), \
                    redirect_stdout(output):
                self.assertEqual(job.main(), 0)
            return json.loads(output.getvalue())
        status = invoke(['status'])
        self.assertEqual(status['retained_refresh_version'], 1)
        expected = {field: job.identity(configured)[field] for field in
                    ('host_uid', 'policy_sha256', 'runner_sha256', 'python_sha256')}
        refreshed = invoke(['refresh-retained', '--expected', json.dumps(expected)])
        self.assertEqual(refreshed['schema'], 'omc-retained-refresh/1')
        self.assertEqual(refreshed['status'], 'REFRESHED')
        self.assertEqual(refreshed['host_uid'], self.policy['host_uid'])


if __name__ == '__main__':
    unittest.main()
