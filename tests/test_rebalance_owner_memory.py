import copy
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import rebalance_memory as memory
import rebalance_owner_memory as importer


def source_digest(pins):
    return importer.digest({key: "sha256:" + value for key, value in sorted(pins.items())})


class OwnerMemoryImportTests(unittest.TestCase):
    def setUp(self):
        self.pins = {"scripts/resource_runner.py": "a" * 64}
        self.bundle = {"template": "research-corpus-audit/v1", "workload_uid": "work:corpus",
                       "bundle_digest": "sha256:" + "b" * 64, "semantic_context_digest": "sha256:" + "c" * 64}
        self.registry = {"schema": "omc-rebalance-registry/1", "semantic_context_digest": "sha256:" + "c" * 64,
                         "hosts": [{"uid": "host:dev-01", "memory_topology": "DISCRETE"}],
                         "workloads": [{"uid": "work:corpus", "revision": "r1", "cpu_millicores": 1000,
                                        "memory_bytes": 128, "gpu_memory_bytes": 0,
                                        "profiles": [{"profile_uid": "omc-cpu", "host_uid": "host:dev-01", "gpu_uuid": None,
                                                      "runtime_identity": "dashboard-corpus-v1", "owner_profile_uid": "resource:profile:systemd-user-cpu-v1",
                                                      "owner_cpu_quota_percent": 100,
                                                      "memory_source_pins": {"owner_contract": source_digest(self.pins),
                                                                             "workload_bundle": self.bundle["bundle_digest"]}}]}]}
        self.job = {"job_id": "job-1", "run_id": "run-1", "reservation_id": "res-1",
                    "runner": {"unit": "resource-runner-run-1.service", "run_id": "run-1", "invocation_id": "inv-1",
                               "boot_id": "boot-1", "spec_sha256": "spec-1",
                               "receipt": {"memory_events": "low 0\noom 0\noom_kill 0"}}}
        self.verified = {"schema": "omc-rebalance-workload-evidence/1", "workload_uid": "work:corpus", "job_id": "job-1",
                         "run_id": "run-1", "reservation_id": "res-1", "template": "research-corpus-audit/v1",
                         "code_sha256": "d" * 64, "module_sha256": {"resource_workloads.py": "e" * 64},
                         "policy_sha256": "f" * 64, "input": {"sha256": "1" * 64, "size_bytes": 4},
                         "limits": {"cpu_quota_percent": 100, "memory_max_bytes": 256}, "boot_id": "boot-1",
                         "allocation": {"profile_uid": "resource:profile:systemd-user-cpu-v1",
                                        "domains": [{"requested_memory_bytes": 256}, {"requested_memory_bytes": 256}, {"requested_memory_bytes": 256}]}}

    def _show(self, **changes):
        values = {"Id": "resource-runner-run-1.service", "Description": "resource-runner:run-1:spec-1", "InvocationID": "inv-1",
                  "ActiveState": "inactive", "SubState": "dead", "Result": "success", "ExecMainCode": "1", "ExecMainStatus": "0",
                  "ControlGroup": "", "MemoryPeak": "196", "CPUUsageNSec": "1234"}
        values.update(changes)
        return SimpleNamespace(returncode=0, stdout="".join(key + "=" + value + "\n" for key, value in values.items()))

    def test_import_requires_independent_verifier_terminal_systemd_and_no_oom(self):
        with tempfile.TemporaryDirectory() as directory, \
             patch.object(importer.evidence, "validate_bundle", side_effect=lambda value: value), \
             patch.object(importer.workload, "owner_pins", return_value=self.pins), \
             patch.object(importer.workload, "consume", return_value={"status": "VERIFIED", "placement_executed": False, "evidence": self.verified}):
            binding = importer.bind_profile(self.registry, "work:corpus", "omc-cpu", self.bundle, directory)
            result = importer.import_result(memory.empty_history(), self.registry, binding, self.bundle, self.job, directory,
                                            command=lambda *args, **kwargs: self._show(), boot_reader=lambda: "boot-1", now=lambda: 7)
        self.assertEqual(result["usage"]["memory_peak_bytes"], 196)
        self.assertEqual(result["cpu_usage_ns"], 1234)
        self.assertEqual(result["history"]["rows"][0]["peak"]["bytes"], 196)
        self.assertFalse(result["placement_executed"])

    def test_rejects_sampled_or_mismatched_systemd_and_owner_proof(self):
        with tempfile.TemporaryDirectory() as directory, \
             patch.object(importer.evidence, "validate_bundle", side_effect=lambda value: value), \
             patch.object(importer.workload, "owner_pins", return_value=self.pins), \
             patch.object(importer.workload, "consume", return_value={"status": "VERIFIED", "placement_executed": False, "evidence": self.verified}):
            binding = importer.bind_profile(self.registry, "work:corpus", "omc-cpu", self.bundle, directory)
            for changes in ({"MemoryPeak": "18446744073709551615"}, {"InvocationID": "wrong"}, {"Result": "oom-kill"}):
                with self.assertRaises(importer.Refused):
                    importer.import_result(memory.empty_history(), self.registry, binding, self.bundle, self.job, directory,
                                           command=lambda *args, c=changes, **kwargs: self._show(**c), boot_reader=lambda: "boot-1")
            oom = copy.deepcopy(self.job); oom["runner"]["receipt"]["memory_events"] = "oom 1\noom_kill 1"
            with self.assertRaises(importer.Refused):
                importer.import_result(memory.empty_history(), self.registry, binding, self.bundle, oom, directory,
                                       command=lambda *args, **kwargs: self._show(), boot_reader=lambda: "boot-1")

    def test_binding_rejects_gpu_uma_and_owner_source_or_quota_drift(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(importer.evidence, "validate_bundle", side_effect=lambda value: value), patch.object(importer.workload, "owner_pins", return_value=self.pins):
            changed = copy.deepcopy(self.registry); changed["workloads"][0]["profiles"][0]["gpu_uuid"] = "gpu-1"
            with self.assertRaises(importer.Refused):
                importer.bind_profile(changed, "work:corpus", "omc-cpu", self.bundle, directory)

    def test_retry_is_idempotent_and_detects_context_cpu_or_peak_limit_drift(self):
        with tempfile.TemporaryDirectory() as directory, \
             patch.object(importer.evidence, "validate_bundle", side_effect=lambda value: value), \
             patch.object(importer.workload, "owner_pins", return_value=self.pins), \
             patch.object(importer.workload, "consume", return_value={"status": "VERIFIED", "placement_executed": False, "evidence": self.verified}):
            binding = importer.bind_profile(self.registry, "work:corpus", "omc-cpu", self.bundle, directory)
            first = importer.import_result(memory.empty_history(), self.registry, binding, self.bundle, self.job, directory,
                                           command=lambda *args, **kwargs: self._show(), boot_reader=lambda: "boot-1", now=lambda: 7)
            replay = importer.import_result(first["history"], self.registry, binding, self.bundle, self.job, directory,
                                            command=lambda *args, **kwargs: self._show(), boot_reader=lambda: "boot-1", now=lambda: 99)
            self.assertEqual(replay["history"], first["history"])
            with self.assertRaises(importer.Refused):
                importer.import_result(memory.empty_history(), self.registry, binding, self.bundle, self.job, directory,
                                       command=lambda *args, **kwargs: self._show(MemoryPeak="257"), boot_reader=lambda: "boot-1")
            wrong = copy.deepcopy(self.registry); wrong["semantic_context_digest"] = "sha256:" + "0" * 64
            with self.assertRaises(importer.Refused):
                importer.bind_profile(wrong, "work:corpus", "omc-cpu", self.bundle, directory)
            wrong = copy.deepcopy(self.registry); wrong["workloads"][0]["cpu_millicores"] = 990
            with self.assertRaises(importer.Refused):
                importer.bind_profile(wrong, "work:corpus", "omc-cpu", self.bundle, directory)
            changed = copy.deepcopy(self.registry); changed["workloads"][0]["profiles"][0]["memory_source_pins"]["owner_contract"] = "sha256:" + "0" * 64
            with self.assertRaises(importer.Refused):
                importer.bind_profile(changed, "work:corpus", "omc-cpu", self.bundle, directory)


if __name__ == "__main__":
    unittest.main()
