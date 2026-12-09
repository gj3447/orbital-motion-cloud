import copy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from deploy import install_cluster_runner as installer
from scripts import program_launch as launch


class RunnerRolloutImpactTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.runs = self.root / 'runs'
        nodes = {
            'wsl': {'uid': 'host:wsl', 'adapter': 'cluster-job', 'authority': 'Dimension Walker',
                    'config': '/owner/owner.json', 'runner': '/owner/runner.py',
                    'runner_sha256': 'a' * 64, 'policy_sha256': 'b' * 64},
            'eval': {'uid': 'host:eval', 'adapter': 'cluster-job', 'authority': 'Dimension Walker',
                     'runner': '/eval/runner.py', 'runner_sha256': 'c' * 64, 'policy_sha256': 'd' * 64},
        }
        profiles = {key: {'argv': ['/bin/python3', node['runner'], '--task', 'test']} for key, node in nodes.items()}
        self.catalog = {'authority': 'OWNER_LOCAL_CONFIGURATION', 'nodes': nodes, 'programs': {
            'shared-test': {'kind': 'batch', 'profiles': profiles},
            'eval-test': {'kind': 'batch', 'profiles': {'eval': copy.deepcopy(profiles['eval'])}},
        }}

    def run_record(self, key, program, status='WAITING', on=None, legacy=False):
        request = {'program': program, 'on': on,
                   'program_sha256': launch.digest(self.catalog['programs'][program]),
                   'catalog_sha256': launch.digest(self.catalog)}
        if not legacy:
            request.update(binding_schema='omc-launch-intent/2',
                           execution_binding_sha256=launch.execution_binding(self.catalog, program, on))
        record = {'schema': 'omc-program-run/1', 'run_id': key, 'status': status, 'request': request}
        return record

    def save(self, record):
        path = self.runs / record['run_id'] / 'run.json'
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps(record))

    def test_preserves_unrelated_requests_and_identifies_pinned_waiting(self):
        self.save(self.run_record('shared-explicit', 'shared-test', on='eval'))
        self.save(self.run_record('shared-auto', 'shared-test'))
        self.save(self.run_record('other-program', 'eval-test', on='eval'))
        self.save(self.run_record('done', 'shared-test', status='SUCCEEDED'))
        original = copy.deepcopy(self.catalog)
        result = installer.rollout_impact(self.catalog, 'wsl', self.runs)
        self.assertEqual(result['status'], 'PENDING_REQUESTS')
        self.assertEqual(result['affected_waiting'], ['shared-auto', 'shared-explicit'])
        self.assertEqual(result['already_mismatched'], [])
        self.assertEqual(self.catalog, original)

    def test_feedback_only_preserves_unrelated_pinned_route_but_runner_replacement_does_not(self):
        from scripts.rollout_impact import feedback_impact
        self.catalog['nodes']['wsl'].update(python='/bin/python3', python_sha256='1'*64, state_root='/owner')
        self.save(self.run_record('only-eval', 'shared-test', on='eval'))
        self.save(self.run_record('only-wsl', 'shared-test', on='wsl'))
        self.save(self.run_record('any-node', 'shared-test'))
        self.save(self.run_record('legacy', 'eval-test', on='eval', legacy=True))
        uncertain = self.run_record('unsettled', 'shared-test', status='START_INTENT', on='wsl')
        uncertain['execution_host_uid'] = 'host:wsl'
        self.save(uncertain)
        policy = feedback_impact(self.catalog, 'wsl', self.runs)
        self.assertEqual(policy['affected_waiting'], ['any-node', 'legacy', 'only-wsl'])
        self.assertEqual(policy['unsettled'], ['unsettled'])
        stage = feedback_impact(self.catalog, 'wsl', self.runs, fix_stage_capacity=True)
        self.assertIn('only-eval', stage['affected_waiting'])
        # Adding a profile to the requested feedback program changes that program on every node.
        self.catalog['programs']['hoh-feedback-browser'] = copy.deepcopy(self.catalog['programs']['eval-test'])
        self.save(self.run_record('changed-program', 'hoh-feedback-browser', on='eval'))
        self.assertIn('changed-program', feedback_impact(self.catalog, 'wsl', self.runs)['affected_waiting'])

    def test_interpreter_drift_reviews_shared_profiles_on_other_hosts(self):
        from scripts.rollout_impact import feedback_recovery_impact
        node = self.catalog['nodes']['wsl']
        node.update(python='/bin/python3', python_sha256='1'*64, state_root='/owner')
        self.catalog['programs']['shared-test']['profiles']['wsl']['executable_sha256'] = node['python_sha256']
        self.save(self.run_record('eval-shared', 'shared-test', on='eval'))
        self.save(self.run_record('eval-only', 'eval-test', on='eval'))
        self.save(self.run_record('wsl', 'shared-test', on='wsl'))
        original = copy.deepcopy(self.catalog)
        worker, planned = feedback_recovery_impact(self.catalog, 'wsl', self.runs, node['python_sha256'])
        with patch.object(launch, 'validate', side_effect=lambda c: c):
            interpreter, updated = feedback_recovery_impact(self.catalog, 'wsl', self.runs, '2'*64)
        self.assertEqual((worker, planned['affected_waiting']), ('FEEDBACK_WORKER_UPDATE', ['wsl']))
        self.assertEqual((interpreter, updated['affected_waiting']), ('INTERPRETER_RENEWAL', ['eval-shared', 'wsl']))
        self.assertEqual(self.catalog, original)

    def test_legacy_catalog_binding_and_prior_mismatch_are_distinct(self):
        self.save(self.run_record('legacy', 'eval-test', on='eval', legacy=True))
        stale = self.run_record('stale', 'shared-test')
        stale['request']['execution_binding_sha256'] = '0' * 64
        self.save(stale)
        result = installer.rollout_impact(self.catalog, 'wsl', self.runs)
        self.assertEqual(result['affected_waiting'], ['legacy'])
        self.assertEqual(result['already_mismatched'], ['stale'])

    def test_uncertain_owner_run_blocks_even_after_request_drift(self):
        unknown = self.run_record('uncertain', 'shared-test', status='START_INTENT', on='wsl')
        unknown.update(execution_host_uid='host:wsl')
        unknown['request']['execution_binding_sha256'] = '0' * 64
        self.save(unknown)
        result = installer.rollout_impact(self.catalog, 'wsl', self.runs)
        self.assertEqual(result['status'], 'PENDING_REQUESTS')
        self.assertEqual(result['unsettled'], ['uncertain'])

    def test_indirect_record_is_refused(self):
        self.runs.mkdir()
        (self.runs / 'redirected').symlink_to(self.root, target_is_directory=True)
        with self.assertRaisesRegex(ValueError, 'Indirect launch directory'):
            installer.rollout_impact(self.catalog, 'wsl', self.runs)

    def test_apply_refuses_before_contacting_owner(self):
        self.save(self.run_record('pending', 'shared-test'))
        path = self.root / 'catalog.json'
        path.write_text(json.dumps(self.catalog))
        with patch.object(launch, 'DEFAULT', path), patch.object(launch, 'validate', side_effect=lambda c: c), \
                patch.object(installer.cluster_owner, 'query') as query, \
                patch('sys.argv', ['installer', '--node', 'wsl', '--apply']):
            with self.assertRaisesRegex(ValueError, 'Local requests would be stranded'):
                installer.main()
        query.assert_not_called()

    def test_apply_rechecks_for_new_waiting_requests_under_catalog_lock(self):
        path = self.root / 'catalog.json'
        path.write_text(json.dumps(self.catalog))

        def observe_owner(_node):
            # A launch was saved after the installer's initial scan.
            self.save(self.run_record('late-pending', 'shared-test'))
            return {'active': 0}

        with patch.object(launch, 'DEFAULT', path), patch.object(launch, 'validate', side_effect=lambda c: c), \
                patch.object(installer, 'committed_revisions', return_value={'a' * 64}), \
                patch.object(installer.cluster_owner, 'query', side_effect=observe_owner), \
                patch.object(installer, 'owner_command') as command, \
                patch('sys.argv', ['installer', '--node', 'wsl', '--apply']):
            with self.assertRaisesRegex(ValueError, 'Pending local requests appeared before install'):
                installer.main()
        command.assert_not_called()
