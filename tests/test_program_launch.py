import copy
import hashlib
import io
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

from scripts import program_launch as l

HASH_EXECUTABLE=str(Path(shutil.which('sha256sum') or shutil.which('shasum')).resolve())


def catalog():
    nodes = {
        'dev-01': dict(uid='host:dev-01', adapter='scratch', authority='Dimension Walker',
                       runner='/bin/scratch', reserve_bytes=8*l.GIB, max_job_bytes=8*l.GIB, source_ref='owner:local'),
        'delltower': dict(uid='host:delltower-precision-7960', adapter='ailab-batch', authority='METAHUMO',
                          runner='/bin/batch', observer='/bin/rebalance', ssh=['delltower'], owner_node='delltower',
                          profile=None, reserve_bytes=25*l.GIB, max_job_bytes=l.GIB, source_ref='owner:dell'),
        'dtd': dict(uid='host:dtd', adapter='ailab-batch', authority='METAHUMO', runner='/bin/batch',
                    observer='/bin/rebalance', ssh=['delltower', 'dtd'], owner_node='dtd', profile='dtd-kjra',
                    reserve_bytes=12*l.GIB, max_job_bytes=40*l.GIB, source_ref='owner:dtd'),
    }
    p = dict(kind='batch', memory_bytes=l.GIB, timeout_seconds=10, max_output_bytes=1024**2,
             max_disk_bytes=1024**2, stdin='workload-data', source_ref='test:contract', profiles={})
    for name in nodes:
        p['profiles'][name] = dict(argv=[HASH_EXECUTABLE], cwd='/', executable_sha256='a'*64)
    return dict(schema='omc-program-catalog/1', authority='OWNER_LOCAL_CONFIGURATION', nodes=nodes,
                programs={'hash': p}, source_refs=['test:owner'])


def probe(node):
    return dict(at=time.time(), ttl=30, available_bytes=64*l.GIB, owner_room_bytes=32*l.GIB,
                reservation=False, owner_state='TEST')


def planning(c, name, memory=None, on=None, prefer='dev-01'):
    return l.plan(c, name, memory, on, prefer, probe=probe, pinner=lambda *a: 'a'*64)


