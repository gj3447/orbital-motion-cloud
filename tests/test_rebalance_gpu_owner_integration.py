"""Actual owner SQLite transitions; hardware and storage admission are fixtures.

Managed test scratch may be NFS. These tests exercise transaction/lifecycle
logic, not production filesystem admission; the native filesystem guard keeps
its separate owner tests and remains unchanged in production.
"""
import copy
import hashlib
import importlib.util
import json
from pathlib import Path
import shutil
import sys
import unittest
from unittest.mock import patch

from scripts import rebalance_gpu_owner as gpu
from scripts import rebalance_runtime as runtime
from scripts.placement import atomic, digest

OWNER = gpu.DASHBOARD_ROOT


def native_fixture(name):
    spec = importlib.util.spec_from_file_location("omc_native_" + name, OWNER / "tests" / (name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@unittest.skipUnless((OWNER / "scripts/resource_broker.py").is_file(), "native Dashboard checkout unavailable")
class GpuOwnerIntegrationTests(unittest.TestCase):
    def setUp(self):
        sys.path.insert(0, str(OWNER / "scripts"))
        self.addCleanup(sys.path.remove, str(OWNER / "scripts"))
        self.native = native_fixture("test_resource_broker")
        storage = patch.object(self.native.rb, "local_state", self.native.rb.no_symlinks)
        storage.start()
        self.addCleanup(storage.stop)
        def fixture_health_state(path):
            path = self.native.rb.no_symlinks(path)
            path.mkdir(mode=0o700, parents=True, exist_ok=True)
            return path
        health_storage = patch.object(self.native.resource_health, "_state", fixture_health_state)
        health_storage.start()
        self.addCleanup(health_storage.stop)
        self.fixture = self.native.ResourceBrokerTests()
        self.addCleanup(self.fixture.tearDown)
        self.fixture.setUp()
        self.root = self.fixture.root
        import resource_remote
        self.remote_module = resource_remote
        for name in ("resource_broker.py", "resource_remote.py", "resource_health.py", "fleet.py", "resource_runner.py", "resource_remote_dell_controller.py",
                     "resource_remote_dell_worker.py", "resource_remote_worker.py", "resource_remote_controller.py", "resource_remote_proposal.py"):
            shutil.copy(OWNER / "scripts" / name, self.root / "scripts" / name)
        policy_path = self.root / "graph/resource-policy.json"
        policy = json.loads(policy_path.read_text()); policy["max_input_bytes"] = 4096
        policy_path.write_text(json.dumps(policy))
        self.input = self.root / "dell.json"
        self.input.write_text(json.dumps({"uuid": gpu.UUID, "buffer_bytes": 1048576}))
        self.input_patch = patch.object(gpu, "FIXED_INPUT", self.input); self.input_patch.start()
        self.addCleanup(self.input_patch.stop)
        self.cap = native_fixture("test_resource_remote").Tests().remote_inputs()[2]
        self.cap.update(observed_at=self.native.rb.now(), boot_id="dell-boot",
                        code_sha256=resource_remote.local_code_digest(self.root, gpu.TEMPLATE),
                        local_code_sha256=resource_remote.local_code_digest(self.root, gpu.TEMPLATE), gpus=[{"uuid": gpu.UUID}])
        test = self
        class Remote(resource_remote.RemoteGpuRunner):
            def __init__(self):
                super().__init__(test.root); self.started = []
            def capabilities(self, template=resource_remote.TEMPLATE):
                test.assertEqual(template, gpu.TEMPLATE)
                return copy.deepcopy(test.cap)
            def start(self, run_id, spec):
                self.started.append(run_id)
                receipt = {"run_id": run_id, "outcome": "SUCCEEDED", "limits_verified": True,
                           "spec_sha256": self_hash(spec), "input": spec["input"],
                           "code_sha256": spec["code_sha256"], "sha256": spec["input"]["sha256"],
                           "size_bytes": spec["input"]["size_bytes"], "allocation_bytes": 1048576,
                           "canary_elapsed_seconds": .0125, "measurement_scope": "CUDA_INIT_ALLOC_COPY_VERIFY_RELEASE"}
                return {"run_id": run_id, "status": "SUCCEEDED", "spec": spec, "receipt": receipt,
                        "execution_confirmed": True, "termination_confirmed": True}
        self.remote = Remote()
        self.broker = self.native.rb.Broker(root=self.root, state_dir=self.root / "state", remote_runner=self.remote)
        self.snapshot = self.fixture.snapshot()
        dell = copy.deepcopy(self.snapshot["hosts"][0])
        dell.update(host_uid=gpu.HOST, label=gpu.HOST, aliases=[gpu.HOST])
        dell["observation"]["boot_id"] = "dell-boot"
        self.snapshot["hosts"].append(dell)
        self.broker.observe = lambda: self.snapshot
        self.request = {"schema": "omc-rebalance-owner-request/1", "operation": "gpu-test", "fence": 1,
                        "phase": "reserve", "idempotency_key": "gpu-test:reserve", "plan_digest": "sha256:" + "a" * 64,
                        "adapter_uid": gpu.ADAPTER, "workload_uid": gpu.WORKLOAD,
                        "source": {"host_uid": "host:dev-01", "gpu_uuid": None, "profile_uid": "source"},
                        "target": {"host_uid": gpu.HOST, "gpu_uuid": gpu.UUID, "profile_uid": gpu.PROFILE}}
        identity = {"workload_uid": gpu.WORKLOAD, "workload_revision": gpu.TEMPLATE, "profile_uid": gpu.PROFILE,
                    "runtime_identity": gpu.RUNTIME, "hardware_identity": "sha256:" + "b" * 64,
                    "semantic_context_digest": "sha256:" + "c" * 64,
                    "source_pins": gpu.profile_contract(self.broker)["memory_source_pins"]}
        self.request["memory_requirement"] = {"host_memory_bytes": gpu.LIMIT, "gpu_memory_bytes": 0,
            "domains": [{"identity": identity, "domain": {"uid": gpu.HOST + ":ram", "kind": "RAM"}, "owner_minimum_bytes": gpu.LIMIT},
                        {"identity": identity, "domain": {"uid": gpu.HOST + ":" + gpu.UUID + ":vram", "kind": "VRAM"}, "owner_minimum_bytes": 0}]}

    def phase(self, phase):
        request = {**copy.deepcopy(self.request), "phase": phase, "idempotency_key": "gpu-test:" + phase}
        return gpu.execute(request, self.broker)

    def test_real_sqlite_holds_until_commit_and_replays_exact_measurement(self):
        held = self.phase("reserve")
        runtime.verify_memory_reservation(self.request, held)
        self.assertEqual(held["state"], "RESERVED"); self.assertEqual(self.remote.started, [])
        self.assertEqual(self.phase("reserve"), held)
        self.phase("stage"); self.phase("verify")
        self.assertTrue(self.broker.get(held["job_id"])["reservation_active"])
        committed = self.phase("commit")
        self.assertEqual(committed["measurements"][0]["duration_ms"], 12.5)
        self.assertEqual(committed["state"], "SUCCEEDED")
        self.assertIs(committed["reservation_active"], False)
        self.assertEqual(self.phase("commit"), committed)
        self.assertFalse(self.broker.get(held["job_id"])["reservation_active"])
        self.assertEqual(len(self.remote.started), 1)

    def test_wrong_memory_or_target_cannot_create_a_native_job(self):
        self.request["memory_requirement"]["domains"][0]["domain"]["uid"] = "another-host:ram"
        with self.assertRaisesRegex(ValueError, "domain"):
            self.phase("reserve")
        self.assertEqual(self.broker.jobs(), [])

    def test_missing_timing_cannot_be_fabricated_at_commit(self):
        held = self.phase("reserve"); self.phase("stage")
        with self.broker.transaction() as connection:
            job = self.broker._get(connection, held["job_id"])
            job["runner"]["receipt"].pop("canary_elapsed_seconds")
            self.broker._save(connection, job)
        with self.assertRaisesRegex(ValueError, "duration"):
            self.phase("commit")
        self.assertTrue(self.broker.get(held["job_id"])["reservation_active"])

    def test_memory_identity_drift_does_not_change_existing_hold(self):
        held = self.phase("reserve")
        self.request["memory_requirement"]["domains"][0]["identity"]["hardware_identity"] = "sha256:" + "d" * 64
        with self.assertRaisesRegex(ValueError, "not bound"):
            self.phase("stage")
        self.assertEqual(self.remote.started, [])
        self.assertTrue(self.broker.get(held["job_id"])["reservation_active"])

    def test_same_reserved_fence_can_rollback_after_source_drift(self):
        held = self.phase("reserve")
        with (self.root / "scripts/resource_broker.py").open("a") as stream:
            stream.write("\n# changed owner source\n")
        released = self.phase("rollback")
        self.assertEqual(released["state"], "ROLLED_BACK")
        self.assertEqual(self.phase("rollback"), released)
        self.assertEqual(self.remote.started, [])
        self.assertFalse(self.broker.get(held["job_id"])["reservation_active"])

    def test_runtime_phase_contract_commits_without_changing_semantic_context(self):
        from scripts import rebalance_learning, rebalance_memory
        state = {"schema": "omc-rebalance-state/1", "generation": 0, "placements": {gpu.WORKLOAD: self.request["source"]},
                 "semantic_context": {"usl_graph": {"resources": []}, "hswm_read_set": {"opaque": "preserved"}}, "last_moved_at": {}}
        state_path = self.root / "omc-state.json"; atomic(state_path, state)
        registry = {"fixture": "native owner handles admission", "memory_history": rebalance_memory.empty_history()}
        observations = {gpu.HOST: {"boot_id": "dell-boot"}}
        history = rebalance_learning.empty_history()
        memory_prediction = {**copy.deepcopy(self.request["memory_requirement"]), "status": "CONFIGURED"}
        for row in memory_prediction["domains"]:
            row["identity"]["semantic_context_digest"] = digest(state["semantic_context"])
        plan = {"schema": "omc-rebalance-plan/1", "status": "READY", "state_digest": digest(state),
                "semantic_context_digest": digest(state["semantic_context"]), "registry_digest": digest(registry),
                "history_digest": digest(history), "observation_digests": {uid: digest(row) for uid, row in observations.items()},
                "boot_ids": {gpu.HOST: "dell-boot"}, "expires_at_epoch": 10000,
                "placements": {gpu.WORKLOAD: self.request["target"]},
                "memory_history_digest": digest(registry["memory_history"]),
                "metrics": {"predictions": {}, "memory_predictions": {gpu.WORKLOAD: memory_prediction}},
                "moves": [{"workload_uid": gpu.WORKLOAD, "source": self.request["source"], "target": self.request["target"]}]}
        plan["plan_digest"] = digest(plan)
        adapter_path = Path(gpu.__file__).resolve()
        config = {"schema": "omc-rebalance-runtime-config/1", "canary_workloads": [gpu.WORKLOAD],
                  "adapters": {gpu.HOST: {"uid": gpu.ADAPTER, "executable": str(adapter_path),
                   "sha256": hashlib.sha256(adapter_path.read_bytes()).hexdigest(), "fencing": "MONOTONIC_ENFORCED"}}}
        with patch.object(runtime, "command", return_value={"filesystems": [{"fstype": "tmpfs"}]}), \
             patch.object(runtime, "call_owner", side_effect=lambda adapter, path, request: gpu.execute(request, self.broker)):
            result = runtime.apply(registry, state_path, plan, observations, config, "gpu-test", now=1, clock=lambda: 1,
                                   history=history, validator=lambda *a, **k: {}, replanner=lambda *a: None)
        self.assertEqual(result["status"], "COMPLETE")
        self.assertEqual(json.loads(state_path.read_text())["semantic_context"], state["semantic_context"])
        self.assertEqual(len(self.remote.started), 1)


def self_hash(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
