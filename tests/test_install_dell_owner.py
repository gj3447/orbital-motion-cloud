import importlib.util
import io
from contextlib import redirect_stdout
import json
from pathlib import Path
import tempfile
import unittest
import os
import subprocess
import uuid
from unittest.mock import patch
from subprocess import CompletedProcess

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("dell_installer", ROOT / "deploy/install_dell_owner.py")
installer = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(installer)


class DellOwnerInstallerTests(unittest.TestCase):
    def test_bundle_has_only_dell_controller_dependencies_and_digest(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); (root / "scripts").mkdir()
            for name in installer.FILES:
                (root / "scripts" / name).write_text(name)
            data, hashes, digest = installer.bundle(root)
        self.assertEqual(set(data), set(installer.FILES))
        self.assertIn("resource_remote_controller.py", data)
        self.assertIn("resource_remote_proposal.py", data)
        self.assertEqual(installer.INSTALL_ORDER[-1], "resource_remote_dell_controller.py")
        self.assertEqual(digest, installer.sha256(installer.canonical({n: hashes[n] for n in installer.CODE_FILES}).encode()))

    def test_registration_requires_fixed_policy_and_alias(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); (root / "graph").mkdir()
            limits = {"memory_max_bytes": 1 << 30, "memory_high_bytes": 768 << 20, "memory_swap_max_bytes": 0, "cpu_quota_percent": 100, "tasks_max": 16, "runtime_max_seconds": 30}
            policy = {"remote_dell_gpu": {"host_uid": installer.HOST_UID, "profile_uid": "resource:profile:delltower-fixed-buffer-v1", "uuid": "GPU-e54c7484-3b1a-371e-e788-58d818401825", "physical_margin_bytes": 2 << 30, "limits": limits}}
            (root / "graph/resource-policy.json").write_text(json.dumps(policy))
            (root / "graph/hosts.json").write_text(json.dumps({"hosts": [{"uid": installer.HOST_UID, "probe": installer.HOST_ALIAS}]}))
            self.assertEqual(installer.registration(root)["template"], installer.TEMPLATE)
            policy["remote_dell_gpu"]["uuid"] = "GPU-not-fixed"
            (root / "graph/resource-policy.json").write_text(json.dumps(policy))
            with self.assertRaises(ValueError): installer.registration(root)

    def test_admin_guidance_is_data_only(self):
        guide = installer.admin_guidance()
        self.assertEqual(guide["sudoers_line"], installer.SUDOERS_LINE)
        self.assertNotIn("admin_command", guide)
        self.assertIn("--configure-cgroup-readlink", guide["action"])

    def test_configure_script_is_fixed_bounded_docker_only(self):
        source = installer.REMOTE_CONFIGURE_CGROUP
        for value in ("--pull=never", "--network=none", "--read-only", "--cap-drop=ALL", "no-new-privileges", "--user=0:0", "--memory=64m", "--pids-limit=32", "visudo", "sudo", 'ln "$marker"'):
            self.assertIn(value, source)
        self.assertNotIn("--privileged", source)
        self.assertNotIn("--pid=host", source)

    def test_inspect_is_bounded_read_only_and_checks_visudo_syntax(self):
        self.assertIn('meta("/usr/bin/readlink")', installer.REMOTE_INSPECT)
        self.assertIn('["/usr/bin/readlink","/proc/1/ns/cgroup"]', installer.REMOTE_INSPECT)
        self.assertIn('["sudo","-n","/usr/bin/readlink","/proc/1/ns/cgroup"]', installer.REMOTE_INSPECT)
        self.assertIn('[visudo,"-c","-f","-"]', installer.REMOTE_INSPECT)
        self.assertNotIn("chmod", installer.REMOTE_INSPECT)
        self.assertNotIn("tee", installer.REMOTE_INSPECT)

    def test_remote_install_rejects_tampered_names_before_creating_remote_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            escape = "escape-" + uuid.uuid4().hex
            payload = {"template": installer.TEMPLATE, "files": {"../" + escape: ""},
                       "hashes": {"../" + escape: ""}, "code_files": ["../" + escape],
                       "install_order": ["../" + escape], "bundle_sha256": "0" * 64}
            env = dict(os.environ, HOME=tmp)
            result = subprocess.run(["python3", "-c", installer.REMOTE_INSTALL], input=json.dumps(payload),
                                    text=True, capture_output=True, env=env, timeout=10)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("immutable Dell bundle contract mismatch", result.stderr)
            self.assertFalse((Path(tmp) / ".cache").exists())
            self.assertFalse((Path(tmp).parent / escape).exists())

    def test_install_program_verifies_capability_and_does_not_change_services(self):
        self.assertIn('resource_remote_dell_controller.py', installer.REMOTE_INSTALL)
        self.assertIn('caps.get("code_sha256")!=payload["bundle_sha256"]', installer.REMOTE_INSTALL)
        self.assertIn('caps.get("templates")!=[payload["template"]]', installer.REMOTE_INSTALL)
        self.assertNotIn("systemctl", installer.REMOTE_INSTALL)
        self.assertNotIn("enable", installer.REMOTE_INSTALL)

    def test_legacy_source_transport_and_installer_are_disabled(self):
        with patch.object(installer.subprocess, 'run') as run:
            for action in (lambda: installer.fleet_command(Path('/unused'), installer.REMOTE_INSPECT),
                           lambda: installer.install(Path('/unused'), Path('/unused/receipt'))):
                with self.assertRaisesRegex(ValueError, 'SOURCE_TRANSFER_DISABLED'):
                    action()
            run.assert_not_called()

    def test_live_owner_requires_both_existing_broker_services(self):
        owner = "/tmp/METAHUMOTONIC_DASHBOARD"
        with patch.object(installer.subprocess, "run", return_value=CompletedProcess([], 0, stdout=owner + "\n" + owner + "\n")):
            installer.live_owner_check(owner)
        with patch.object(installer.subprocess, "run", return_value=CompletedProcess([], 0, stdout=owner + "\n")):
            with self.assertRaises(ValueError): installer.live_owner_check(owner)


