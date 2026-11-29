import copy
from contextlib import redirect_stderr
import io
import importlib.util
import json
from pathlib import Path
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch

from scripts import program_launch
from scripts import comparison_routes


SCRIPT = Path(__file__).parents[1] / "deploy" / "create_proxmox_parent_catalog.py"
SPEC = importlib.util.spec_from_file_location("proxmox_parent_catalog", SCRIPT)
candidate = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(candidate)


class ProxmoxParentCatalogTests(unittest.TestCase):
    def catalog(self):
        return {
            "schema": "omc-program-catalog/1", "authority": "OWNER_LOCAL_CONFIGURATION",
            "source_refs": ["fixture"],
            "nodes": {
                "dev-01": {"uid": "host:dev-01", "adapter": "scratch", "authority": "Dimension Walker",
                           "runner": "/usr/bin/proxmox-scratch", "reserve_bytes": 1024**3,
                           "max_job_bytes": 8 * 1024**3, "source_ref": "fixture"},
                "inspect-eval-01": {"uid": "host:inspect-eval-01", "adapter": "cluster-job", "authority": "Dimension Walker",
                                    "ssh": ["eval"], "python": "/usr/bin/python3", "runner": "/usr/local/bin/owner",
                                    "config": "/etc/owner.json", "state_root": "/var/lib/owner", "reserve_bytes": 4 * 1024**3,
                                    "max_job_bytes": 8 * 1024**3, "source_ref": "fixture", "python_sha256": "a" * 64,
                                    "runner_sha256": "b" * 64, "policy_sha256": "c" * 64,
                                    "source_scope": "DW_PRIVATE", "physical_host_uid": "host:proxmox"},
            },
            "programs": {"hoh-feedback-browser": {"kind": "batch", "memory_bytes": 3 * 1024**3,
                         "timeout_seconds": 1200, "max_output_bytes": 1024, "max_disk_bytes": 2 * 1024**3,
                         "stdin": "workload-data", "source_ref": "fixture", "profiles": {
                             "dev-01": {"argv": ["/usr/bin/python3"], "cwd": "/work", "executable_sha256": "d" * 64},
                             "inspect-eval-01": {"argv": ["/usr/bin/python3"], "cwd": "/work", "executable_sha256": "e" * 64}}}},
        }

    def inventory(self, *, shared=True):
        parent = "metahumo" if shared else "other"
        return [{"id": "lxc/307", "type": "lxc", "vmid": 307, "name": "dev-01", "node": "metahumo", "status": "running"},
                {"id": "qemu/309", "type": "qemu", "vmid": 309, "name": "inspect-eval-01", "node": parent, "status": "running"}]

    def test_same_proxmox_parent_reuses_existing_physical_identity(self):
        source = self.catalog()
        output, mapping = candidate.candidate_catalog(source, self.inventory())
        self.assertNotIn("physical_host_uid", source["nodes"]["dev-01"])
        self.assertEqual(output["nodes"]["dev-01"]["physical_host_uid"], "host:proxmox")
        self.assertEqual(mapping["proxmox_parent"], "metahumo")
        program_launch.validate(output)

    def test_mismatched_parent_or_guest_identity_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "do not share"):
            candidate.candidate_catalog(self.catalog(), self.inventory(shared=False))
        bad = self.inventory()
        bad[0]["id"] = "qemu/307"
        with self.assertRaisesRegex(ValueError, "missing or ambiguous"):
            candidate.candidate_catalog(self.catalog(), bad)
        bad = self.inventory()
        bad[1]["status"] = "stopped"
        with self.assertRaisesRegex(ValueError, "not running"):
            candidate.candidate_catalog(self.catalog(), bad)

    def test_each_guest_identity_field_is_unique_and_consistent(self):
        for field in ("id", "vmid", "name"):
            with self.subTest(field=field):
                bad = copy.deepcopy(self.inventory())
                duplicate = {"id": "lxc/999", "type": "lxc", "vmid": 999,
                             "name": "other", "node": "metahumo", "status": "running"}
                duplicate[field] = bad[0][field]
                bad.append(duplicate)
                with self.assertRaisesRegex(ValueError, field + " is missing or ambiguous"):
                    candidate.candidate_catalog(self.catalog(), bad)
        bad_catalog = self.catalog()
        bad_catalog["nodes"]["inspect-eval-01"]["physical_host_uid"] = "host:other"
        with self.assertRaisesRegex(ValueError, "Invalid evaluation"):
            candidate.candidate_catalog(bad_catalog, self.inventory())

    def test_existing_candidate_is_content_addressed_and_source_catalog_is_unchanged(self):
        value = self.catalog()
        candidate_catalog, _ = candidate.candidate_catalog(value, self.inventory())
        verified_again, _ = candidate.candidate_catalog(candidate_catalog, self.inventory())
        self.assertEqual(verified_again, candidate_catalog)
        with tempfile.TemporaryDirectory() as folder:
            output = Path(folder) / ".local" / "launch"
            output.mkdir(parents=True)
            with patch.object(candidate, "OUTPUT_DIRECTORY", output):
                first, digest = candidate.emit(candidate_catalog)
                second, repeated = candidate.emit(candidate_catalog)
            self.assertEqual((first, digest), (second, repeated))
            self.assertEqual(first.name, "catalog.feedback-scratch-physical-" + digest[:16] + ".json")
            self.assertEqual(json.loads(first.read_text()), candidate_catalog)
        self.assertNotIn("physical_host_uid", value["nodes"]["dev-01"])

    def test_interrupted_temp_never_becomes_a_final_candidate_and_retry_works(self):
        value, _ = candidate.candidate_catalog(self.catalog(), self.inventory())
        with tempfile.TemporaryDirectory() as folder:
            output = Path(folder) / ".local" / "launch"
            output.mkdir(parents=True)
            with patch.object(candidate, "OUTPUT_DIRECTORY", output), \
                    patch.object(candidate.os, "link", side_effect=InterruptedError("fixture interrupt")):
                with self.assertRaises(InterruptedError):
                    candidate.emit(value)
            self.assertEqual(list(output.glob("catalog.feedback-scratch-physical-*.json")), [])
            with patch.object(candidate, "OUTPUT_DIRECTORY", output):
                path, _ = candidate.emit(value)
            self.assertTrue(path.is_file())

    def test_existing_partial_final_is_not_overwritten(self):
        value, _ = candidate.candidate_catalog(self.catalog(), self.inventory())
        raw = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
        with tempfile.TemporaryDirectory() as folder:
            output = Path(folder) / ".local" / "launch"
            output.mkdir(parents=True)
            target = output / ("catalog.feedback-scratch-physical-" + candidate.sha256(raw)[:16] + ".json")
            target.write_bytes(b"partial")
            with patch.object(candidate, "OUTPUT_DIRECTORY", output):
                with self.assertRaisesRegex(ValueError, "Existing content-addressed candidate differs"):
                    candidate.emit(value)
            self.assertEqual(target.read_bytes(), b"partial")

    def test_live_inventory_and_production_cli_have_no_caller_selected_source(self):
        seen = []
        def runner(command, **kwargs):
            seen.append((command, kwargs))
            return subprocess.CompletedProcess(command, 0, json.dumps(self.inventory()).encode(), b"")
        inventory, command = candidate.live_inventory(runner=runner)
        self.assertEqual(inventory, self.inventory())
        self.assertEqual(command[-2:], ["proxmox", "pvesh get /cluster/resources --type vm --output-format json"])
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            candidate.main(["--inventory", "fixture.json"])

    def test_ct_and_vm_with_one_parent_do_not_count_as_two_physical_routes(self):
        value, _ = candidate.candidate_catalog(self.catalog(), self.inventory())
        rows = []
        for name in value["programs"]["hoh-feedback-browser"]["profiles"]:
            rows.append({"node": name, "host_uid": value["nodes"][name]["uid"], "eligible": True,
                         "observation": {"at": time.time(), "ttl": 30, "reservation": False}})
        result = comparison_routes.comparison_routes(
            value, "hoh-feedback-browser", planner=lambda *_args, **_kwargs: {
                "program": "hoh-feedback-browser", "candidates": rows, "reservation_created": False})
        self.assertEqual(result["status"], "INSUFFICIENT_PHYSICAL_ROUTES")
        self.assertEqual(result["eligible_physical_hosts"], ["host:proxmox"])


if __name__ == "__main__":
    unittest.main()
