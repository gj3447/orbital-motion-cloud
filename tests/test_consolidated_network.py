import importlib.util
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest import mock

spec = importlib.util.spec_from_file_location(
    'consolidated_network', Path(__file__).resolve().parents[1]/'deploy/consolidated_network.py')
network = importlib.util.module_from_spec(spec)
spec.loader.exec_module(network)


class Persist(unittest.TestCase):
    def run_with(self, status, addresses, root):
        calls = []
        def fake(args, **kwargs):
            calls.append(args)
            if args[1] == '--json=short':
                return subprocess.CompletedProcess(args, 0 if status else 1, json.dumps(status or {}), '')
            return subprocess.CompletedProcess(args, 0, '', '')
        with mock.patch.object(network.subprocess, 'run', fake):
            changed = network.persist(addresses, Path(root))
        return changed, calls

    def test_addresses_become_a_networkd_dropin_and_reload_only_on_change(self):
        with tempfile.TemporaryDirectory() as root:
            status = {'NetworkFile': '/run/systemd/network/10-netplan-eth0.network'}
            changed, calls = self.run_with(status, ['192.168.0.19', '192.168.0.31'], root)
            self.assertTrue(changed)
            self.assertIn(['networkctl', 'reload'], calls)
            body = (Path(root)/'10-netplan-eth0.network.d/50-omc-consolidated.conf').read_text()
            self.assertEqual(body.count('[Address]'), 2)
            self.assertIn('Address=192.168.0.31/24', body)
            changed, calls = self.run_with(status, ['192.168.0.19', '192.168.0.31'], root)
            self.assertFalse(changed)
            self.assertNotIn(['networkctl', 'reload'], calls)

    def test_host_without_networkd_is_left_alone(self):
        with tempfile.TemporaryDirectory() as root:
            self.assertEqual(self.run_with(None, ['192.168.0.19'], root)[0], False)
            self.assertEqual(list(Path(root).iterdir()), [])


if __name__ == '__main__':
    unittest.main()