if __name__ == "__main__":
    unittest.main()

class RemoteConfigureFlowTests(unittest.TestCase):
    payload = {"sudoers_line": installer.SUDOERS_LINE, "sudoers_path": installer.SUDOERS_PATH,
               "admin_image": installer.ADMIN_IMAGE}

    @staticmethod
    def completed(argv, code=0, out="", err=""):
        return CompletedProcess(argv, code, stdout=out, stderr=err)

    def run_script(self, responder):
        namespace = {"__name__": "__remote_test__"}; output = io.StringIO()
        with patch("sys.stdin") as stdin, patch("subprocess.run", side_effect=responder), redirect_stdout(output):
            stdin.buffer.read.return_value = json.dumps(self.payload).encode()
            exec(installer.REMOTE_CONFIGURE_CGROUP, namespace)
        return output.getvalue()

    def _common(self, calls, create="CREATED:123:456\n", cleanup_code=0):
        def responder(argv, **kwargs):
            calls.append(argv)
            if argv[:3] == ["visudo", "-c", "-f"]: return self.completed(argv)
            if argv[:3] == ["docker", "image", "inspect"]: return self.completed(argv, out=installer.ADMIN_IMAGE + "\n")
            if argv[:2] == ["docker", "run"]:
                script = argv[-1]
                if "# phase:create" in script: return self.completed(argv, out=create)
                if "# phase:rollback" in script: return self.completed(argv, out="ROLLED_BACK\n")
                return self.completed(argv)
            if argv[:3] == ["sudo", "-n", "/usr/bin/readlink"]: return self.completed(argv, out="cgroup:[42]\n")
            if argv == ["/usr/bin/readlink", "/proc/self/ns/cgroup"]: return self.completed(argv, out="cgroup:[42]\n")
            if argv[:3] == ["docker", "rm", "-f"]: return self.completed(argv, cleanup_code, err="cleanup failed" if cleanup_code else "")
            self.fail(str(argv))
        return responder

    def test_success_uses_phase_containers_readback_and_pid1_self_match(self):
        calls = []; result = json.loads(self.run_script(self._common(calls)))
        self.assertEqual(result["status"], "CONFIGURED")
        phases = [call[-1] for call in calls if call[:2] == ["docker", "run"]]
        self.assertTrue(any("# phase:create" in item for item in phases))
        self.assertTrue(any("# phase:verify" in item for item in phases))
        self.assertTrue(any("# phase:finalize" in item for item in phases))
        names = [call[3] for call in calls if call[:2] == ["docker", "run"]]
        self.assertEqual(len(names), len(set(names)))
        self.assertEqual(sum(call[:3] == ["docker", "rm", "-f"] for call in calls), len(names))

    def test_exact_existing_file_reuses_without_rollback(self):
        calls = []; result = json.loads(self.run_script(self._common(calls, create="EXISTING\n")))
        self.assertTrue(result["already_present"])
        self.assertFalse(any("# phase:rollback" in call[-1] for call in calls if call[:2] == ["docker", "run"]))

    def test_timeout_rolls_back_only_after_create_container_cleanup(self):
        calls = []; base = self._common(calls)
        def responder(argv, **kwargs):
            if argv[:2] == ["docker", "run"] and "# phase:create" in argv[-1]:
                calls.append(argv); raise subprocess.TimeoutExpired(argv, 20)
            return base(argv, **kwargs)
        with self.assertRaisesRegex(RuntimeError, "owned file rolled back"):
            self.run_script(responder)
        cleanup = next(i for i, call in enumerate(calls) if call[:3] == ["docker", "rm", "-f"])
        rollback = next(i for i, call in enumerate(calls) if call[:2] == ["docker", "run"] and "# phase:rollback" in call[-1])
        self.assertLess(cleanup, rollback)

    def test_cleanup_failure_is_unresolved_and_does_not_attempt_rollback(self):
        calls = []
        with self.assertRaisesRegex(RuntimeError, "UNRESOLVED container cleanup"):
            self.run_script(self._common(calls, cleanup_code=1))
        self.assertFalse(any("# phase:rollback" in call[-1] for call in calls if call[:2] == ["docker", "run"]))