class LaunchTests(unittest.TestCase):
    def test_recovery_shutdown_requires_its_persisted_receipt_and_returned_lease(self):
        from scripts import async_phase_evidence
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name in ('receipts','leases','attempt'):
                (root/name).mkdir()
            receipt_id = 'b'*32
            receipt = {'schema':'storage-job-receipt/v1', 'id':receipt_id, 'label':l.owner_label('example'),
                       'project':'project', 'ram_limit_bytes':123, 'budget_bytes':456, 'exit_code':143, 'reason':'interrupted',
                       'started_at':'2026-12-09T00:00:01+00:00', 'finished_at':'2026-12-09T00:00:02+00:00'}
            line = json.dumps(receipt)
            (root/'attempt/stderr').write_text(line+'\n')
            (root/'receipts'/(receipt_id+'.json')).write_text(line)
            begin = l.datetime.fromisoformat(receipt['started_at']).timestamp()
            with patch.object(async_phase_evidence, 'SCRATCH_RECEIPTS_ROOT', root/'receipts'):
                args = (root/'attempt','example','project',123,456,143)
                l.confirm_recovery_shutdown(*args,begin-1,begin+2)
                invalid = json.dumps({**receipt, 'exit_code':0})
                (root/'attempt/stderr').write_text(invalid+'\n')
                (root/'receipts'/(receipt_id+'.json')).write_text(invalid)
                with self.assertRaisesRegex(ValueError, 'this attempt'):
                    l.confirm_recovery_shutdown(*args[:-1],0,begin-1,begin+2)
                (root/'attempt/stderr').write_text(line+'\n')
                (root/'receipts'/(receipt_id+'.json')).write_text(line)
                with self.assertRaisesRegex(ValueError, 'this attempt'):
                    l.confirm_recovery_shutdown(*args,begin+1,begin+2)
                (root/'leases'/(receipt_id+'.json')).write_text('{}')
                with self.assertRaisesRegex(ValueError, 'lease remains'):
                    l.confirm_recovery_shutdown(*args,begin-1,begin+2)

    def test_owner_can_publish_a_terminal_receipt_before_the_original_hard_deadline(self):
        program = """import signal, sys, time
def close(sig, frame):
    time.sleep(.05)
    print('native terminal receipt', file=sys.stderr, flush=True)
    sys.exit(125)
signal.signal(signal.SIGTERM, close)
while True:
    time.sleep(.05)
"""
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            start = time.monotonic()
            result = l.execute([sys.executable, '-c', program], folder, None, root, 2, 4096,
                               absolute_deadline=start+2, shutdown_at=start+.5)
            self.assertEqual(result, {'returncode':125, 'transport_error':None, 'owner_shutdown_requested':True})
            self.assertIn('native terminal receipt', (root/'stderr').read_text())

    def test_unresponsive_owner_stays_unknown_at_hard_deadline(self):
        program = "import signal,time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(12)"
        with tempfile.TemporaryDirectory() as folder:
            start = time.monotonic()
            result = l.execute([sys.executable, '-c', program], folder, None, Path(folder), 1, 4096,
                               absolute_deadline=start+1, shutdown_at=start+.5)
            self.assertEqual(result['transport_error'], 'TRANSPORT_DEADLINE')
            self.assertLess(result['returncode'], 0)
            self.assertTrue(result['owner_shutdown_requested'])

    def test_parallel_rollout_requires_shared_native_ledger_and_distinct_runner(self):
        c = catalog()
        c['nodes']['wsl'] = dict(uid='host:windows-metahumo-wsl', adapter='cluster-job', authority='Dimension Walker',
                                 runner='/opt/runner-new.py', python='/usr/bin/python3', config='/opt/owner.json',
                                 state_root='/var/lib/omc', ssh=['wsl'], reserve_bytes=2*l.GIB,
                                 max_job_bytes=4*l.GIB, source_ref='test:wsl',
                                 policy_sha256='a'*64, runner_sha256='b'*64, python_sha256='c'*64)
        c['programs']['new'] = copy.deepcopy(c['programs']['hash'])
        c['programs']['new']['profiles'] = {'wsl': dict(argv=['/usr/bin/python3', '/opt/runner-new.py', '--task', 'check'],
                                                            cwd='/var/lib/omc', executable_sha256='c'*64)}
        c['programs']['new']['source_ref'] = 'test:new-runner'
        old_identity = {'host_uid': 'host:windows-metahumo-wsl', 'policy_sha256': 'd'*64,
                        'runner_sha256': 'e'*64, 'python_sha256': 'c'*64}
        old = {'schema': 'omc-program-run/1', 'run_id': 'old', 'status': 'UNKNOWN', 'node': 'wsl',
               'execution_host_uid': old_identity['host_uid'], 'execution_owner': 'cluster-job',
               'owner_ledger_scope_schema': 'omc-cluster-ledger-scope/1',
               'owner_ledger_scope_sha256': 'f'*64,
               'request': {'binding_schema': 'omc-launch-intent/2', 'execution_binding_sha256': '1'*64},
               'plan': {'candidates': [{'node': 'wsl', 'host_uid': old_identity['host_uid'],
                                        'observation': {'owner_identity': old_identity}}]}}
        fresh = {'at': time.time(), 'ttl': 30, 'available_bytes': 8*l.GIB, 'owner_room_bytes': 4*l.GIB,
                 'owner_state': 'SYSTEMD_CGROUP', 'reservation': False,
                 'ledger_scope_schema': 'omc-cluster-ledger-scope/1',
                 'ledger_scope_sha256': 'f'*64,
                 'owner_identity': {'host_uid': old_identity['host_uid'], 'policy_sha256': 'a'*64,
                                    'runner_sha256': 'b'*64, 'python_sha256': 'c'*64}}
        def planner(catalog_value, name, memory, on, prefer):
            self.assertEqual((name, memory, on, prefer), ('new', None, 'wsl', 'auto'))
            return {'schema': 'omc-program-plan/1', 'status': 'READY', 'selected': 'wsl',
                    'candidates': [{'node': 'wsl', 'host_uid': old_identity['host_uid'],
                                    'eligible': True, 'observation': fresh}]}
        value = l.parallel_rollout_plan(c, old, 'new', 'new-run', planner=planner)
        self.assertEqual(value['status'], 'PREPARED_NOT_EXECUTED')
        self.assertFalse(value['reservation_created'])
        self.assertFalse(value['execution_started'])
        self.assertEqual(value['ledger_scope_sha256'], 'f'*64)
        self.assertIn('DUPLICATE_EFFECT_RECEIPT_RECONCILIATION', value['isolated_fixture_required'])
        old.pop('owner_ledger_scope_sha256')
        with self.assertRaisesRegex(ValueError, 'ledger scope proof'):
            l.parallel_rollout_plan(c, old, 'new', 'new-run', planner=planner)

    def test_parallel_rollout_rejects_same_runner_and_different_ledger(self):
        c = catalog()
        c['nodes']['wsl'] = dict(uid='host:windows-metahumo-wsl', adapter='cluster-job', authority='Dimension Walker',
                                 runner='/opt/runner.py', python='/usr/bin/python3', config='/opt/owner.json',
                                 state_root='/var/lib/omc', ssh=['wsl'], reserve_bytes=2*l.GIB,
                                 max_job_bytes=4*l.GIB, source_ref='test:wsl',
                                 policy_sha256='a'*64, runner_sha256='b'*64, python_sha256='c'*64)
        c['programs']['new'] = copy.deepcopy(c['programs']['hash'])
        c['programs']['new']['profiles'] = {'wsl': dict(argv=['/usr/bin/python3', '/opt/runner.py', '--task', 'check'],
                                                            cwd='/var/lib/omc', executable_sha256='c'*64)}
        identity = {'host_uid': 'host:windows-metahumo-wsl', 'policy_sha256': 'a'*64,
                    'runner_sha256': 'b'*64, 'python_sha256': 'c'*64}
        old = {'schema': 'omc-program-run/1', 'run_id': 'old', 'status': 'START_INTENT', 'node': 'wsl',
               'execution_host_uid': identity['host_uid'], 'execution_owner': 'cluster-job',
               'owner_ledger_scope_schema': 'omc-cluster-ledger-scope/1',
               'owner_ledger_scope_sha256': 'f'*64,
               'request': {'binding_schema': 'omc-launch-intent/2', 'execution_binding_sha256': '1'*64},
               'plan': {'candidates': [{'node': 'wsl', 'host_uid': identity['host_uid'],
                                        'observation': {'owner_identity': identity}}]}}
        fresh = {'at': time.time(), 'ttl': 30, 'available_bytes': 8*l.GIB, 'owner_room_bytes': 4*l.GIB,
                 'owner_state': 'SYSTEMD_CGROUP', 'reservation': False,
                 'ledger_scope_schema': 'omc-cluster-ledger-scope/1', 'ledger_scope_sha256': '0'*64,
                 'owner_identity': identity}
        planner = lambda *args: {'status': 'READY', 'selected': 'wsl',
                                 'candidates': [{'node': 'wsl', 'observation': fresh}]}
        with self.assertRaisesRegex(ValueError, 'not distinct'):
            l.parallel_rollout_plan(c, old, 'new', 'new-run', planner=planner)
        c['nodes']['wsl']['runner_sha256'] = 'd'*64
        fresh['owner_identity'] = {**identity, 'runner_sha256': 'd'*64}
        with self.assertRaisesRegex(ValueError, 'same native ledger scope'):
            l.parallel_rollout_plan(c, old, 'new', 'new-run', planner=planner)

    def test_parallel_rollout_cli_is_read_only_until_the_fixture_is_run(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            catalog_path = root / 'catalog.json'
            catalog_path.write_text(json.dumps(catalog()))
            old = root / 'runs' / 'old-run'
            old.mkdir(parents=True)
            (old / 'run.json').write_text(json.dumps({'schema': 'omc-program-run/1', 'run_id': 'old-run'}))
            prepared = {'schema': 'omc-parallel-rollout-plan/1', 'status': 'PREPARED_NOT_EXECUTED',
                        'execution_started': False, 'reservation_created': False}
            with patch.object(l, 'parallel_rollout_plan', return_value=prepared) as rollout, \
                    patch('sys.stdout', new_callable=io.StringIO) as output:
                self.assertEqual(l.main(['--catalog', str(catalog_path), 'parallel-rollout-plan', 'hash',
                                         '--old-id', 'old-run', '--new-id', 'new-run']), 0)
            rollout.assert_called_once()
            self.assertEqual(json.loads(output.getvalue())['status'], 'PREPARED_NOT_EXECUTED')
            self.assertFalse((root / 'runs' / 'new-run').exists())

    def test_waiting_rollout_preserves_old_binding_without_planning_a_new_run(self):
        old = {'schema': 'omc-program-run/1', 'run_id': 'waiting-old', 'status': 'WAITING',
               'request': {'binding_schema': 'omc-launch-intent/2',
                           'execution_binding_sha256': 'a'*64}}
        planner = Mock()
        value = l.parallel_rollout_plan(catalog(), old, 'hash', planner=planner)
        self.assertEqual(value['status'], 'WAITING_REQUIRES_OLD_OWNER_EVIDENCE')
        self.assertFalse(value['reservation_created'])
        self.assertFalse(value['execution_started'])
        self.assertEqual(value['old_execution_binding_sha256'], 'a'*64)
        self.assertIn('PRESERVE_ORIGINAL_WAITING_BINDING', value['review_required'])
        planner.assert_not_called()

    def test_waiting_rollout_cli_needs_no_new_id(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            catalog_path = root / 'catalog.json'
            catalog_path.write_text(json.dumps(catalog()))
            old = root / 'runs' / 'waiting-old'
            old.mkdir(parents=True)
            (old / 'run.json').write_text(json.dumps({
                'schema': 'omc-program-run/1', 'run_id': 'waiting-old', 'status': 'WAITING',
                'request': {'binding_schema': 'omc-launch-intent/2', 'execution_binding_sha256': 'a'*64},
            }))
            with patch('sys.stdout', new_callable=io.StringIO) as output:
                self.assertEqual(l.main(['--catalog', str(catalog_path), 'parallel-rollout-plan', 'hash',
                                         '--old-id', 'waiting-old']), 0)
            value = json.loads(output.getvalue())
            self.assertEqual(value['status'], 'WAITING_REQUIRES_OLD_OWNER_EVIDENCE')
            self.assertFalse((root / 'runs' / 'new-run').exists())

    def test_long_public_id_fits_native_owner_label_without_truncation_collision(self):
        self.assertEqual(l.owner_label('short'), 'omc-short')
        a, b = 'a'*63+'b', 'a'*63+'c'
        self.assertLessEqual(len(l.owner_label(a)), 60)
        self.assertNotEqual(l.owner_label(a), l.owner_label(b))
        self.assertEqual(l.owner_label(a), l.owner_label(a))

    def test_direct_new_program_runs_locally_without_registration_or_catalog_mutation(self):
        c = catalog(); original = copy.deepcopy(c)
        generated, name = l.prepare_invocation(c, ['/usr/bin/printf', '%s', 'value'], '/',
                                              pinner=lambda *a: 'b'*64)
        self.assertEqual(c, original)
        p = generated['programs'][name]
        self.assertEqual(list(p['profiles']), ['dev-01'])
        self.assertEqual(p['profiles']['dev-01']['argv'][-1], 'value')
        self.assertEqual(p['source_ref'], 'cli:omc-launch-exec')

    def test_direct_exact_profile_reuses_graph_and_offloads_for_memory(self):
        generated, name = l.prepare_invocation(catalog(), [HASH_EXECUTABLE], '/',
            memory=12*l.GIB, input_present=True, pinner=lambda *a: 'a'*64)
        self.assertEqual(name, 'hash')
        # DW work never falls back to METAHUMO automatically; only an explicit node crosses.
        auto = planning(generated, name, 12*l.GIB)
        self.assertEqual((auto['status'], auto['selected']), ('WAITING', None))
        self.assertEqual({r['node']: r.get('reason') for r in auto['candidates']}['dtd'], 'AUTHORITY_BOUNDARY')
        self.assertEqual(l.plan(generated, name, 12*l.GIB, on='dtd', probe=probe, pinner=lambda *x: 'a'*64)['selected'], 'dtd')

    def test_direct_working_directory_requires_declared_independence(self):
        c = catalog()
        with tempfile.TemporaryDirectory() as tmp:
            generated, name = l.prepare_invocation(c, [HASH_EXECUTABLE], tmp, pinner=lambda *a: 'a'*64)
            self.assertNotEqual(name, 'hash')
            self.assertEqual(list(generated['programs'][name]['profiles']), ['dev-01'])
            c['programs']['hash']['invocation_cwd'] = 'independent'
            _, name = l.prepare_invocation(c, [HASH_EXECUTABLE], tmp, pinner=lambda *a: 'a'*64)
            self.assertEqual(name, 'hash')

    def test_direct_replica_uses_existing_owner_and_never_copies_a_project(self):
        c = catalog()
        generated, name = l.prepare_invocation(c, ['/usr/bin/printf', '%s', 'value'], '/',
            replicas=['dtd=/home/kjra'], pinner=lambda *a: 'b'*64)
        self.assertEqual(set(generated['programs'][name]['profiles']), {'dev-01', 'dtd'})
        self.assertEqual(generated['programs'][name]['profiles']['dtd']['cwd'], '/home/kjra')
        self.assertEqual(generated['nodes'], c['nodes'])

    def test_direct_replica_refuses_inline_source_and_ambiguous_profiles(self):
        with self.assertRaisesRegex(ValueError, 'inline source'):
            l.prepare_invocation(catalog(), ['/usr/bin/python3', '-c', 'print(1)'], '/',
                replicas=['dtd=/home/kjra'], pinner=lambda *a: 'b'*64)
        c = catalog(); c['programs']['duplicate'] = copy.deepcopy(c['programs']['hash'])
        with self.assertRaisesRegex(ValueError, 'Ambiguous'):
            l.prepare_invocation(c, [HASH_EXECUTABLE], '/', pinner=lambda *a: 'a'*64)

    def test_direct_command_limits_and_unknown_replica_are_rejected(self):
        for kwargs in ({'timeout': 86401}, {'disk': 65*l.GIB}, {'output': 65*1024**2},
                       {'replicas': ['missing=/']}, {'replicas': ['dtd']}):
            with self.assertRaises((ValueError, KeyError)):
                l.prepare_invocation(catalog(), ['/usr/bin/printf', '%s', 'x'], '/',
                                     pinner=lambda *a: 'a'*64, **kwargs)

    def test_graph_answers_program_host_owner_and_hop(self):
        c = l.validate(catalog()); g = l.graph(c)
        edges = {(e['from_uid'], e['type'], e['to_uid']) for e in g['relations']}
        self.assertIn(('omc:program:hash:profile:dtd', 'RUNS_ON', 'host:dtd'), edges)
        self.assertIn(('omc:launch-route:dtd', 'VIA', 'host:delltower-precision-7960'), edges)
        self.assertIn(('omc:program:hash:profile:dtd', 'CONTROLLED_BY', 'omc:launch-owner:dtd'), edges)
        self.assertTrue(all(n['properties']['locator'].startswith('file://') for n in g['nodes']))

    def test_local_preferred_and_memory_overflow_routes_remote(self):
        c = catalog()
        self.assertEqual(planning(c, 'hash')['selected'], 'dev-01')
        result = planning(c, 'hash', 12*l.GIB)
        self.assertEqual((result['status'], result['selected']), ('WAITING', None))
        self.assertEqual(planning(c, 'hash', 12*l.GIB, prefer='auto')['selection_policy'], 'DW_ONLY_PERSONAL_WORKER_THEN_LOCAL')
        self.assertFalse(result['reservation_created'])
        # Preferring a DW node does not widen the fallback to another authority.
        self.assertIsNone(l.plan(c, 'hash', 12*l.GIB, prefer='dev-01', probe=probe, pinner=lambda *x: 'a'*64)['selected'])

    def test_actual_low_local_observation_falls_back(self):
        def low(n):
            o = probe(n)
            if n['adapter'] == 'scratch': o['available_bytes'] = 8*l.GIB
            return o
        result = l.plan(catalog(), 'hash', probe=low, pinner=lambda *a: 'a'*64)
        self.assertNotEqual(result['selected'], 'dev-01')
        self.assertEqual(result['candidates'][0]['reason'], 'MEMORY_RESERVE')

    def test_stale_and_unknown_are_not_zero_or_available(self):
        def stale(n): return {**probe(n), 'at': time.time()-31}
        self.assertEqual(l.plan(catalog(), 'hash', probe=stale, pinner=lambda *a: 'a'*64)['status'], 'WAITING')
        def unknown(n): raise ValueError('owner unavailable')
        self.assertIsNone(l.plan(catalog(), 'hash', probe=unknown)['selected'])

    def test_changed_executable_and_explicit_unavailable_node_do_not_fallback(self):
        c = catalog()
        self.assertEqual(l.plan(c, 'hash', on='dev-01', probe=probe, pinner=lambda *a: 'b'*64)['status'], 'WAITING')
        self.assertIsNone(planning(c, 'hash', 12*l.GIB, on='dev-01')['selected'])

    def test_unknown_gateway_duplicate_host_and_wrong_authority_rejected(self):
        for mutate in (lambda c: c['nodes']['dtd'].update(ssh=['absent', 'dtd']),
                       lambda c: c['nodes']['dtd'].update(uid='host:dev-01'),
                       lambda c: c['nodes']['dev-01'].update(authority='METAHUMO')):
            c = catalog(); mutate(c)
            with self.assertRaises(ValueError): l.validate(c)

    def test_shell_metacharacters_remain_single_remote_arguments(self):
        c = catalog(); p = c['programs']['hash']; profile = p['profiles']['dtd']
        profile.update(argv=['/usr/bin/printf', '%s', '$(touch BAD);`id`'], cwd='/a b')
        argv = l.command(c['nodes']['dtd'], p, profile, 'unit1', l.GIB)
        inner = shlex.split(argv[-1]); command = shlex.split(inner[-1])
        self.assertEqual(command[:2], ['/bin/sh', '-c'])
        script = command[2]
        self.assertIn("cd -- '/a b'", script)
        self.assertEqual(shlex.split(script.split(' && exec ', 1)[1])[-1], '$(touch BAD);`id`')

    def test_scratch_profile_forwards_only_its_registered_storage_profile_and_disk_growth(self):
        c = catalog()
        profile = c['programs']['hash']['profiles']['dev-01']
        profile['storage_profile'] = 'hswm-native'
        c['programs']['hash']['max_disk_bytes'] = l.GIB
        argv = l.command(c['nodes']['dev-01'], c['programs']['hash'], profile, 'hswm-cost', 1024**3)
        self.assertEqual(argv[:5], ['/bin/scratch', '--storage-profile', 'hswm-native', 'run', 'omc-hswm-cost'])
        self.assertIn('--max-bytes', argv)
        self.assertEqual(argv[argv.index('--max-bytes') + 1], str(l.GIB))
        self.assertEqual(argv[argv.index('--ram-bytes') + 1], str(l.GIB))
        plain = l.command(c['nodes']['dev-01'], c['programs']['hash'],
                          {key: value for key, value in profile.items() if key != 'storage_profile'}, 'plain', l.GIB)
        self.assertNotIn('--storage-profile', plain)

    def test_scratch_tmpfs_is_registered_in_binding_and_subtracted_from_native_disk_budget(self):
        c = catalog(); profile = c['programs']['hash']['profiles']['dev-01']
        profile['scratch_tmpfs_bytes'] = 64 * 1024**2
        c['programs']['hash']['max_disk_bytes'] = 2*l.GIB
        l.validate(c)
        argv = l.command(c['nodes']['dev-01'], c['programs']['hash'], profile, 'tmpfs-cost', l.GIB)
        self.assertEqual(argv[argv.index('--max-bytes') + 1], str(2*l.GIB - 64 * 1024**2))
        self.assertEqual(argv[argv.index('--ram-bytes') + 1], str(l.GIB))
        self.assertEqual(argv[argv.index('--memory-bytes') + 1], str(64 * 1024**2))
        baseline = copy.deepcopy(c)
        del baseline['programs']['hash']['profiles']['dev-01']['scratch_tmpfs_bytes']
        self.assertNotEqual(l.execution_binding(c, 'hash', 'dev-01'), l.execution_binding(baseline, 'hash', 'dev-01'))
        variants = {row['uid']: row['properties'] for row in l.graph(c)['nodes']}
        self.assertEqual(variants['omc:program:hash:profile:dev-01']['scratch_tmpfs_bytes'], 64 * 1024**2)

    def test_scratch_tmpfs_preview_uses_total_native_budget_while_run_splits_it(self):
        c = catalog(); p = c['programs']['hash']; p['max_disk_bytes'] = 2*l.GIB
        p['profiles']['dev-01']['scratch_tmpfs_bytes'] = 64 * 1024**2
        base = {'available': 1, 'observed_epoch': time.time(), 'storage_budget_preview_protocol': 1,
                'resource_headroom': {'blockers': [], 'available_memory_bytes': 64*l.GIB,
                                      'limits': {'min_available_memory_bytes': 8*l.GIB}},
                'submission': {'can_attempt_admission': True, 'blockers': []},
                'ram_admission': {'schema': 'storage-ram-admission/v1', 'method': 'FULL_DECLARED_CAPS',
                                  'maximum_request_bytes': 8*l.GIB, 'committed_bytes': 0,
                                  'available_memory_bytes': 64*l.GIB, 'reserve_bytes': 8*l.GIB,
                                  'unknown_lease_ids': [], 'blockers': []}}
        seen = []
        def query(n, argv, timeout=25):
            seen.append(argv)
            if '--max-bytes' not in argv:
                return json.dumps(base).encode()
            return json.dumps({**base, 'storage_budget': {'schema': 'storage-budget-preview/v1', 'tier': 'bulk',
                'storage_profile': None, 'requested_bytes': 2*l.GIB,
                'reservation_created': False, 'status': 'READY'}}).encode()
        with patch.object(l, 'query', side_effect=query), patch.object(l, 'observe', return_value={'memory_available_bytes': 64*l.GIB, 'boot_id': 'boot'}):
            value = l.plan(c, 'hash', memory=l.GIB, on='dev-01', probe=l.observation, pinner=lambda *a: 'a'*64)
        storage = value['candidates'][0]['observation']['storage_budget']
        self.assertEqual(storage['requested_bytes'], 2*l.GIB)
        self.assertEqual(storage['disk_budget_bytes'], 2*l.GIB - 64*1024**2)
        self.assertEqual(storage['scratch_tmpfs_bytes'], 64*1024**2)
        self.assertEqual(seen[0][-2:], ['--ram-bytes', str(l.GIB)])
        self.assertEqual(seen[1][-2:], ['--max-bytes', str(2*l.GIB)])
        argv = l.command(c['nodes']['dev-01'], p, p['profiles']['dev-01'], 'preview-split', l.GIB)
        self.assertEqual(argv[argv.index('--max-bytes') + 1], str(2*l.GIB - 64*1024**2))

    def test_scratch_tmpfs_rejects_non_scratch_invalid_disk_and_workload_ram_combinations(self):
        for value in (0, 65*1024**2):
            c = catalog(); c['programs']['hash']['profiles']['dev-01']['scratch_tmpfs_bytes'] = value
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, 'Scratch tmpfs'):
                l.validate(c)
        c = catalog(); c['programs']['hash']['max_disk_bytes'] = 64*1024**2
        c['programs']['hash']['profiles']['dev-01']['scratch_tmpfs_bytes'] = 64*1024**2
        with self.assertRaisesRegex(ValueError, 'native disk'):
            l.validate(c)
        c = catalog(); c['programs']['hash']['profiles']['dtd']['scratch_tmpfs_bytes'] = 1
        with self.assertRaisesRegex(ValueError, 'local scratch'):
            l.validate(c)
        c = catalog(); c['nodes']['dev-01']['max_job_bytes'] = 3*l.GIB
        c['programs']['hash']['memory_bytes'] = 3*l.GIB
        c['programs']['hash']['max_disk_bytes'] = 128*1024**2
        c['programs']['hash']['profiles']['dev-01']['scratch_tmpfs_bytes'] = 64*1024**2
        value = l.plan(c, 'hash', on='dev-01', probe=probe, pinner=lambda *a: 'a'*64)
        self.assertEqual(value['status'], 'READY')
        argv = l.command(c['nodes']['dev-01'], c['programs']['hash'],
                         c['programs']['hash']['profiles']['dev-01'], 'exact-cap', 3*l.GIB)
        self.assertEqual(argv[argv.index('--memory-bytes') + 1], str(64*1024**2))

    def test_scratch_admission_observation_receives_registered_profile_and_requested_ram(self):
        c = catalog(); profile = c['programs']['hash']['profiles']['dev-01']
        profile['storage_profile'] = 'hswm-native'
        observed = []
        response = {'available': 1, 'observed_epoch': time.time(),
                    'resource_headroom': {'blockers': [], 'available_memory_bytes': 64*l.GIB,
                                          'limits': {'min_available_memory_bytes': 8*l.GIB}},
                    'submission': {'can_attempt_admission': True, 'blockers': []},
                    'ram_admission': {'schema': 'storage-ram-admission/v1', 'method': 'FULL_DECLARED_CAPS',
                                      'maximum_request_bytes': 8*l.GIB, 'committed_bytes': 0,
                                      'available_memory_bytes': 64*l.GIB, 'reserve_bytes': 8*l.GIB,
                                      'unknown_lease_ids': [], 'blockers': []}}
        def query(n, argv, timeout=25):
            observed.append(argv); return json.dumps(response).encode()
        with patch.object(l, 'query', side_effect=query), patch.object(l, 'observe', return_value={'memory_available_bytes': 64*l.GIB, 'boot_id': 'boot'}):
            value = l.plan(c, 'hash', memory=l.GIB, on='dev-01', probe=l.observation, pinner=lambda *a: 'a'*64,
                           admission_label='omc-measured')
        self.assertEqual(value['status'], 'READY')
        self.assertEqual(observed[0], ['/bin/scratch', '--storage-profile', 'hswm-native', 'jobs',
                                       '--for-label', 'omc-measured', '--ram-bytes', str(l.GIB)])

    def test_scratch_native_ram_blocker_prevents_ready_preview_and_run_plan(self):
        c = catalog()
        response = {'schema': 'storage-jobs/v1', 'available': 1, 'observed_epoch': time.time(), 'storage_budget_preview_protocol': 1,
                    'resource_headroom': {'blockers': [], 'available_memory_bytes': 64*l.GIB,
                                          'limits': {'min_available_memory_bytes': 8*l.GIB}},
                    'submission': {'label': 'omc-inventory-canary-20261203', 'requested_ram_bytes': 128*1024**2,
                                   'reservation_created': False, 'project': '0' * 20, 'can_attempt_admission': True, 'blockers': [],
                                   'queued_behind': False},
                    'ram_admission': {'schema': 'storage-ram-admission/v1', 'method': 'FULL_DECLARED_CAPS',
                                      'maximum_request_bytes': 0, 'committed_bytes': 0,
                                      'available_memory_bytes': 64*l.GIB, 'reserve_bytes': 8*l.GIB,
                                      'unknown_lease_ids': [], 'blockers': ['ram-budget-exhausted']}}
        storage = {'schema': 'storage-budget-preview/v1', 'tier': 'bulk', 'storage_profile': None,
                   'requested_bytes': 16*1024**2, 'reservation_created': False, 'status': 'READY'}
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(l, 'query', side_effect=[json.dumps(response).encode(),
                                                       json.dumps({**response, 'storage_budget': storage}).encode()]), \
                    patch.object(l, 'scratch_project_identity', return_value='0' * 20):
                preview = l.scratch_admission_preview(c, label='omc-inventory-canary-20261203',
                                                      ram_bytes=128*1024**2, disk_bytes=16*1024**2,
                                                      cwd=directory)
        self.assertEqual(preview['status'], 'BLOCKED')
        self.assertEqual(preview['diagnostic']['ram_admission']['blockers'], ['ram-budget-exhausted'])

    def test_storage_profile_is_limited_to_named_local_scratch_profiles(self):
        c = catalog()
        c['programs']['hash']['profiles']['dtd']['storage_profile'] = 'hswm-native'
        with self.assertRaisesRegex(ValueError, 'Storage profile requires local scratch owner'):
            l.validate(c)

    def test_scratch_plan_uses_native_disk_budget_and_keeps_capacity_refusal(self):
        c = catalog()
        program = c['programs']['hash']
        program['profiles']['dev-01']['storage_profile'] = 'hswm-native'
        program['max_disk_bytes'] = l.GIB
        response = {'available': 1, 'observed_epoch': time.time(), 'storage_budget_preview_protocol': 1,
                    'resource_headroom': {'blockers': [], 'available_memory_bytes': 64*l.GIB,
                                          'limits': {'min_available_memory_bytes': 8*l.GIB}},
                    'submission': {'can_attempt_admission': True, 'blockers': []}}
        capacity = {'schema': 'storage-budget-preview/v1', 'storage_profile': 'hswm-native', 'tier': 'bulk',
                    'requested_bytes': l.GIB, 'reservation_created': False}
        for status in ('BLOCKED', 'UNAVAILABLE', 'READY'):
            with self.subTest(status=status):
                storage = {**capacity, 'status': status}
                if status == 'BLOCKED':
                    storage['reason'] = 'Thin pool is critical'
                replies = [json.dumps(value).encode() for value in (response, {**response, 'storage_budget': storage})]
                with (patch.object(l, 'query', side_effect=replies) as query,
                      patch.object(l, 'observe', return_value={'memory_available_bytes': 64*l.GIB, 'boot_id': 'boot'})):
                    result = l.plan(c, 'hash', memory=l.GIB, on='dev-01', probe=l.observation, pinner=lambda *a: 'a'*64)
                argv = query.call_args_list[-1].args[1]
                self.assertEqual(argv[:5], ['/bin/scratch', '--storage-profile', 'hswm-native', 'jobs', '--for-label'])
                self.assertEqual(argv[-2:], ['--max-bytes', str(l.GIB)])
                row = result['candidates'][0]
                if status == 'READY':
                    self.assertEqual(result['status'], 'READY')
                    self.assertFalse(row['observation']['storage_budget']['reservation_created'])
                else:
                    self.assertEqual(result['status'], 'WAITING')
                    self.assertEqual(row['owner_admission']['storage_budget']['status'], status)
                    if status == 'BLOCKED':
                        self.assertIn('Thin pool is critical', row['reason'])
        c = catalog(); c['programs']['hash']['profiles']['dev-01']['storage_profile'] = 'wrong/name'
        with self.assertRaises(ValueError):
            l.validate(c)

    def test_pinned_read_only_preview_keeps_legacy_runner_capacity_refusal(self):
        c = catalog()
        program = c['programs']['hash']
        program['profiles']['dev-01']['storage_profile'] = 'hswm-native'
        program['max_disk_bytes'] = l.GIB
        preview = '/opt/omc/storage-budget-preview'
        admission = {'available': 1, 'observed_epoch': time.time(),
                     'implementation_sha256': 'd' * 64,
                     'resource_headroom': {'blockers': [], 'available_memory_bytes': 64*l.GIB,
                                           'limits': {'min_available_memory_bytes': 8*l.GIB}},
                     'submission': {'can_attempt_admission': True, 'blockers': []}}
        receipt = {'schema': 'storage-budget-preview/v1', 'storage_profile': 'hswm-native',
                   'tier': 'bulk', 'requested_bytes': l.GIB, 'reservation_created': False,
                   'runner_implementation_sha256': 'd' * 64,
                   'preview_implementation_sha256': 'c' * 64,
                   'status': 'BLOCKED', 'reason': 'Thin pool is critical'}
        binding = {'helper': preview, 'runner_wrapper_sha256': 'b' * 64,
                   'runner_implementation_sha256': 'd' * 64, 'helper_sha256': 'c' * 64}
        replies = [json.dumps(value).encode() for value in (admission, receipt)]
        with (patch.object(l, 'query', side_effect=replies) as query,
              patch.object(l, 'pin', return_value='b' * 64),
              patch.object(l, 'local_storage_preview_binding', return_value=binding),
              patch.object(l, 'observe', return_value={'memory_available_bytes': 64*l.GIB, 'boot_id': 'boot'})):
            result = l.plan(c, 'hash', memory=l.GIB, on='dev-01', probe=l.observation,
                            pinner=lambda *a: 'a'*64, admission_label='omc-preview')
        row = result['candidates'][0]
        self.assertEqual(result['status'], 'WAITING')
        self.assertEqual(row['owner_admission']['storage_budget']['status'], 'BLOCKED')
        helper = query.call_args_list[-1].args[1]
        self.assertEqual(helper[:5], ['/usr/bin/python3', '-B', preview, '--wrapper', '/bin/scratch'])
        self.assertEqual(helper[-2:], ['--max-bytes', str(l.GIB)])
        self.assertEqual(row['owner_admission']['storage_budget']['runner_implementation_sha256'], 'd' * 64)

    def test_bulk_refusal_selects_another_registered_personal_owner(self):
        c = catalog()
        remote = dict(uid='host:windows-metahumo-wsl', adapter='cluster-job', authority='Dimension Walker',
                      runner='/opt/runner.py', python='/usr/bin/python3', config='/opt/owner.json',
                      state_root='/var/lib/omc', ssh=['wsl'], reserve_bytes=2*l.GIB,
                      max_job_bytes=4*l.GIB, source_ref='test:wsl',
                      policy_sha256='a'*64, runner_sha256='b'*64, python_sha256='c'*64)
        c['nodes']['wsl'] = remote
        c['programs']['hash']['profiles']['wsl'] = dict(
            argv=['/usr/bin/python3', '/opt/runner.py', '--task', 'hash'], cwd='/var/lib/omc',
            executable_sha256='a'*64)
        def observe_owner(node):
            if node['adapter'] == 'scratch':
                raise l.AdmissionBlocked('Thin pool is critical', {'storage_budget': {'status': 'BLOCKED'}})
            return probe(node)
        result = l.plan(c, 'hash', prefer='dev-01', probe=observe_owner, pinner=lambda *a: 'a'*64)
        self.assertEqual(result['selected'], 'wsl')
        self.assertFalse(result['reservation_created'])
        reasons = {row['node']:row.get('reason') for row in result['candidates']}
        self.assertEqual(reasons['dev-01'], 'Thin pool is critical')
        self.assertEqual(reasons['delltower'], 'AUTHORITY_BOUNDARY')

    def test_storage_preview_discovery_is_local_scratch_only(self):
        self.assertIsNone(l.local_storage_preview_binding(catalog()['nodes']['dtd'], {}))
        self.assertIsNone(l.local_storage_preview_binding(catalog()['nodes']['dev-01'], {}))

    def test_preview_uses_the_default_profile_without_a_none_argument(self):
        c = catalog()
        c['programs']['hash']['max_disk_bytes'] = l.GIB
        preview = '/opt/omc/storage-budget-preview'
        admission = {'available': 1, 'observed_epoch': time.time(), 'implementation_sha256': 'd' * 64,
                     'resource_headroom': {'blockers': [], 'available_memory_bytes': 64*l.GIB,
                                           'limits': {'min_available_memory_bytes': 8*l.GIB}},
                     'submission': {'can_attempt_admission': True, 'blockers': []}}
        receipt = {'schema': 'storage-budget-preview/v1', 'storage_profile': None, 'tier': 'bulk',
                   'requested_bytes': l.GIB, 'reservation_created': False,
                   'runner_implementation_sha256': 'd' * 64,
                   'preview_implementation_sha256': 'c' * 64, 'status': 'READY'}
        binding = {'helper': preview, 'runner_wrapper_sha256': 'b' * 64,
                   'runner_implementation_sha256': 'd' * 64, 'helper_sha256': 'c' * 64}
        with (patch.object(l, 'query', side_effect=[json.dumps(admission).encode(), json.dumps(receipt).encode()]) as query,
              patch.object(l, 'pin', return_value='b' * 64),
              patch.object(l, 'local_storage_preview_binding', return_value=binding),
              patch.object(l, 'observe', return_value={'memory_available_bytes': 64*l.GIB, 'boot_id': 'boot'})):
            result = l.plan(c, 'hash', memory=l.GIB, on='dev-01', probe=l.observation, pinner=lambda *a: 'a'*64)
        self.assertEqual(result['status'], 'READY')
        self.assertNotIn('--storage-profile', query.call_args_list[-1].args[1])

    def test_storage_preview_descriptor_is_bound_to_the_current_runner_and_helper(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory).resolve()
            runner_sha = 'd' * 64
            root = home / '.local/lib/orca-setting/storage-budget-preview' / runner_sha
            root.mkdir(mode=0o700, parents=True)
            helper = root / 'run.py'
            helper.write_text('# preview\n')
            helper.chmod(0o500)
            helper_sha = hashlib.sha256(helper.read_bytes()).hexdigest()
            binding = {'schema': 'storage-budget-preview-binding/v1', 'owner_uid': os.getuid(),
                       'safe_mode': 'READ_ONLY', 'runner_implementation_sha256': runner_sha,
                       'runner_wrapper_sha256': 'b' * 64, 'helper': str(helper), 'helper_sha256': helper_sha}
            path = root / 'binding.json'
            path.write_text(json.dumps(binding)); path.chmod(0o600)
            with patch.object(l.Path, 'home', return_value=home):
                result = l.local_storage_preview_binding(catalog()['nodes']['dev-01'],
                                                         {'implementation_sha256': runner_sha})
                self.assertEqual(result['helper'], str(helper))
                helper.chmod(0o600)
                helper.write_text('# changed\n')
                with self.assertRaisesRegex(ValueError, 'helper differs'):
                    l.local_storage_preview_binding(catalog()['nodes']['dev-01'],
                                                    {'implementation_sha256': runner_sha})

    def test_owner_pressure_freshness_and_profile_checked(self):
        c = catalog(); n = c['nodes']['dtd']
        raw = dict(node='dtd', profile='dtd-kjra', at=time.time(), daemonAt=time.time(), level='ok',
                   host={'available': 30*l.GIB, 'memory': {'some': 0}}, batch={'high': 20*l.GIB, 'current': l.GIB})
        with patch.object(l, 'query', return_value=json.dumps(raw).encode()):
            self.assertFalse(l.observation(n)['reservation'])
        for change in ({'level': 'critical'}, {'daemonAt': time.time()-60}, {'profile': None}):
            with patch.object(l, 'query', return_value=json.dumps({**raw, **change}).encode()):
                with self.assertRaises(ValueError): l.observation(n)

    def test_ambiguous_start_never_relaunches(self):
        calls = []
        def lost(*args): calls.append(args); raise subprocess.TimeoutExpired('ssh', 1)
        with tempfile.TemporaryDirectory() as directory:
            c = catalog()
            first = l.run(c, 'hash', directory, 'same', on='dtd', planner=planning, executor=lost)
            second = l.run(c, 'hash', directory, 'same', on='dtd', planner=planning, executor=lost)
            self.assertEqual(first['status'], 'UNKNOWN'); self.assertTrue(second['replayed'])
            self.assertEqual(len(calls), 1)
            with self.assertRaises(ValueError): l.run(c, 'hash', directory, 'same', memory=2*l.GIB, on='dtd', planner=planning)

    def test_owner_permit_retries_only_an_archived_preworker_scratch_refusal(self):
        c = catalog()
        p = c['programs']['hash']
        p['memory_bytes'] = 3 * l.GIB
        p['timeout_seconds'] = 1200
        p['max_disk_bytes'] = 2 * l.GIB
        p['profiles'] = {'dev-01': p['profiles']['dev-01']}
        ticket = l.run_ticket(c, 'hash', 'dev-01', 3 * l.GIB,
                              hashlib.sha256(b'fixed-input').hexdigest(), True, None)
        key = l.PREWORKER_RECOVERY_RUN_ID
        receipt = {
            'schema': 'storage-job-receipt/v1', 'id': 'a' * 32,
            'label': l.owner_label(key), 'ram_limit_bytes': 3 * l.GIB,
            'swap_limit_bytes': 0, 'budget_bytes': 2 * l.GIB, 'exit_code': 125,
            'work_dir': None, 'child_pid': None,
            'started_at': '2026-12-03T00:00:00+00:00',
            'finished_at': '2026-12-03T00:02:45.116255+00:00',
            'reason': "Command '['/usr/bin/du']' timed out after 90 seconds",
        }
        def planner(*_args, **_kwargs):
            return {'schema': 'omc-program-plan/1', 'memory_bytes': 3 * l.GIB,
                    'status': 'READY', 'selected': 'dev-01',
                    'candidates': [{'node': 'dev-01', 'host_uid': 'host:dev-01',
                                    'eligible': True, 'observation': probe(c['nodes']['dev-01'])}],
                    'reservation_created': False}
        with tempfile.TemporaryDirectory() as temp:
            checkout = Path(temp).resolve() / 'omc'
            subprocess.run(['git', 'init', '--quiet', str(checkout)], check=True)
            root = checkout / '.local/launch/runs'
            receipt['project'] = l.sha(os.fsencode(checkout / '.git'))[:20]
            folder = root / key; folder.mkdir(parents=True)
            source = Path(temp) / 'input'; source.write_bytes(b'fixed-input')
            request = {'program': 'hash', 'program_sha256': l.digest(p), 'catalog_sha256': l.digest(c),
                       'input_sha256': hashlib.sha256(b'fixed-input').hexdigest(), 'input_present': True,
                       'memory': 3 * l.GIB, 'on': 'dev-01', 'prefer': 'auto',
                       'binding_schema': 'omc-launch-intent/2',
                       'execution_binding_sha256': l.execution_binding(c, 'hash', 'dev-01'),
                       'plan_ticket_sha256': ticket['sha256']}
            old = {'schema': 'omc-program-run/1', 'run_id': key, 'request': request,
                   'plan': planner(), 'status': 'FAILED', 'returncode': 125, 'transport_error': None,
                   'node': 'dev-01', 'execution_host_uid': 'host:dev-01', 'execution_owner': 'scratch',
                   'stdout_sha256': l.sha(b''), 'stderr_sha256': l.sha(
                       (json.dumps(receipt) + '\n').encode())}
            l.atomic(folder / 'run.json', old)
            (folder / 'input').write_bytes(b'fixed-input')
            (folder / 'stdout').write_bytes(b'')
            (folder / 'stderr').write_text(json.dumps(receipt) + '\n')
            original_sha = l.sha((folder / 'run.json').read_bytes())
            permit = {
                'schema': l.PREWORKER_PERMIT_SCHEMA, 'runId': key,
                'inputSha256': request['input_sha256'], 'planTicketSha256': ticket['sha256'],
                'executionBindingSha256': request['execution_binding_sha256'],
                'originalRunSha256': original_sha, 'refusalReceiptId': receipt['id'],
                'refusalReceiptCanonicalSha256': l._canonical_sha(receipt),
                'canaryReceiptId': 'b' * 32, 'priorElapsedSeconds': 165.116255,
                'nativeTimeoutSeconds': 1034, 'maxRetries': 1,
            }
            permit_path = Path(temp) / 'permit.json'; permit_path.write_text(json.dumps(permit))
            home = Path(temp) / 'home'
            persisted = home / '.local/state/storage-guard/receipts' / (receipt['id'] + '.json')
            persisted.parent.mkdir(parents=True)
            persisted.write_text(json.dumps(receipt, sort_keys=True, separators=(',', ':')))
            seen = []
            def executor(argv, cwd, source_stream, directory, timeout, output_limit):
                seen.append((argv, timeout, source_stream.read_bytes()))
                (directory / 'stdout').write_bytes(b'recovered')
                (directory / 'stderr').write_bytes(b'')
                return {'returncode': 0, 'transport_error': None}
            catalog_path = Path(temp) / 'catalog.json'
            l.atomic(catalog_path, c)
            with patch.object(l, 'DEFAULT', catalog_path), \
                    patch.object(l.Path, 'home', return_value=home), \
                    patch.object(l, 'ROOT', checkout), \
                    patch.object(l, '_owner_preworker_permit',
                                 return_value=(permit_path.read_bytes(), permit, 'c' * 64)):
                with self.assertRaisesRegex(ValueError, 'canonical launch directory'):
                    l.preworker_recovery(old, Path(temp) / 'copied-run', request, ticket,
                                         permit_path.read_bytes(), permit)
                waiting_plan = {**planner(), 'selected': None, 'status': 'WAITING'}
                preview = l.run(c, 'hash', root, key, source, on='dev-01',
                                planner=lambda *_: waiting_plan, executor=executor, plan_ticket=ticket,
                                recover_preworker=True)
                self.assertEqual(preview['recovery_preview']['status'], 'WAITING')
                self.assertEqual(l.sha((folder / 'run.json').read_bytes()), original_sha)
                self.assertFalse((folder / 'preworker-recovery').exists())
                self.assertFalse(seen)
                value = l.run(c, 'hash', root, key, source, on='dev-01', planner=planner,
                              executor=executor, plan_ticket=ticket,
                              recover_preworker=True)
                replay = l.run(c, 'hash', root, key, source, on='dev-01', planner=planner,
                               executor=executor, plan_ticket=ticket)
                self.assertTrue(replay['replayed'])
                with self.assertRaisesRegex(ValueError, 'exact scratch refusal'):
                    l.run(c, 'hash', root, key, source, on='dev-01', planner=planner,
                          executor=executor, plan_ticket=ticket, recover_preworker=True)
                self.assertEqual(len(seen), 1)
            self.assertEqual(value['status'], 'SUCCEEDED')
            self.assertEqual(seen[0][1:], (1034, b'fixed-input'))
            self.assertNotIn('--recover-preworker', seen[0][0])
            self.assertEqual(seen[0][0][seen[0][0].index('--timeout') + 1], '1034')
            self.assertIn('OMC_FEEDBACK_PARENT_DEADLINE_MONOTONIC=', ' '.join(seen[0][0]))
            recovery = folder / 'preworker-recovery'
            self.assertEqual(l.sha((recovery / 'original-run.json').read_bytes()), original_sha)
            self.assertEqual((recovery / 'original-stdout').read_bytes(), b'')
            self.assertEqual(Path(value['stdout']).parent, recovery / 'attempt-1')
            self.assertEqual(value['preworker_recovery']['native_timeout_seconds'], 1034)
            self.assertFalse(value['preworker_recovery_metadata']['selected_for_timing'])
            self.assertNotIn('dispatch_timing', value)

    def test_missing_recovery_does_not_create_state_and_ordinary_failure_replays(self):
        c = catalog()
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp) / 'runs' / 'failed'; folder.mkdir(parents=True)
            with self.assertRaises(ValueError):
                l.run(c, 'hash', folder.parent, 'missing', planner=planning, recover_preworker=True)
            self.assertFalse((folder.parent / 'missing').exists())
            request = {'program': 'hash', 'program_sha256': l.digest(c['programs']['hash']),
                       'catalog_sha256': l.digest(c), 'input_sha256': l.sha(b''), 'input_present': False,
                       'memory': None, 'on': None, 'prefer': 'auto',
                       'binding_schema': 'omc-launch-intent/2',
                       'execution_binding_sha256': l.execution_binding(c, 'hash', None)}
            old = {'schema': 'omc-program-run/1', 'run_id': 'failed',
                   'request': request,
                   'status': 'FAILED', 'returncode': 1, 'transport_error': None}
            l.atomic(folder / 'run.json', old)
            replay = l.run(c, 'hash', Path(temp) / 'runs', 'failed', planner=planning)
            self.assertTrue(replay['replayed'])
            self.assertEqual(l.load(folder / 'run.json'), old)

    def test_preworker_permit_must_be_the_single_canonical_owner_ledger_row(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve() / 'orbital_motion_cloud'
            subprocess.run(['git', 'init', '--quiet', str(root)], check=True)
            ledger = root.parent / 'HOH/.usl/local/feedback-20261110/remote/d01-offline-stage-owner-tmpfs-execution-20261203.json'
            ledger.parent.mkdir(parents=True)
            permit = {
                'schema': l.PREWORKER_PERMIT_SCHEMA, 'runId': 'd01-feedback-placement-20261203-01',
                'inputSha256': 'a' * 64, 'planTicketSha256': 'b' * 64,
                'executionBindingSha256': 'c' * 64, 'originalRunSha256': 'd' * 64,
                'refusalReceiptId': 'e' * 32, 'refusalReceiptCanonicalSha256': 'f' * 64,
                'canaryReceiptId': '0' * 32, 'priorElapsedSeconds': 165.116255,
                'nativeTimeoutSeconds': 1034, 'maxRetries': 1,
            }
            row = {'runId': permit['runId'], 'archiveSha256': l.PREWORKER_RECOVERY_ARCHIVE,
                   'node': 'dev-01', 'timeoutSeconds': 1200, 'retryPermit': permit}
            value = {'schema': 'hoh-feedback-execution/1',
                     'parent': 'hoh-feedback-mobility-d01-offline-stage-owner-tmpfs-20261130',
                     'fixedNode': 'dev-01', 'fixedMemoryBytes': 3 * l.GIB,
                     'maxVerifyAttempts': 2, 'maxVerifySeconds': 2400, 'maxAttemptsPerNode': 2,
                     'archiveSha256': l.PREWORKER_RECOVERY_ARCHIVE,
                     'fixedWorkerRevision': l.PREWORKER_RECOVERY_WORKER_REVISION,
                     'fixedWorkerSha256': l.PREWORKER_RECOVERY_WORKER_SHA256,
                     'fixedRunIds': [permit['runId'], 'd01-feedback-placement-20261203-02'],
                     'verifyAttempts': [row]}
            l.atomic(ledger, value)
            profile = {'argv': ['/bin/true', 'run-live-dev01-offline-deadline', '--owner-bulk-control',
                                '--owner-controller-root', str(Path(temp) / 'release'),
                                '--owner-controller-revision', '1' * 40,
                                '--owner-controller-sha256', '2' * 64]}
            with patch.object(l, 'ROOT', root):
                raw, actual, ledger_sha = l._owner_preworker_permit(profile, permit['runId'])
            self.assertEqual((json.loads(raw), actual, ledger_sha), (permit, permit, l.sha(ledger.read_bytes())))
            value['verifyAttempts'].append({**row, 'runId': 'd01-feedback-placement-20261203-02'})
            l.atomic(ledger, value)
            with patch.object(l, 'ROOT', root), self.assertRaisesRegex(ValueError, 'owner ledger'):
                l._owner_preworker_permit(profile, permit['runId'])

    def test_waiting_is_retryable_without_start_intent(self):
        with tempfile.TemporaryDirectory() as directory:
            first = l.run(catalog(), 'hash', directory, 'queued', memory=128*l.GIB, planner=planning)
            self.assertEqual(first['status'], 'WAITING')
            self.assertFalse((Path(directory)/'queued'/'stdout').exists())

    def test_waiting_request_retains_exact_original_input_before_any_dispatch(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / 'caller-input'
            source.write_bytes(b'original bytes')
            runs = root / 'runs'
            executor = Mock(side_effect=AssertionError('waiting job dispatched'))
            first = l.run(catalog(), 'hash', runs, 'queued', source, memory=128*l.GIB,
                          planner=planning, executor=executor)
            snapshot = runs / 'queued' / 'input'
            self.assertEqual(first['status'], 'WAITING')
            self.assertEqual(snapshot.read_bytes(), b'original bytes')
            self.assertEqual(l.sha(snapshot.read_bytes()), first['request']['input_sha256'])
            self.assertEqual(snapshot.stat().st_mode & 0o777, 0o600)
            source.unlink()
            replay = l.run(catalog(), 'hash', runs, 'queued', snapshot, memory=128*l.GIB,
                           planner=planning, executor=executor)
            self.assertEqual(first['request'], replay['request'])
            source.write_bytes(b'different')
            with self.assertRaisesRegex(ValueError, 'different request'):
                l.run(catalog(), 'hash', runs, 'queued', source, memory=128*l.GIB, planner=planning)
            self.assertEqual(snapshot.read_bytes(), b'original bytes')
            source.write_bytes(b'original bytes')
            snapshot.write_bytes(b'conflicting snapshot')
            with self.assertRaisesRegex(ValueError, 'Launch input snapshot differs'):
                l.run(catalog(), 'hash', runs, 'queued', source, memory=128*l.GIB,
                      planner=planning, executor=executor)
            self.assertEqual(snapshot.read_bytes(), b'conflicting snapshot')
            executor.assert_not_called()

    def test_input_snapshot_and_result_are_replayed(self):
        calls = []
        def executor(argv, cwd, source, directory, timeout, limit):
            calls.append(source.read_bytes()); (directory/'stdout').write_bytes(b'answer')
            (directory/'stderr').write_bytes(b''); return dict(returncode=0, transport_error=None)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)/'source.txt'; path.write_bytes(b'known input')
            c = catalog()
            first = l.run(c, 'hash', Path(directory)/'runs', 'same', path, planner=planning, executor=executor)
            second = l.run(c, 'hash', Path(directory)/'runs', 'same', path, planner=planning, executor=executor)
            self.assertEqual(first['status'], 'SUCCEEDED'); self.assertTrue(second['replayed'])
            self.assertEqual(calls, [b'known input']); self.assertEqual(first['stdout_sha256'], hashlib.sha256(b'answer').hexdigest())
            path.write_bytes(b'changed')
            with self.assertRaises(ValueError): l.run(c, 'hash', Path(directory)/'runs', 'same', path, planner=planning)

    def test_lifecycle_separates_observed_dispatch_and_unregistered_verification(self):
        def executor(argv, cwd, source, directory, timeout, limit):
            (directory/'stdout').write_bytes(b'answer')
            (directory/'stderr').write_bytes(b'warning')
            return dict(returncode=0, transport_error=None)
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / 'input'
            source.write_bytes(b'known')
            value = l.run(catalog(), 'hash', Path(directory)/'runs', 'timeline', source,
                          planner=planning, executor=executor)
        phases = value['lifecycle']['phases']
        self.assertEqual(value['status'], 'SUCCEEDED')
        self.assertEqual(phases['input_snapshot']['status'], 'SNAPSHOTTED')
        self.assertEqual(phases['input_snapshot']['input_sha256'], hashlib.sha256(b'known').hexdigest())
        self.assertEqual(phases['owner_dispatch']['status'], 'SUCCEEDED')
        self.assertEqual(phases['result_collection']['status'], 'COLLECTED')
        self.assertEqual({row['name'] for row in phases['result_collection']['artifacts']}, {'stdout', 'stderr'})
        self.assertEqual(phases['verification']['status'], 'NOT_DECLARED')
        self.assertEqual(value['stderr_sha256'], hashlib.sha256(b'warning').hexdigest())

    def test_lifecycle_keeps_missing_collection_and_verification_unresolved(self):
        def executor(argv, cwd, source, directory, timeout, limit):
            return dict(returncode=0, transport_error=None)
        with tempfile.TemporaryDirectory() as directory:
            value = l.run(catalog(), 'hash', Path(directory)/'runs', 'missing-output',
                          planner=planning, executor=executor)
        phases = value['lifecycle']['phases']
        self.assertEqual(value['status'], 'SUCCEEDED')
        self.assertEqual(phases['result_collection']['status'], 'FAILED')
        self.assertIn('Result file unavailable', phases['result_collection']['reason'])
        self.assertEqual(phases['verification']['status'], 'NOT_DECLARED')

    def test_expected_stdout_contract_marks_mismatch_and_records_verified_total_only_on_pass(self):
        def executor(argv, cwd, source, directory, timeout, limit):
            (directory/'stdout').write_bytes(b'answer')
            (directory/'stderr').write_bytes(b'')
            return dict(returncode=0, transport_error=None)
        expected = hashlib.sha256(b'answer').hexdigest()
        with tempfile.TemporaryDirectory() as directory:
            passed = l.run(catalog(), 'hash', Path(directory)/'runs', 'verified',
                           planner=planning, executor=executor, expected_stdout_sha256=expected)
            failed = l.run(catalog(), 'hash', Path(directory)/'runs', 'mismatch',
                           planner=planning, executor=executor, expected_stdout_sha256='0'*64)
        self.assertEqual(passed['status'], 'SUCCEEDED')
        self.assertEqual(passed['lifecycle']['phases']['verification']['status'], 'VERIFIED')
        self.assertEqual(passed['verified_timing']['expected_stdout_sha256'], expected)
        self.assertEqual(failed['status'], 'FAILED')
        self.assertTrue(failed['verification_failed'])
        self.assertEqual(failed['reason'], 'EXPECTED_STDOUT_SHA256_MISMATCH')
        self.assertEqual(failed['lifecycle']['phases']['verification']['status'], 'FAILED')
        self.assertNotIn('verified_timing', failed)

    def test_streaming_output_is_bounded(self):
        with tempfile.TemporaryDirectory() as directory:
            d = Path(directory)
            result = l.execute([sys.executable, '-c', "import os; os.write(1,b'x'*100000)"], d, None, d, 2, 1024)
            self.assertEqual(result['transport_error'], 'OUTPUT_LIMIT')
            self.assertLessEqual((d/'stdout').stat().st_size, 1024)

    def test_registration_cli_parses_options_after_program_name(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)/'catalog.json'; path.write_text(json.dumps(catalog()))
            with patch.object(l, 'pin', return_value='a'*64):
                result = l.main(['--catalog', str(path), 'register', 'new', '--node', 'dev-01', '--cwd', '/',
                                 '--source-ref', 'test', '--', '/usr/bin/true'])
            self.assertEqual(result, 0)
            self.assertEqual(json.loads(path.read_text())['programs']['new']['profiles']['dev-01']['argv'], ['/usr/bin/true'])

    def test_registration_records_storage_profile_and_disk_for_scratch_only(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)/'catalog.json'; path.write_text(json.dumps(catalog()))
            with patch.object(l, 'pin', return_value='a'*64):
                self.assertEqual(l.main(['--catalog', str(path), 'register', 'native', '--node', 'dev-01', '--cwd', '/',
                    '--memory', '1G', '--disk', '1G', '--storage-profile', 'hswm-native', '--source-ref', 'test', '--', '/usr/bin/true']), 0)
            item = json.loads(path.read_text())['programs']['native']
            self.assertEqual(item['max_disk_bytes'], l.GIB)
            self.assertEqual(item['profiles']['dev-01']['storage_profile'], 'hswm-native')
            self.assertNotEqual(l.main(['--catalog', str(path), 'register', 'bad', '--node', 'dtd', '--cwd', '/',
                '--storage-profile', 'hswm-native', '--source-ref', 'test', '--', '/usr/bin/true']), 0)

    def test_registration_records_bounded_scratch_tmpfs_only_for_the_local_owner(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)/'catalog.json'; path.write_text(json.dumps(catalog()))
            with patch.object(l, 'pin', return_value='a'*64):
                self.assertEqual(l.main(['--catalog', str(path), 'register', 'tmpfs', '--node', 'dev-01', '--cwd', '/',
                    '--memory', '1G', '--disk', '128M', '--scratch-tmpfs-bytes', '64M',
                    '--source-ref', 'test', '--', '/usr/bin/true']), 0)
            profile = json.loads(path.read_text())['programs']['tmpfs']['profiles']['dev-01']
            self.assertEqual(profile['scratch_tmpfs_bytes'], 64*1024**2)
            with patch.object(l, 'pin', return_value='a'*64):
                self.assertNotEqual(l.main(['--catalog', str(path), 'register', 'bad-tmpfs', '--node', 'dtd', '--cwd', '/',
                    '--scratch-tmpfs-bytes', '1M', '--source-ref', 'test', '--', '/usr/bin/true']), 0)
                self.assertNotEqual(l.main(['--catalog', str(path), 'register', 'too-large-tmpfs', '--node', 'dev-01', '--cwd', '/',
                    '--memory', '32M', '--scratch-tmpfs-bytes', '64M', '--source-ref', 'test', '--', '/usr/bin/true']), 0)

    def test_authenticated_endpoint_is_distinct_from_down(self):
        c = catalog()
        c['programs']['api'] = dict(kind='http', node='dev-01', url='http://127.0.0.1:1234/', source_ref='test')
        with patch.object(l.subprocess, 'run', return_value=subprocess.CompletedProcess([], 0, b'401', b'')):
            result = l.connect(c, 'api')
        self.assertEqual(result['status'], 'AUTH_REQUIRED')
        self.assertTrue(result['transport_ready']); self.assertFalse(result['execution_started'])

    def test_owner_admission_block_does_not_become_free_memory(self):
        with patch.object(l, 'query', return_value=json.dumps({'available': 0, 'resource_headroom': {'blockers': []}}).encode()):
            with self.assertRaisesRegex(ValueError, 'admission currently blocked'):
                l.observation(catalog()['nodes']['dev-01'])

    def test_busy_project_with_free_global_slots_is_not_launched(self):
        response = {'available': 3, 'resource_headroom': {'blockers': []},
                    'submission': {'can_attempt_admission': False, 'blockers': ['PROJECT_LANE_OCCUPIED']}}
        with patch.object(l, 'query', return_value=json.dumps(response).encode()):
            with self.assertRaisesRegex(ValueError, 'PROJECT_LANE_OCCUPIED'):
                l.observation(catalog()['nodes']['dev-01'])

    def test_cpu_refusal_preserves_ram_observation_and_owner_codes_in_plan(self):
        c = catalog(); c['programs']['hash']['profiles']['dev-01']['storage_profile'] = 'hswm-native'
        response = {'available': 4, 'observed_epoch': time.time(),
                    'resource_headroom': {'blockers': ['cpu-load'], 'load1': 31.0,
                                          'available_memory_bytes': 24*l.GIB,
                                          'limits': {'max_load1': 12, 'min_available_memory_bytes': 12*l.GIB}},
                    'submission': {'can_attempt_admission': False, 'blockers': ['cpu-load'], 'queued_behind': 'private-run-id'},
                    'ram_admission': {'available_memory_bytes': 24*l.GIB, 'reserve_bytes': 12*l.GIB,
                                      'committed_bytes': 0, 'maximum_request_bytes': 8*l.GIB, 'blockers': []}}
        def query(n, argv, timeout=25):
            self.assertEqual(argv, ['/bin/scratch', '--storage-profile', 'hswm-native', 'jobs',
                                    '--for-label', 'omc-cpu-denied', '--ram-bytes', str(l.GIB)])
            return json.dumps(response).encode()
        with patch.object(l, 'query', side_effect=query):
            result = l.plan(c, 'hash', memory=l.GIB, on='dev-01', probe=l.observation,
                            pinner=lambda *a: 'a'*64, admission_label='omc-cpu-denied')
        row = result['candidates'][0]
        self.assertEqual(result['status'], 'WAITING')
        self.assertIn('cpu-load', row['reason'])
        diagnostic = row['owner_admission']
        self.assertEqual(diagnostic['requested_ram_bytes'], l.GIB)
        self.assertEqual(diagnostic['cpu_memory_headroom']['load1'], 31.0)
        self.assertEqual(diagnostic['cpu_memory_headroom']['available_memory_bytes'], 24*l.GIB)
        self.assertEqual(diagnostic['ram_admission']['maximum_request_bytes'], 8*l.GIB)
        self.assertTrue(diagnostic['submission']['queued_behind'])
        self.assertNotIn('private-run-id', json.dumps(diagnostic))

    def test_state_budget_preserves_existing_output(self):
        with tempfile.TemporaryDirectory() as directory:
            p = Path(directory)/'run'; p.mkdir(); out = p/'stdout'; out.write_bytes(b'keep')
            with self.assertRaises(ValueError): l.state_capacity(Path(directory), 256*1024**2)
            self.assertEqual(out.read_bytes(), b'keep')

    def test_scratch_input_shim_delivers_the_pinned_snapshot_through_a_empty_supervisor_stdin(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            snapshot = root / 'input'; payload = b'{"run_id":"fixed","campaign":{}}'
            snapshot.write_bytes(payload)
            expected = hashlib.sha256(payload).hexdigest()
            target = root / 'read.py'
            target.write_text('import hashlib,sys\nprint(hashlib.sha256(sys.stdin.buffer.read()).hexdigest())\n')
            runner = root / 'scratch-runner.py'
            runner.write_text('#!/usr/bin/env python3\nimport subprocess,sys\nargs=sys.argv[sys.argv.index("--")+1:]\nraise SystemExit(subprocess.run(args, stdin=subprocess.DEVNULL).returncode)\n')
            runner.chmod(0o700)
            c = catalog()
            c['nodes']['dev-01']['runner'] = str(runner)
            c['programs']['hash']['profiles']['dev-01']['argv'] = [sys.executable, str(target)]
            profile = c['programs']['hash']['profiles']['dev-01']
            argv = l.command(c['nodes']['dev-01'], c['programs']['hash'], profile, 'scratch-input', l.GIB, snapshot, expected)
            self.assertIn(str(Path(l.ROOT / 'scripts' / 'scratch_input_exec.py')), argv)
            self.assertEqual(argv[argv.index('--sha256') + 1], expected)
            def ready(_catalog, _name, memory, on, _prefer):
                return {'status': 'READY', 'selected': 'dev-01', 'memory_bytes': memory,
                        'candidates': [{'node': 'dev-01', 'eligible': True, 'observation': probe(c['nodes']['dev-01'])}]}
            result = l.run(c, 'hash', root / 'runs', 'scratch-input', snapshot, on='dev-01', planner=ready)
            self.assertEqual(result['status'], 'SUCCEEDED')
            self.assertEqual((root / 'runs' / 'scratch-input' / 'stdout').read_text().strip(), expected)

    def test_scratch_input_shim_refuses_changed_snapshot_before_exec(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            snapshot, marker = root / 'input', root / 'executed'
            snapshot.write_bytes(b'changed')
            target = root / 'target.py'
            target.write_text('from pathlib import Path\nPath(' + repr(str(marker)) + ').write_text("ran")\n')
            shim = l.ROOT / 'scripts' / 'scratch_input_exec.py'
            value = subprocess.run([sys.executable, '-B', str(shim), '--input', str(snapshot), '--sha256', '0' * 64,
                                    '--', sys.executable, str(target)], stdin=subprocess.DEVNULL, capture_output=True, text=True)
            self.assertEqual(value.returncode, 2)
            self.assertIn('snapshot digest differs', value.stderr)
            self.assertFalse(marker.exists())

    def test_scratch_input_shim_exec_keeps_its_child_pid(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            snapshot = root / 'input'; snapshot.write_bytes(b'pinned')
            target = root / 'pid.py'; target.write_text('import os,sys\nsys.stdin.buffer.read()\nprint(os.getpid())\n')
            shim = l.ROOT / 'scripts' / 'scratch_input_exec.py'
            process = subprocess.Popen([sys.executable, '-B', str(shim), '--input', str(snapshot), '--sha256',
                                        hashlib.sha256(snapshot.read_bytes()).hexdigest(), '--', sys.executable, str(target)],
                                       stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            stdout, stderr = process.communicate(timeout=10)
            self.assertEqual((process.returncode, stderr), (0, ''))
            self.assertEqual(int(stdout.strip()), process.pid)


if __name__ == '__main__': unittest.main()
