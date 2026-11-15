import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import fleet_memory  # noqa: E402

GIB = 1024 ** 3
SAMPLE = "\n".join([
    f"fs / {930 * GIB} {915 * GIB} {15 * GIB}",
    f"fs /data {3600 * GIB} {2900 * GIB} {700 * GIB}",
    f"fs /boot/efi {400 * 1024 ** 2} {80 * 1024 ** 2} {320 * 1024 ** 2}",
    f"mem {128 * GIB} {6 * GIB}",
    f"swap {8 * GIB} {8 * GIB}",
    "thin pve/data 88.20 3.65",
    "guard active",
    "garbage line",
])


class FleetMemoryTest(unittest.TestCase):
    def test_gateway_resolves_target_alias_without_sending_source(self):
        import shlex
        from subprocess import CompletedProcess
        with patch.object(fleet_memory.subprocess, 'run', return_value=CompletedProcess([], 0, 'Mem: 100 80 20 0 0 20\n', '')) as run:
            value = fleet_memory.observe({'name': 'DGX office', 'ssh': 'dgx-office', 'ssh_via': 'delltower'}, 10)
        self.assertTrue(value['reachable'])
        for call in run.call_args_list:
            outer = call.args[0]; inner = shlex.split(outer[-1])
            self.assertEqual(outer[-2], 'delltower')
            self.assertEqual(inner[-2], 'dgx-office')
            self.assertIn(shlex.split(inner[-1])[0], {'df', 'free', 'lvs', 'systemctl'})
            self.assertEqual(call.kwargs['input'], '')

    def test_other_remote_hosts_receive_utility_arguments_and_no_source(self):
        from subprocess import CompletedProcess
        with patch.object(fleet_memory.subprocess, 'run', return_value=CompletedProcess([], 0, 'Mem: 100 80 20 0 0 20\n', '')) as run:
            result = fleet_memory.observe({'name': 'Jetson', 'ssh': 'jetson-table'}, 10)
        self.assertEqual(result['transport'], 'INSTALLED_NATIVE_UTILITIES')
        for call in run.call_args_list:
            self.assertEqual(call.kwargs['input'], '')
            self.assertNotIn('sh -s', call.args[0][-1]); self.assertNotIn('python', call.args[0][-1])

    def test_mh_refusal_never_falls_back_to_source(self):
        with patch.object(fleet_memory.metahumo_native, 'call', side_effect=ValueError('revoked')) as native, patch.object(fleet_memory.subprocess, 'run') as shell:
            value = fleet_memory.observe({'name': 'DGX', 'ssh': 'dgx'}, 10)
        self.assertFalse(value['reachable']); self.assertIn('revoked', value['error'])
        native.assert_called_once_with('dgx', 'observe', {}, timeout=10); shell.assert_not_called()

    def test_mh_native_memory_preserves_unobserved_fields(self):
        value = {'schema': 'fleet-probe-unix/2', 'boot_id': 'boot', 'machine': {
            'scope': 'OS_VISIBLE_NOT_VERIFIED_MACHINE', 'memory': {'total_bytes': 100 * GIB, 'available_bytes': 4 * GIB},
            'swap': {'total_bytes': GIB, 'available_bytes': 0}}, 'filesystems': [
            {'mount_path': '/', 'total_bytes': 100 * GIB, 'used_bytes': 96 * GIB, 'available_bytes': 4 * GIB}]}
        with patch.object(fleet_memory.metahumo_native, 'call', return_value=value), patch.object(fleet_memory.subprocess, 'run') as shell:
            result = fleet_memory.observe({'name': 'Dell', 'ssh': 'delltower'}, 10)
        self.assertTrue(result['reachable']); self.assertEqual(result['memory']['avail_pct'], 4.0)
        self.assertEqual(result['scratch_guard'], 'UNOBSERVED'); self.assertEqual(len(result['alerts']), 2)
        shell.assert_not_called()

    def test_parse_and_assess(self):
        obs = fleet_memory.parse(SAMPLE)
        self.assertEqual([f["mount"] for f in obs["filesystems"]], ["/", "/data"])
        self.assertEqual(obs["scratch_guard"], "active")
        alerts = {(a["kind"], a["target"]): a["level"] for a in fleet_memory.assess(obs)}
        self.assertEqual(alerts, {("filesystem", "/"): "critical", ("thin_pool", "pve/data"): "warning",
                                  ("memory", "ram"): "warning"})

    def test_collect_local_host_writes_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            hosts = Path(tmp) / "hosts.json"
            hosts.write_text(json.dumps({"hosts": [{"name": "local", "ssh": None}]}))
            state = Path(tmp) / "state" / "fleet.json"
            code = fleet_memory.main(["collect", "--hosts", str(hosts), "--state", str(state)])
            report = json.loads(state.read_text())
            self.assertIn(code, (0, 3))
            self.assertTrue(report["hosts"][0]["reachable"])
            self.assertTrue(report["hosts"][0]["filesystems"])
            self.assertEqual(fleet_memory.main(["show", "--state", str(state)]), 0)


if __name__ == "__main__":
    unittest.main()
