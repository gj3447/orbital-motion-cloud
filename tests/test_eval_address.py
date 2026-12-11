import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from deploy import refresh_eval_address as repair


PVE_CONFIG = "name: inspect-eval-01\nnet0: virtio=02:00:00:00:00:01,bridge=vmbr0\n"
INTERFACE = {"hardware-address": "02:00:00:00:00:01", "ip-addresses": [
    {"ip-address-type": "ipv4", "ip-address": "10.1.2.3"}]}
OLD = b"Host other\n  HostName 10.1.2.4\nHost inspect-eval-01\r\n  HostName 10.1.2.4 # VM\r\n"
NEW = OLD.replace(b"10.1.2.4 # VM", b"10.1.2.3 # VM")


class EvaluationAddressTests(unittest.TestCase):
    def test_address_requires_a_unique_primary_guest_interface_and_ipv4(self):
        self.assertEqual(repair.guest_address(PVE_CONFIG, [INTERFACE]), "10.1.2.3")
        for config, nics in [(PVE_CONFIG.replace("inspect-eval-01", "other"), [INTERFACE]),
                             (PVE_CONFIG, []), (PVE_CONFIG, [INTERFACE, INTERFACE]),
                             (PVE_CONFIG, [{**INTERFACE, "ip-addresses": INTERFACE["ip-addresses"] * 2}])]:
            with self.subTest(config=config, nics=nics), self.assertRaises(ValueError):
                repair.guest_address(config, nics)

    def test_only_literal_target_stanza_changes(self):
        self.assertEqual(repair.replace_address(OLD, "10.1.2.4", "10.1.2.3"), NEW)
        for raw in (OLD + OLD, OLD.replace(b"Host inspect-eval-01", b"Host inspect-eval-01 shared"),
                    OLD.replace(b"10.1.2.4 # VM", b"10.1.2.5 # VM")):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                repair.replace_address(raw, "10.1.2.4", "10.1.2.3")

    def test_preview_publication_rollback_and_idempotence(self):
        alias = repair.ALIAS
        node = {"uid":"host:"+alias, "physical_host_uid":"host:proxmox", "ssh":[alias],
                "authority":"Dimension Walker", "adapter":"cluster-job", "sudo":True}
        with tempfile.TemporaryDirectory() as tmp:
            config = Path(tmp) / "config"
            config.write_bytes(OLD)
            config.chmod(0o600)
            def current():
                return "10.1.2.4" if config.read_bytes() == OLD else "10.1.2.3"
            def inventory(cmd, **kwargs):
                return PVE_CONFIG if "qm config 309 --current 1" in cmd else json.dumps([INTERFACE]).encode()
            with (patch.object(repair, "CONFIG", config),
                  patch.object(repair.launch, "load", return_value={"nodes":{alias:node}}),
                  patch.object(repair.launch, "validate", side_effect=lambda c: c),
                  patch.object(repair, "configured_address", side_effect=current),
                  patch.object(repair.subprocess, "check_output", side_effect=inventory),
                  patch.object(repair, "verify_endpoint") as verify):
                good = {"observed_at_epoch": 123}
                timeout = subprocess.CalledProcessError(255, "ssh", stderr="ssh: connect to host 10.1.2.4 port 22: Connection timed out")
                verify.side_effect = [good]
                self.assertEqual(repair.refresh(True)["status"], "CURRENT")
                self.assertEqual(config.read_bytes(), OLD)
                verify.side_effect = [subprocess.CalledProcessError(255, "ssh", stderr="Host key verification failed.")]
                with self.assertRaises(subprocess.CalledProcessError):
                    repair.refresh(True)
                verify.side_effect = [timeout, good]
                self.assertEqual(repair.refresh(False)["status"], "VERIFIED_ADDRESS_CHANGE")
                self.assertEqual(list(config.parent.iterdir()), [config])
                verify.side_effect = [timeout, good, ValueError("unverified default route")]
                with self.assertRaisesRegex(ValueError, "unverified default"):
                    repair.refresh(True)
                self.assertEqual(config.read_bytes(), OLD)
                verify.side_effect = [timeout, good, good, good]
                self.assertEqual(repair.refresh(True)["status"], "RESTORED")
                self.assertEqual(config.read_bytes(), NEW)
                before = config.stat().st_ino
                self.assertEqual(repair.refresh(True)["status"], "CURRENT")
                self.assertEqual(config.stat().st_ino, before)
