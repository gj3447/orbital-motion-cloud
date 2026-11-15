import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from subprocess import CompletedProcess


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("installer", ROOT / "deploy/install_dgx_proposer.py")
installer = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(installer)


class InstallerInputTests(unittest.TestCase):
    def test_bundle_pins_exact_controller_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "scripts").mkdir()
            for name in installer.FILES:
                (root / "scripts" / name).write_text(name)
            data, hashes, digest = installer.bundle(root)
            self.assertEqual(set(data), set(installer.FILES))
            self.assertEqual(set(hashes), set(installer.FILES))
            self.assertEqual(len(digest), 64)
            self.assertEqual(
                digest,
                installer.sha256(installer.canonical({name: hashes[name] for name in installer.CODE_FILES}).encode()),
            )

    def test_registration_rejects_non_receiver_endpoint(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "graph").mkdir()
            (root / "graph/resource-policy.json").write_text(json.dumps({"remote_omc_proposal": {"host_uid": "host:dgx", "service": {}}}))
            with self.assertRaises(ValueError):
                installer.registration(root)

    def test_live_owner_requires_both_services_to_match(self):
        owner = "/tmp/METAHUMOTONIC_DASHBOARD"
        for stdout, returncode in ((owner + "\n/tmp/other-owner\n", 0),
                                   (owner + "\n", 0), (owner + "\n" + owner + "\n", 1)):
            with self.subTest(stdout=stdout, returncode=returncode):
                with patch.object(installer.subprocess, "run", return_value=CompletedProcess([], returncode, stdout=stdout)):
                    with self.assertRaises(ValueError):
                        installer.live_owner_check(owner)
        with patch.object(installer.subprocess, "run", return_value=CompletedProcess([], 0, stdout=owner + "\n" + owner + "\n")):
            installer.live_owner_check(owner)

    def test_source_transport_is_retired_before_any_remote_call(self):
        with patch.object(installer.subprocess, 'run') as run:
            with self.assertRaisesRegex(ValueError, 'SOURCE_TRANSFER_DISABLED'):
                installer.transport_command(Path('/unused'))
            run.assert_not_called()



if __name__ == "__main__":
    unittest.main()
