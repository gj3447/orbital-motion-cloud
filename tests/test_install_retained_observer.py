import base64
import json
from pathlib import Path
import tempfile
import unittest
import subprocess
import sys
from unittest.mock import patch

from deploy.install_retained_observer import publish, publication_command
from scripts import cluster_owner, program_launch as launch


class ObserverPublicationTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        (self.root / 'runtime').mkdir()
        self.runner = self.root / 'runtime/owner.py'
        self.runner.write_bytes(b'# old pinned execution owner\n')
        self.config = self.root / 'owner.json'
        self.config.write_text(json.dumps({'enabled': True, 'authority': 'Dimension Walker',
                              'host_uid': 'host:windows-metahumo-wsl', 'runner': str(self.runner),
                              'root': str(self.root), 'python_sha256': 'a'*64}))
        source = b'print("measurement fixture")\n'
        self.guard = {'host_uid': 'host:windows-metahumo-wsl', 'runner_sha256': launch.sha(self.runner.read_bytes()),
                      'policy_sha256': launch.sha(self.config.read_bytes()), 'python_sha256': 'a'*64}
        self.request = {**self.guard, 'config': str(self.config), 'observer_sha256': launch.sha(source),
                        'content': base64.b64encode(source).decode()}
        self.pin = {'schema': 'omc-retained-observer/1', **self.guard,
                    'observer_sha256': self.request['observer_sha256']}
        self.node = {**self.guard, 'uid': self.guard['host_uid'], 'adapter': 'cluster-job',
                     'authority': 'Dimension Walker', 'runner': str(self.runner),
                     'state_root': str(self.root), 'wsl_distribution': 'test'}

    def test_duplicate_enrollment_preserves_policy_and_existing_requests(self):
        # The coordinator retains the same program and node records throughout enrollment.
        c = {'authority':'OWNER_LOCAL_CONFIGURATION', 'programs':{'check':{'profiles':{'wsl':{}}}},
             'nodes':{'wsl':self.node}}
        before = launch.execution_binding(c, 'check', 'wsl')
        first = publish(self.request)
        self.assertEqual(first, publish(self.request))
        self.assertEqual(first['path'], cluster_owner.observer_path(self.node, self.pin))
        self.assertEqual(launch.sha(self.config.read_bytes()), self.guard['policy_sha256'])
        self.assertEqual(launch.sha(self.runner.read_bytes()), self.guard['runner_sha256'])
        self.assertEqual(launch.execution_binding(c, 'check', 'wsl'), before)

    def test_policy_drift_and_changed_immutable_target_refuse_publication(self):
        first = publish(self.request)
        target = Path(first['path'])
        target.write_bytes(b'foreign')
        with self.assertRaisesRegex(ValueError, 'Immutable observer changed'):
            publish(self.request)
        self.assertEqual(target.read_bytes(), b'foreign')
        self.config.write_bytes(self.config.read_bytes() + b'\n')
        with self.assertRaisesRegex(ValueError, 'Policy changed'):
            publish(self.request)

    def test_publication_transport_binds_source_and_fits_windows_command(self):
        node = {**self.node, 'python':'/usr/bin/python3', 'ssh':['fixture']}
        command, program = publication_command(node)
        self.assertLess(len(command[-1]), 8191)
        with patch('deploy.install_retained_observer.owner_command',
                   side_effect=lambda _, source: [sys.executable, '-c', source]):
            local, _ = publication_command(node)
        for source, expected in [(program + '# modified', False), (program, True)]:
            result = subprocess.run(local, input=json.dumps({'publisher':source,'request':self.request}),
                                    capture_output=True, text=True, timeout=5)
            self.assertEqual(result.returncode == 0, expected)
            self.assertEqual((self.root / 'runtime' / ('retained-observer-' + self.pin['observer_sha256'])).exists(), expected)

    def test_observer_registration_only_routes_measurement_for_the_exact_owner(self):
        reg = self.root / 'observer.json'
        reg.write_text(json.dumps(self.pin))
        receipt = {**self.guard, 'schema':'omc-retained-refresh/1', 'source':'OWNER_SCAN',
                   'observer_sha256':self.pin['observer_sha256'], 'status':'REFRESHED', 'retained_bytes':21}
        with patch.object(cluster_owner, 'query', side_effect=[self.guard, receipt]) as query:
            self.assertEqual(cluster_owner.refresh_retained(self.node, registration=reg), receipt)
            args, kw = query.call_args
            self.assertEqual(args[1], 'refresh-retained')
            self.assertEqual(args[0]['runner'], cluster_owner.observer_path(self.node, self.pin))
            self.assertEqual(kw['guard'], {**self.guard, 'observer_sha256': self.pin['observer_sha256']})
        with patch.object(cluster_owner, 'query', return_value=self.guard) as query:
            with self.assertRaisesRegex(ValueError, 'differs from execution owner'):
                cluster_owner.refresh_retained({**self.node, 'policy_sha256':'b'*64}, registration=reg)
            self.assertEqual(query.call_count, 1)

    def test_census_checks_idle_and_reconciles_without_resubmitting(self):
        reg = cluster_owner.census_registration(self.root, 'wsl')
        self.assertNotEqual(reg, cluster_owner.observer_registration(self.root, 'wsl'))
        reg.write_text(json.dumps(self.pin))
        key = 'wsl-retained-bootstrap-20261129'
        calls = []
        def reply(node, action='status', **kw):
            calls.append(action)
            if action == 'status':
                return {**self.guard, 'active': 0}
            self.assertEqual(node['runner'], cluster_owner.observer_path(self.node, self.pin))
            self.assertEqual((kw['approval']['max_seconds'], kw['approval']['max_entries']), (60, 1000000))
            return {**kw['guard'], 'schema':'omc-retained-census/1','approval':kw['approval'],
                    'status':'COMPLETE','retained_bytes':12345,'entries_scanned':99,'observed_at_epoch':1234}
        with patch.object(cluster_owner, 'query', side_effect=reply):
            first = cluster_owner.retained_census(self.node, reg, key)
            self.assertEqual(first, cluster_owner.retained_census(self.node, reg, key, show=True))
            self.assertEqual(calls, ['status','census-retained','show-retained-census'])
            with self.assertRaisesRegex(ValueError, 'Unknown one-time'):
                cluster_owner.retained_census(self.node, reg, 'different-run')
        with patch.object(cluster_owner, 'query', return_value={**self.guard, 'active':1}) as query:
            with self.assertRaisesRegex(ValueError, 'must be idle'):
                cluster_owner.retained_census(self.node, reg, key)
            query.assert_called_once_with(self.node)
