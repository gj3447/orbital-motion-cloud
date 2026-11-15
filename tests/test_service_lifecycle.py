"""Regression checks for services stopping after the original demonstration lifetime."""
import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from deploy import configure_agent_stack as agents
from deploy import configure_ops_stack as ops


class ServiceLifecycle(unittest.TestCase):
    def test_monitoring_persists_without_turning_controller_into_an_endless_loop(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(os.path.relpath(tmp))
            calls = []

            def run(argv, **kwargs):
                calls.append(argv)
                return subprocess.CompletedProcess(argv, 0, stdout='tmpfs\n', stderr='')

            install = root / 'install.json'
            install.write_text(json.dumps({'tools': {n: {} for n in
                               ('prometheus', 'node-exporter', 'blackbox-exporter', 'haproxy')}}))
            base = ['--install-state', str(install), '--data-dir', str(root / 'runtime'), '--volatile-data']
            with patch.object(ops, 'ROOT', root), patch.object(Path, 'home', return_value=root), \
                 patch.object(ops, 'native_command', return_value=([sys.executable, '-V'], {})), \
                 patch.object(ops.subprocess, 'run', side_effect=run), contextlib.redirect_stdout(io.StringIO()):
                ops.main(base + ['--service-mode', 'persistent'])
                units = root / '.config/systemd/user'
                for name in ('metrics', 'node', 'blackbox', 'prometheus', 'haproxy'):
                    text = (units / f'omc-ops-{name}.service').read_text()
                    for expected in ('RuntimeMaxSec=infinity\n', 'Restart=on-failure\n', 'StartLimitBurst=3\n',
                                     'MemoryMax=', 'CPUQuota=25%\n', 'TasksMax=96\n', 'WantedBy=default.target\n'):
                        self.assertIn(expected, text)
                controller = (units / 'omc-ops-controller.service').read_text()
                self.assertIn('RuntimeMaxSec=1h\n', controller)
                self.assertIn('Restart=no\n', controller)
                self.assertNotIn('[Install]', controller)
                self.assertIn('ExecCondition=', controller)
                self.assertIn('"controller-ready"', controller)
                state = json.loads((root / '.local/ops/stack.json').read_text())
                self.assertEqual(state['controller_readiness']['status'], 'NOT_CONFIGURED')
                self.assertIn('http://127.0.0.1:19090/-/ready', (root / '.local/ops/prometheus.yml').read_text())
                enable = next(c for c in calls if c[:3] == ['systemctl', '--user', 'enable'])
                self.assertNotIn('omc-ops-controller.service', enable)
                self.assertIn('ExecStartPre=/usr/bin/mkdir -p ', (units / 'omc-ops-prometheus.service').read_text())
                # A later ordinary reconfiguration must not restore the original outage.
                ops.main(base)
                self.assertIn('RuntimeMaxSec=infinity\n', (units / 'omc-ops-node.service').read_text())
                ops.main(base + ['--service-mode', 'bounded'])
                self.assertIn('RuntimeMaxSec=24h\n', (units / 'omc-ops-node.service').read_text())
                self.assertTrue(any(c[:3] == ['systemctl', '--user', 'disable'] for c in calls))

    def test_agent_servers_preserve_opt_in_and_existing_resource_limits(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            install = {'python': sys.executable, 'artifact_root': str(root / 'artifact')}
            with patch.object(agents, 'ROOT', root), patch.object(Path, 'home', return_value=root), \
                 patch.object(agents, 'runtime', return_value=install), patch.object(agents.subprocess, 'run'), \
                 contextlib.redirect_stdout(io.StringIO()):
                def configure(*args):
                    with patch.object(sys, 'argv', ['configure_agent_stack.py', *args]):
                        agents.main()
                configure('--service-mode', 'persistent')
                configure()
                units = root / '.config/systemd/user'
                for role in ('observer', 'reviewer'):
                    text = (units / f'omc-agent-{role}.service').read_text()
                    for expected in ('RuntimeMaxSec=infinity\n', 'Restart=on-failure\n', 'StartLimitBurst=3\n',
                                     'MemoryMax=384M\n', 'MemorySwapMax=0\n', 'CPUQuota=50%\n', 'TasksMax=64\n'):
                        self.assertIn(expected, text)
                configure('--service-mode', 'bounded')
                self.assertIn('RuntimeMaxSec=3600\n', (units / 'omc-agent-observer.service').read_text())
                self.assertFalse(json.loads((root / '.local/agents/stack.json').read_text())['login_enabled'])


if __name__ == '__main__':
    unittest.main()
