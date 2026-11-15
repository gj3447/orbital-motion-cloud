import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import rebalance_cycle as cycle
from placement import atomic, load


class CycleTests(unittest.TestCase):
    def setUp(self):
        # Managed CI may place TMPDIR on NFS. This is a test-only witness for
        # the real lock/CAS code, matching RuntimeTests' local tmpfs fixture.
        self.original_command = cycle.runtime.command
        cycle.runtime.command = lambda argv, **kwargs: ({"filesystems": [{"fstype": "tmpfs"}]}
            if argv[:1] == ["findmnt"] else self.original_command(argv, **kwargs))
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.owner = self.root / "owner"; self.owner.mkdir()
        self.files = {}
        # The coordinator's unit boundary is the existing protocol; planner and
        # runtime validation have their own focused suites.
        values = {
            "feedback": {"feedback": "pinned"}, "registry": {"registry": "pinned"},
            "state": {"state": "pinned"}, "observations": {"observations": "pinned"},
            "config": {"config": "pinned"},
        }
        for name, value in values.items():
            target = self.root / (name + ".json")
            atomic(target, value); self.files[name] = target
        self.runtime_state = self.root / "runtime-state.json"
        atomic(self.runtime_state, values["state"])
        self.cycle = self.root / "cycle.json"

    def tearDown(self):
        cycle.runtime.command = self.original_command
        self.tmp.cleanup()

    def init(self, now=None):
        bundle = {"schema": "omc-rebalance-proposer-bundle/1", "bundle_digest": "bundle",
                  "input": {}, "registry": {}, "state": {}, "observations": {},
                  "history": {}, "candidates": {}, "semantic_context_digest": "semantic"}
        with patch.object(cycle.finalizer, "planner_inputs", return_value=({}, {"derived": True})), \
             patch.object(cycle.broker, "prepare", return_value=bundle) as prepare:
            result = cycle.init_cycle(self.cycle, owner=self.owner, operation="cycle-1",
                runtime_state=self.runtime_state, feedback=self.files["feedback"],
                registry=self.files["registry"], state=self.files["state"],
                observations=self.files["observations"], config=self.files["config"],
                service_uid="omc:service:test", gpu_uuid="GPU-test", **({} if now is None else {"now": now}))
        self.assertEqual(prepare.call_count, 1)
        return result

    @staticmethod
    def succeeded(*_):
        return {"job": {"state": "SUCCEEDED", "job_id": "job-1"}, "operation": {}}

    @staticmethod
    def ready(*_):
        return {"plan": {"status": "READY", "plan_digest": "plan-1"}}

    def test_actual_planner_and_verified_broker_result_reaches_hold_without_runtime(self):
        # This is a protocol integration fixture: real prepare + real consume
        # use the registered candidate contract, while the owner transport is
        # replaced with an already verified broker receipt.
        from scripts import rebalance_finalize
        from tests.test_rebalance import NOW, cluster
        from tests.test_rebalance_broker import succeeded_job
        registry, state, observations = cluster()
        for name, value in (("registry", registry), ("state", state), ("observations", observations),
                            ("feedback", rebalance_finalize.empty_feedback()), ("config", {"adapters": []})):
            atomic(self.files[name], value)
        atomic(self.runtime_state, state)
        result = cycle.init_cycle(self.cycle, owner=self.owner, operation="cycle-1",
            runtime_state=self.runtime_state, feedback=self.files["feedback"],
            registry=self.files["registry"], state=self.files["state"],
            observations=self.files["observations"], config=self.files["config"],
            service_uid="omc:service:dgx-main", gpu_uuid="GPU-B", now=NOW)
        bundle = load(Path(result["bundle"]["path"]))
        # Both registered model choices are consumed through the real contract;
        # neither can bypass a HOLD into runtime execution.
        from scripts import rebalance_broker
        moved = rebalance_broker.consume(bundle, succeeded_job(bundle, "candidate:move-1"), now=NOW)
        self.assertEqual(moved["candidate_id"], "candidate:move-1")
        self.assertEqual(moved["plan"]["status"], "HOLD")
        output = cycle.advance(self.cycle, now=NOW + 1,
            broker_run=lambda *_: {"job": succeeded_job(bundle, "candidate:keep"), "operation": {}})
        self.assertEqual(output["status"], "HOLD")
        self.assertEqual(output["proposal"]["status"], "VERIFIED")
        self.assertEqual(output["proposal"]["candidate_id"], "candidate:keep")

    def test_init_only_prepares_and_wait_reuses_same_broker_operation(self):
        self.init(); calls = []
        def running(owner, operation, bundle, key):
            calls.append((owner, operation, bundle, key))
            return {"job": {"state": "RUNNING", "job_id": "job-1"}, "operation": {}}
        self.assertEqual(cycle.advance(self.cycle, broker_run=running)["status"], "WAITING_INFERENCE")
        self.assertEqual(cycle.advance(self.cycle, broker_run=running)["status"], "WAITING_INFERENCE")
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0][1], calls[1][1])
        self.assertEqual(calls[0][3], "cycle-1")

    def test_succeeded_hold_does_not_call_runtime_and_replays_effect_free(self):
        self.init(); effects = []
        result = cycle.advance(self.cycle, broker_run=self.succeeded,
            consume=lambda *_: {"plan": {"status": "HOLD"}},
            apply=lambda *_a, **_k: effects.append(True))
        self.assertEqual(result["status"], "HOLD")
        self.assertEqual(cycle.advance(self.cycle)["status"], "HOLD")
        self.assertEqual(effects, [])

    def test_ready_uses_one_runtime_pass_and_terminal_replay_has_no_effect(self):
        self.init(); runtime_calls = []
        self.assertEqual(cycle.advance(self.cycle, broker_run=self.succeeded,
                         consume=self.ready)["status"], "READY_TO_APPLY")
        def complete(*args, **kwargs):
            runtime_calls.append((args, kwargs)); return {"status": "COMPLETE", "operation": "cycle-1"}
        self.assertEqual(cycle.advance(self.cycle, apply=complete)["status"], "COMPLETE")
        self.assertEqual(cycle.advance(self.cycle, apply=lambda *_a, **_k: self.fail("replay effect"))["status"], "COMPLETE")
        self.assertEqual(len(runtime_calls), 1)
        self.assertFalse(runtime_calls[0][1]["recover"])
        self.assertEqual(runtime_calls[0][0][2], self.runtime_state)

    def test_source_or_config_drift_blocks_before_broker_or_runtime_effect(self):
        self.init(); atomic(self.files["observations"], {"changed": True})
        with self.assertRaisesRegex(Exception, "drift"):
            cycle.advance(self.cycle, broker_run=lambda *_: self.fail("broker effect"))
        # The runtime configuration is copied to an artifact and its original
        # source is still pinned so a replaced config cannot be silently used.
        self.cycle = self.root / "cycle-config.json"; self.init()
        atomic(self.files["config"], {"changed": True})
        with self.assertRaisesRegex(Exception, "drift"):
            cycle.advance(self.cycle, broker_run=lambda *_: self.fail("broker effect"))

    def test_init_collision_refuses_without_overwriting_pinned_input(self):
        for suffix in (".bundle.json", ".config.json", ".broker-operation.json"):
            with self.subTest(suffix=suffix):
                collision = self.cycle.with_name(self.cycle.name + suffix)
                atomic(collision, {"original": True})
                with self.assertRaisesRegex(Exception, "collision"):
                    cycle.init_cycle(self.cycle, owner=self.owner, operation="cycle-1",
                        runtime_state=collision, feedback=self.files["feedback"], registry=self.files["registry"],
                        state=collision, observations=self.files["observations"], config=self.files["config"],
                        service_uid="s", gpu_uuid="GPU-x")
                self.assertEqual(load(collision), {"original": True})
                self.assertFalse(self.cycle.exists())

    def test_existing_immutable_artifact_blocks_init_without_prepare(self):
        artifact = self.cycle.with_name(self.cycle.name + ".config.json")
        atomic(artifact, {"prior": True})
        with patch.object(cycle.broker, "prepare", side_effect=AssertionError("prepare")):
            with self.assertRaisesRegex(Exception, "already exists"):
                cycle.init_cycle(self.cycle, owner=self.owner, operation="cycle-1",
                    runtime_state=self.runtime_state, feedback=self.files["feedback"], registry=self.files["registry"],
                    state=self.files["state"], observations=self.files["observations"], config=self.files["config"],
                    service_uid="s", gpu_uuid="GPU-x")
        self.assertEqual(load(artifact), {"prior": True})

    def test_deadline_never_submits_or_dispatches_new_job(self):
        self.init(now=1.0)
        result = cycle.advance(self.cycle, now=1000.0,
            broker_run=lambda *_: self.fail("deadline must not submit"))
        self.assertEqual(result["status"], "WAITING_OWNER_RECONCILIATION")
        self.assertEqual(result["reason"], "deadline forbids broker dispatch")

    def test_deadline_with_reserve_only_journal_never_calls_runtime_recovery(self):
        self.init(now=1.0)
        cycle.advance(self.cycle, now=2.0, broker_run=self.succeeded, consume=self.ready)
        journal = self.runtime_state.parent / "operations" / "cycle-1"; journal.mkdir(parents=True)
        atomic(journal / "intent.json", {"operation": "cycle-1"})
        result = cycle.advance(self.cycle, now=901.0,
            apply=lambda *_a, **_k: self.fail("deadline runtime owner effect"))
        self.assertEqual(result["status"], "WAITING_OWNER_RECONCILIATION")
        self.assertEqual(result["reason"], "deadline before runtime completion")
        self.assertEqual(cycle.advance(self.cycle, now=902.0,
                         apply=lambda *_a, **_k: self.fail("repeat effect"))["status"], "WAITING_OWNER_RECONCILIATION")

    def test_nonfinite_clock_is_refused_before_init_or_effect(self):
        with self.assertRaisesRegex(Exception, "finite epoch"):
            self.init(now=float("nan"))
        self.assertFalse(self.cycle.exists())
        self.init()
        with self.assertRaisesRegex(Exception, "finite epoch"):
            cycle.advance(self.cycle, now=float("inf"), broker_run=lambda *_: self.fail("effect"))

    def test_runtime_crash_after_commit_recovers_same_operation_without_new_broker(self):
        self.init()
        cycle.advance(self.cycle, broker_run=self.succeeded, consume=self.ready)
        directory = self.runtime_state.parent / "operations" / "cycle-1"
        first = []
        def crash_after_commit(*_args, **kwargs):
            first.append(True); directory.mkdir(parents=True)
            atomic(directory / "intent.json", {"operation": "cycle-1"})
            atomic(self.runtime_state, {"state": "committed"})
            raise RuntimeError("crash after state commit")
        with self.assertRaisesRegex(RuntimeError, "crash"):
            cycle.advance(self.cycle, apply=crash_after_commit)
        self.assertEqual(load(self.cycle)["passes"], 2)
        recovered = []
        def recover(*_args, **kwargs):
            recovered.append(kwargs["recover"])
            return {"status": "COMPLETE", "operation": "cycle-1"}
        result = cycle.advance(self.cycle, broker_run=lambda *_: self.fail("new inference"), apply=recover)
        self.assertEqual(result["status"], "COMPLETE")
        self.assertEqual(first, [True]); self.assertEqual(recovered, [True])

    def test_actual_runtime_finalize_then_cycle_write_crash_recovers_without_owner_repeat(self):
        # Reuse the native runtime fixture, including its executable adapter.
        # Broker transport is substituted only after it has produced the
        # verified proposal; the cycle calls the real feedback wrapper.
        from tests.test_rebalance_runtime import RuntimeTests
        from scripts import rebalance_runtime
        native = RuntimeTests("test_cli_ai_execution_finalizes_both_histories_and_replay_has_no_owner_effect")
        native.setUp()
        try:
            _argv, _feedback, _registry, _observations = native.feedback_cli_case()
            owner = native.root / "owner"; owner.mkdir()
            cycle_path = native.root / "cycle.json"
            bundle = {"schema": "omc-rebalance-proposer-bundle/1", "bundle_digest": "bundle",
                      "input": {}, "registry": {}, "state": {}, "observations": {},
                      "history": {}, "candidates": {}, "semantic_context_digest": "semantic"}
            with patch.object(cycle.broker, "prepare", return_value=bundle):
                cycle.init_cycle(cycle_path, owner=owner, operation="cycle-1",
                    runtime_state=native.state_path, feedback=native.root / "feedback.json",
                    registry=native.root / "registry.json", state=native.state_path,
                    observations=native.root / "observations.json", config=native.root / "config.json",
                    service_uid="omc:service:dgx-main", gpu_uuid="GPU-B")
            proposal = native.proposer_result()
            cycle.advance(cycle_path, broker_run=lambda *_: {"job": {"state": "SUCCEEDED", "job_id": "j"}},
                          consume=lambda *_: proposal)
            real_write = cycle._write
            def lose_final_cycle_receipt(path, value):
                if Path(path) == cycle_path and value.get("status") == "COMPLETE":
                    raise RuntimeError("cycle write crash")
                return real_write(path, value)
            with patch.object(cycle, "_write", side_effect=lose_final_cycle_receipt):
                with self.assertRaisesRegex(RuntimeError, "cycle write crash"):
                    cycle.advance(cycle_path)
            self.assertTrue((native.root / "operations/cycle-1/result.json").is_file())
            with patch.object(rebalance_runtime, "call_owner", side_effect=AssertionError("owner replay")):
                recovered = cycle.advance(cycle_path)
            self.assertEqual(recovered["status"], "COMPLETE")
        finally:
            native.tearDown()

    def test_terminal_inference_failure_has_no_runtime_effect(self):
        self.init()
        result = cycle.advance(self.cycle,
            broker_run=lambda *_: {"job": {"state": "FAILED", "job_id": "job-1"}, "operation": {}},
            apply=lambda *_a, **_k: self.fail("runtime effect"))
        self.assertEqual(result["status"], "FAILED")
        self.assertEqual(cycle.advance(self.cycle)["status"], "FAILED")

    def test_pass_bound_persists_wait_state_without_new_effect(self):
        self.init()
        value = load(self.cycle); value["passes"] = cycle.MAX_PASSES; atomic(self.cycle, value)
        result = cycle.advance(self.cycle, broker_run=lambda *_: self.fail("broker effect"))
        self.assertEqual(result["status"], "WAITING_OWNER_RECONCILIATION")


if __name__ == "__main__":
    unittest.main()
