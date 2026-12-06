import hashlib
import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import unittest
import copy
import subprocess
import io
import time
from contextlib import redirect_stdout, redirect_stderr
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import rebalance_runtime as runtime
import rebalance_learning as learning
import rebalance_memory as memory
import rebalance_canonical as canonical_readset
from placement import atomic, digest


def rollback_proof(request):
    if request["phase"] == "rollback":
        return {"state": "ROLLED_BACK", "reservation_active": False}
    if request["phase"] == "commit":
        return {"state": "SUCCEEDED", "reservation_active": False}
    return {}


def adapter_source():
    return '''#!/usr/bin/env python3
import json, sys
phase=sys.argv[1]; request=json.load(open(sys.argv[3]))
answer={"schema":"omc-rebalance-owner-result/1","operation":request["operation"],"fence":request["fence"],"phase":phase,"idempotency_key":request["idempotency_key"],"plan_digest":request["plan_digest"],"adapter_uid":request["adapter_uid"],"workload_uid":request["workload_uid"],"target":request["target"],"status":"OK"}
if phase == "rollback": answer.update(state="ROLLED_BACK", reservation_active=False)
if phase == "commit": answer.update(state="SUCCEEDED", reservation_active=False, measurements=[{"workload_uid":request["workload_uid"],"duration_ms":1.0,"verified":True}])
if phase == "reserve" and "memory_requirement" in request:
    answer["memory_reservation"]={"reservation_id":"lease-1", **request["memory_requirement"]}
    answer["memory_reservation"]["host_memory_bytes"]=max(200,request["memory_requirement"]["host_memory_bytes"])
    if request["memory_requirement"]["gpu_memory_bytes"]:
        answer["memory_reservation"]["gpu_memory_bytes"]=max(200,request["memory_requirement"]["gpu_memory_bytes"])
if phase == "commit" and "memory_requirement" in request:
    item=request["memory_requirement"]["domains"][0]
    answer["memory_peaks"]=[{"workload_uid":request["workload_uid"],"identity":item["identity"],"domain":item["domain"],"interval":"COMPLETE","kind":"PEAK_BYTES","bytes":200,"verified":True}]
print(json.dumps(answer))
'''


class RuntimeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.original_command = runtime.command
        runtime.command = lambda argv, **kwargs: {"filesystems": [{"fstype": "tmpfs"}]} if argv[:1] == ["findmnt"] else self.original_command(argv, **kwargs)
        self.root = Path(self.tmp.name)
        self.adapter = self.root / "owner-adapter.py"
        self.adapter.write_text(adapter_source())
        self.adapter.chmod(0o755)
        self.state_path = self.root / "state.json"
        self.state = {"schema":"omc-rebalance-state/1","generation":0,
                      "placements":{"work:canary":{"host_uid":"host:a","gpu_uuid":None,"profile_uid":"p0"},
                                    "work:other":{"host_uid":"host:a","gpu_uuid":None,"profile_uid":"p0"}},
                      "semantic_context":{"usl_graph":{"schema":"usl-resource-graph/v1","resources":[]},"hswm_read_set":{"opaque":"pinned"}},
                      "last_moved_at":{}}
        atomic(self.state_path, self.state)
        self.config = {"schema":"omc-rebalance-runtime-config/1","canary_workloads":["work:canary"],
                       "adapters":{"host:b":{"uid":"adapter:b","executable":str(self.adapter),"sha256":hashlib.sha256(self.adapter.read_bytes()).hexdigest(),"fencing":"MONOTONIC_ENFORCED"}}}
        self.registry = {"registry":"passed through"}
        self.observations = {"host:a":{"schema":"observation"},"host:b":{"schema":"observation"}}
        self.history = learning.empty_history()
        self.plan = self.make_plan()

    def tearDown(self):
        runtime.command = self.original_command
        self.tmp.cleanup()

    def make_plan(self):
        placements={"work:canary":{"host_uid":"host:b","gpu_uuid":"gpu:b","profile_uid":"p1"},"work:other":self.state["placements"]["work:other"]}
        value={"schema":"omc-rebalance-plan/1","status":"READY","state_digest":digest(self.state),"semantic_context_digest":digest(self.state["semantic_context"]),"registry_digest":digest(self.registry),"history_digest":digest(self.history),"observation_digests":{uid:digest(v) for uid,v in self.observations.items()},"boot_ids":{uid:v.get("boot_id") for uid,v in self.observations.items()},"expires_at_epoch":10_000.0,"placements":placements,"metrics":{"predictions":{}},"moves":[{"workload_uid":"work:canary","source":self.state["placements"]["work:canary"],"target":placements["work:canary"]}]}
        value["plan_digest"]=digest(value); return value

    def proposer_result(self):
        return {"schema": "omc-rebalance-proposer-result/1", "status": "VERIFIED",
                "job_id": "job-proposal", "run_id": "run-proposal", "reservation_id": "reservation-proposal",
                "candidate_id": "candidate:move-1", "inference_duration_ms": 12.5,
                "model_id": "registered-model", "context_digest": "sha256:" + "a" * 64,
                "semantic_context_digest": self.plan["semantic_context_digest"], "plan": copy.deepcopy(self.plan),
                "inference_executed": True, "placement_executed": False,
                "learning_scope": "PROPOSER_LATENCY; NOT_WORKLOAD_SERVICE_TIME"}

    def feedback_cli_case(self):
        from tests.test_rebalance import cluster
        import rebalance
        import rebalance_finalize as finalizer
        registry, state, observations = cluster()
        registry["workloads"] = [registry["workloads"][0]]
        work = registry["workloads"][0]
        work["transfer_bytes"] = work["gpu_memory_bytes"] = 0
        for profile in work["profiles"]:
            profile["runtime_identity"] = "worker-" + profile["profile_uid"]
            profile["memory_source_pins"] = {"owner": "sha256:" + "e" * 64}
        state["placements"] = {"work:a": state["placements"]["work:a"]}
        state["last_moved_at"] = {"work:a": 0.0}
        now = time.time()
        for observation in observations.values():
            observation["observed_at_epoch"] = now
            for link in observation["topology"]["links"]:
                link["observed_at_epoch"] = now
        feedback = finalizer.empty_feedback()
        history, derived = finalizer.planner_inputs(registry, feedback)
        self.plan = rebalance.make_plan(derived, state, observations, history=history, now=now)
        self.assertEqual(self.plan["status"], "READY")
        config = copy.deepcopy(self.config)
        config["canary_workloads"] = ["work:a"]
        atomic(self.state_path, state)
        for name, value in (("registry", registry), ("observations", observations), ("config", config),
                            ("feedback", feedback), ("proposal", self.proposer_result())):
            atomic(self.root / (name + ".json"), value)
        argv = ["--state", str(self.state_path), "--operation", "cli-feedback", "--finalize-feedback"]
        for option, name in (("registry", "registry"), ("observations", "observations"),
                             ("config", "config"), ("feedback", "feedback"), ("proposal-result", "proposal")):
            argv += ["--" + option, str(self.root / (name + ".json"))]
        return argv, feedback, registry, observations

    def test_cli_ai_execution_finalizes_both_histories_and_replay_has_no_owner_effect(self):
        import rebalance
        import rebalance_finalize as finalizer
        argv, initial, registry, observations = self.feedback_cli_case()
        with redirect_stdout(io.StringIO()) as output:
            runtime.main(argv)
        result = json.loads(output.getvalue())
        self.assertEqual(result["status"], "COMPLETE")
        self.assertEqual(result["proposer"]["job_id"], "job-proposal")
        feedback = finalizer.load_feedback(self.root / "feedback.json")
        self.assertEqual(feedback["generation"], 1)
        self.assertEqual(len(feedback["duration_history"]["rows"]), 1)
        self.assertEqual(len(feedback["memory_history"]["rows"]), 1)
        with patch.object(runtime, "call_owner", side_effect=AssertionError("replay must not invoke owner")):
            with redirect_stdout(io.StringIO()) as replay:
                runtime.main(argv)
        self.assertEqual(json.loads(replay.getvalue()), result)
        self.assertEqual(finalizer.load_feedback(self.root / "feedback.json"), feedback)
        history, derived = finalizer.planner_inputs(registry, feedback)
        state = json.loads(self.state_path.read_text())
        plan = rebalance.make_plan(derived, state, observations, history=history, now=time.time())
        self.assertEqual(plan["history_digest"], digest(feedback["duration_history"]))
        self.assertEqual(plan["memory_history_digest"], digest(feedback["memory_history"]))

    def test_cli_feedback_failure_recovers_from_durable_execution_without_repeating_work(self):
        import rebalance_finalize as finalizer
        argv, initial, _, _ = self.feedback_cli_case()
        with patch.object(finalizer.memory, "record_result", side_effect=memory.Refused("synthetic feedback failure")):
            with redirect_stderr(io.StringIO()) as error, self.assertRaises(SystemExit) as raised:
                runtime.main(argv)
        self.assertEqual(raised.exception.code, 2)
        self.assertIn("synthetic feedback failure", error.getvalue())
        self.assertEqual(finalizer.load_feedback(self.root / "feedback.json"), initial)
        result_path = self.root / "operations/cli-feedback/result.json"
        completed = json.loads(result_path.read_text())
        self.assertEqual(completed["status"], "COMPLETE")
        self.assertTrue(finalizer.pending_path(self.root / "feedback.json").is_file())
        other_argv = list(argv)
        other_argv[other_argv.index("cli-feedback")] = "other-feedback"
        with patch.object(runtime, "call_owner", side_effect=AssertionError("pending learning blocks another owner call")):
            with redirect_stderr(io.StringIO()) as blocked, self.assertRaises(SystemExit):
                runtime.main(other_argv)
        self.assertIn("Finish pending feedback operation", blocked.getvalue())
        with self.assertRaisesRegex(finalizer.Refused, "pending feedback"):
            other_result = copy.deepcopy(completed)
            other_result["operation"] = "other-feedback"
            finalizer.commit(self.root / "feedback.json", self.plan, other_result)
        with patch.object(runtime, "call_owner", side_effect=AssertionError("owner already committed")):
            with redirect_stdout(io.StringIO()) as output:
                runtime.main(argv)
        self.assertEqual(json.loads(output.getvalue()), completed)
        self.assertEqual(finalizer.load_feedback(self.root / "feedback.json")["generation"], 1)
        self.assertFalse(finalizer.pending_path(self.root / "feedback.json").exists())

    def test_feedback_lock_covers_owner_execution_and_learning_commit(self):
        import rebalance_finalize as finalizer
        argv, _, _, _ = self.feedback_cli_case()
        finalize = finalizer.finalize
        def contend(feedback, plan, result):
            # Re-enter at the former race window, after apply returned and
            # before either history is published. No second lock is admitted.
            with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as raised:
                runtime.main(argv)
            self.assertEqual(raised.exception.code, 2)
            return finalize(feedback, plan, result)
        with patch.object(finalizer, "finalize", side_effect=contend), redirect_stdout(io.StringIO()):
            runtime.main(argv)
        self.assertEqual(finalizer.load_feedback(self.root / "feedback.json")["generation"], 1)

    def test_feedback_publish_crash_replays_without_duplicate_sample(self):
        import rebalance_finalize as finalizer
        argv, _, _, _ = self.feedback_cli_case()
        with patch.object(finalizer, "finish_operation", side_effect=KeyboardInterrupt("after feedback publication")):
            with self.assertRaises(KeyboardInterrupt):
                runtime.main(argv)
        published = finalizer.load_feedback(self.root / "feedback.json")
        self.assertEqual(published["generation"], 1)
        with patch.object(runtime, "call_owner", side_effect=AssertionError("already executed")), redirect_stdout(io.StringIO()):
            runtime.main(argv)
        self.assertEqual(finalizer.load_feedback(self.root / "feedback.json"), published)
        self.assertFalse(finalizer.pending_path(self.root / "feedback.json").exists())

    def test_feedback_preflight_refusal_leaves_no_pending_gate(self):
        import rebalance_finalize as finalizer
        argv, _, _, _ = self.feedback_cli_case()
        atomic(self.state_path, [])
        with redirect_stderr(io.StringIO()) as error, self.assertRaises(SystemExit):
            runtime.main(argv)
        self.assertIn("state must be an object", error.getvalue())
        self.assertFalse(finalizer.pending_path(self.root / "feedback.json").exists())

    def test_feedback_execution_cannot_skip_atomic_finalization(self):
        argv, _, _, _ = self.feedback_cli_case()
        argv.remove("--finalize-feedback")
        before = self.state_path.read_bytes()
        with patch.object(runtime, "call_owner", side_effect=AssertionError("incomplete feedback contract")):
            with redirect_stderr(io.StringIO()) as error, self.assertRaises(SystemExit):
                runtime.main(argv)
        self.assertIn("--feedback execution requires --finalize-feedback", error.getvalue())
        self.assertEqual(self.state_path.read_bytes(), before)
        self.assertFalse((self.root / "operations").exists())

    def test_failed_feedback_cannot_be_bypassed_by_raw_runtime_or_another_store(self):
        import rebalance
        import rebalance_finalize as finalizer
        argv, initial, registry, observations = self.feedback_cli_case()
        with patch.object(finalizer.memory, "record_result", side_effect=memory.Refused("synthetic")):
            with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                runtime.main(argv)
        current = json.loads(self.state_path.read_text())
        # A legitimate beneficial reverse move from the now-committed state
        # must still wait for the preceding operation's missing learning.
        registry = copy.deepcopy(registry)
        for profile in registry["workloads"][0]["profiles"]:
            profile["service_time_ms"] = 1.0 if profile["host_uid"] == "host:a" else 20.0
        history, derived = finalizer.planner_inputs(registry, initial)
        plan = rebalance.make_plan(derived, current, observations, history=history, now=time.time())
        self.assertEqual(plan["status"], "READY")
        config = json.loads((self.root / "config.json").read_text())
        config["adapters"]["host:a"] = copy.deepcopy(config["adapters"]["host:b"])
        with patch.object(runtime, "call_owner", side_effect=AssertionError("pending sample must fence raw runtime")):
            with self.assertRaisesRegex(runtime.Refused, "bound feedback workflow"):
                runtime.apply(derived, self.state_path, plan, observations, config, "raw-next", history=history)
            other_feedback = self.root / "other-feedback.json"
            atomic(other_feedback, initial)
            with self.assertRaisesRegex(runtime.Refused, "feedback binding changed"):
                runtime.apply_with_feedback(other_feedback, registry, self.state_path, plan, observations,
                                            config, "other-store", finalize=True)
            renamed_state = self.root / "renamed-state.json"
            atomic(renamed_state, current)
            with self.assertRaisesRegex(runtime.Refused, "feedback binding changed"):
                runtime.apply(derived, renamed_state, plan, observations, config, "renamed-state", history=history)
        self.assertFalse((self.root / "operations/raw-next").exists())
        with redirect_stdout(io.StringIO()):
            runtime.main(argv)
        self.assertEqual(finalizer.load_feedback(self.root / "feedback.json")["generation"], 1)
        # Once configured, the same runtime journal continues requiring the
        # feedback entry point even when there is no outstanding sample.
        with self.assertRaisesRegex(runtime.Refused, "bound feedback workflow"):
            runtime.apply(derived, self.state_path, plan, observations, config, "raw-after-learning", history=history)

    def test_standalone_finalize_can_finish_the_exact_pending_runtime_result(self):
        import rebalance_finalize as finalizer
        argv, _, _, _ = self.feedback_cli_case()
        with patch.object(finalizer.memory, "record_result", side_effect=memory.Refused("synthetic")):
            with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                runtime.main(argv)
        completed = json.loads((self.root / "operations/cli-feedback/result.json").read_text())
        altered = copy.deepcopy(completed)
        altered["measurements"][0]["duration_ms"] += 1
        with self.assertRaisesRegex(finalizer.Refused, "durable runtime result"):
            finalizer.commit(self.root / "feedback.json", self.plan, altered)
        self.assertEqual(finalizer.commit(self.root / "feedback.json", self.plan, completed)["generation"], 1)
        self.assertFalse(finalizer.pending_path(self.root / "feedback.json").exists())

    def test_consumed_proposal_provenance_survives_commit_and_replay(self):
        proposal = self.proposer_result()
        result = runtime.apply(self.registry, self.state_path, self.plan, self.observations, self.config, "ai-canary",
                               now=1, validator=lambda *a, **k: {}, history=self.history,
                               replanner=lambda *a: None, clock=lambda: 1, proposal_result=proposal)
        self.assertEqual(result["proposer"]["result_digest"], digest(proposal))
        self.assertEqual(result["proposer"]["job_id"], "job-proposal")
        self.assertEqual(result["measurements"][0]["duration_ms"], 1.0)
        self.assertEqual(runtime.apply(self.registry, self.state_path, self.plan, {}, self.config, "ai-canary",
                                       proposal_result=proposal), result)
        changed = copy.deepcopy(proposal); changed["model_id"] = "different-model"
        with self.assertRaisesRegex(runtime.Refused, "provenance changed"):
            runtime.apply(self.registry, self.state_path, self.plan, {}, self.config, "ai-canary", proposal_result=changed)

    def test_consumed_proposal_cannot_change_the_plan_or_skip_freshness(self):
        proposal = self.proposer_result()
        proposal["plan"]["expires_at_epoch"] += 1
        with self.assertRaisesRegex(runtime.Refused, "Proposer plan"):
            runtime.apply(self.registry, self.state_path, self.plan, self.observations, self.config, "ai-forged",
                          proposal_result=proposal)
        original = runtime.call_owner
        runtime.call_owner = lambda *args: self.fail("stale AI result must not call owner")
        try:
            with self.assertRaisesRegex(runtime.Refused, "Plan expired"):
                runtime.apply(self.registry, self.state_path, self.plan, self.observations, self.config, "ai-stale",
                              now=100_001, proposal_result=self.proposer_result())
        finally:
            runtime.call_owner = original

    def test_consumed_proposal_is_bound_to_crash_recovery(self):
        proposal = self.proposer_result()
        self.crash_before_phase("ai-crash", "stage", proposal)
        with self.assertRaisesRegex(runtime.Refused, "provenance changed"):
            runtime.apply(self.registry, self.state_path, self.plan, {}, self.config, "ai-crash",
                          recover=True, abort=True, now=100_001)
        result = runtime.apply(self.registry, self.state_path, self.plan, {}, self.config, "ai-crash",
                               recover=True, abort=True, now=100_001, proposal_result=proposal)
        self.assertEqual(result["proposer"]["result_digest"], digest(proposal))
        self.assertEqual(runtime.apply(self.registry, self.state_path, self.plan, {}, self.config, "ai-crash",
                                      proposal_result=proposal), result)

    def test_lifecycle_commits_canary_and_preserves_semantic_context(self):
        result=runtime.apply(self.registry,self.state_path,self.plan,self.observations,self.config,"canary-1",now=1.0,
                             validator=lambda registry,state,observations,placements,now=None: {"ok":True},
                             history=self.history,replanner=lambda *args: None,clock=lambda:1.0)
        self.assertEqual(result["status"],"COMPLETE")
        self.assertEqual([r["phase"] for r in result["receipts"]],["observe","reserve","stage","verify","commit"])
        after=json.loads(self.state_path.read_text())
        self.assertEqual(after["placements"]["work:canary"]["host_uid"],"host:b")
        self.assertEqual(after["semantic_context"],self.state["semantic_context"])
        replay=runtime.apply(self.registry,self.state_path,self.plan,self.observations,self.config,"canary-1",now=1.0,
                             validator=lambda *args, **kwargs: {"ok":True},history=self.history,replanner=lambda *args: None,clock=lambda:1.0)
        self.assertEqual(replay,result)

    def test_complete_replay_revalidates_its_durable_commit_release_proof(self):
        runtime.apply(self.registry, self.state_path, self.plan, self.observations, self.config, "commit-proof",
                      now=1, validator=lambda *a, **k: {}, history=self.history,
                      replanner=lambda *a: None, clock=lambda: 1)
        receipt_path = self.root / "operations/commit-proof/commit.json"
        receipt = json.loads(receipt_path.read_text())
        original_receipt = copy.deepcopy(receipt)
        receipt.update(state="UNKNOWN", reservation_active=True)
        atomic(receipt_path, receipt)
        with self.assertRaisesRegex(runtime.Refused, "commit lacks terminal reservation release proof"):
            runtime.apply(self.registry, self.state_path, self.plan, {}, self.config, "commit-proof",
                          now=2, history=self.history)
        request_path = receipt_path.with_name("commit.request.json")
        original_request = json.loads(request_path.read_text())
        for field, wrong in (("fence", 999), ("operation", "other-op"), ("phase", "observe")):
            with self.subTest(field=field):
                request, receipt = copy.deepcopy(original_request), copy.deepcopy(original_receipt)
                request[field] = receipt[field] = wrong
                atomic(request_path, request); atomic(receipt_path, receipt)
                with self.assertRaisesRegex(runtime.Refused, "differs from original intent"):
                    runtime.apply(self.registry, self.state_path, self.plan, {}, self.config, "commit-proof",
                                  now=2, history=self.history)

    def test_rejects_non_canary_before_adapter(self):
        self.plan["moves"][0]["workload_uid"]="work:other"
        self.plan["moves"][0]["source"]=self.state["placements"]["work:other"]
        self.plan["moves"][0]["target"]={"host_uid":"host:b","gpu_uuid":None,"profile_uid":"p1"}
        self.plan["placements"]["work:other"]=self.plan["moves"][0]["target"]
        self.plan["placements"]["work:canary"]=self.state["placements"]["work:canary"]
        self.plan["plan_digest"]=digest({k:v for k,v in self.plan.items() if k!="plan_digest"})
        with self.assertRaises(runtime.Refused):
            runtime.apply(self.registry,self.state_path,self.plan,self.observations,self.config,"canary-2",now=1.0,
                          validator=lambda *args, **kwargs: {"ok":True})

    def test_rejects_adapter_byte_change(self):
        self.adapter.write_text(adapter_source()+"# changed\\n")
        with self.assertRaises(runtime.Refused):
            runtime.apply(self.registry,self.state_path,self.plan,self.observations,self.config,"canary-3",now=1.0,
                          validator=lambda *args, **kwargs: {"ok":True})

    def test_stage_failure_rolls_back_without_state_commit(self):
        calls=[]
        original=runtime.call_owner
        def owner(adapter, request_path, request):
            calls.append(request["phase"])
            if request["phase"] == "stage":
                raise runtime.Refused("synthetic stage failure")
            return {"schema":"omc-rebalance-owner-result/1","operation":request["operation"],"fence":request["fence"],
                    "phase":request["phase"],"idempotency_key":request["idempotency_key"],"plan_digest":request["plan_digest"],
                    "adapter_uid":request["adapter_uid"],"workload_uid":request["workload_uid"],"target":request["target"],"status":"OK",**rollback_proof(request)}
        runtime.call_owner=owner
        try:
            with self.assertRaises(runtime.Refused):
                runtime.apply(self.registry,self.state_path,self.plan,self.observations,self.config,"canary-4",now=1.0,
                              validator=lambda *args, **kwargs: {"ok":True},history=self.history,replanner=lambda *args: None,clock=lambda:1.0)
        finally:
            runtime.call_owner=original
        self.assertEqual(calls,["observe","reserve","stage","rollback"])
        self.assertEqual(json.loads(self.state_path.read_text()),self.state)
        terminal=json.loads((self.root / "operations" / "canary-4" / "result.json").read_text())
        self.assertEqual(terminal["status"],"ROLLED_BACK")

    def test_unconfirmed_rollback_keeps_operation_unresolved_and_blocks_next(self):
        owner = runtime.call_owner
        phases = []
        def uncertain(adapter, request_path, request):
            phases.append(request["phase"])
            if request["phase"] == "stage":
                raise runtime.Refused("stage failed")
            result = owner(adapter, request_path, request)
            if request["phase"] == "rollback":
                result.update(state="UNKNOWN", reservation_active=True)
            return result
        with patch.object(runtime, "call_owner", side_effect=uncertain):
            with self.assertRaisesRegex(runtime.Refused, "reservation release proof"):
                runtime.apply(self.registry, self.state_path, self.plan, self.observations, self.config, "uncertain-rollback",
                              now=1, validator=lambda *a, **k: {}, history=self.history,
                              replanner=lambda *a: None, clock=lambda: 1)
            with self.assertRaisesRegex(runtime.Refused, "Resolve prior operation"):
                runtime.apply(self.registry, self.state_path, self.plan, self.observations, self.config, "after-uncertain",
                              now=1, validator=lambda *a, **k: {}, history=self.history,
                              replanner=lambda *a: None, clock=lambda: 1)
        self.assertEqual(phases, ["observe", "reserve", "stage", "rollback"])
        directory = self.root / "operations/uncertain-rollback"
        self.assertFalse((directory / "result.json").exists())
        self.assertFalse((directory / "rollback.json").exists())
        self.assertTrue((directory / "rollback-failed.json").exists())

    def test_unconfirmed_commit_keeps_operation_unresolved_and_never_rolls_back(self):
        owner = runtime.call_owner
        phases = []
        def uncertain(adapter, request_path, request):
            phases.append(request["phase"])
            result = owner(adapter, request_path, request)
            if request["phase"] == "commit":
                result.update(state="UNKNOWN", reservation_active=True)
            return result
        with patch.object(runtime, "call_owner", side_effect=uncertain):
            with self.assertRaisesRegex(runtime.Refused, "commit lacks terminal reservation release proof"):
                runtime.apply(self.registry, self.state_path, self.plan, self.observations, self.config, "uncertain-commit",
                              now=1, validator=lambda *a, **k: {}, history=self.history,
                              replanner=lambda *a: None, clock=lambda: 1)
            with self.assertRaisesRegex(runtime.Refused, "Resolve prior operation"):
                runtime.apply(self.registry, self.state_path, self.plan, self.observations, self.config, "after-uncertain-commit",
                              now=1, validator=lambda *a, **k: {}, history=self.history,
                              replanner=lambda *a: None, clock=lambda: 1)
        directory = self.root / "operations/uncertain-commit"
        self.assertEqual(phases, ["observe", "reserve", "stage", "verify", "commit"])
        self.assertTrue((directory / "commit.request.json").exists())
        self.assertFalse((directory / "commit.json").exists())
        self.assertFalse((directory / "result.json").exists())
        self.assertFalse((directory / "rollback.request.json").exists())

    def test_required_canonical_preflight_rejects_legacy_registration_before_capture(self):
        registration = {"schema": canonical_readset.REGISTRATION_SCHEMA}
        registry = {"policy": {"require_canonical_readset": True},
                    "canonical_readset_registration": registration, "canonical_readset_binding": {}}
        with patch.object(canonical_readset, "recapture_binding", side_effect=AssertionError("legacy capture forbidden")):
            with self.assertRaisesRegex(runtime.Refused, "dependency-pinned"):
                runtime.canonical_preflight(registry, self.state["semantic_context"])

    def test_canonical_drift_after_reserve_still_runs_bounded_rollback(self):
        context = self.state["semantic_context"]
        registration = {"schema": canonical_readset.REGISTRATION_SCHEMA, "owner_root": str(self.root),
                        "launcher_path": self.adapter.name,
                        "launcher_sha256": hashlib.sha256(self.adapter.read_bytes()).hexdigest(),
                        "arguments": ["export"], "timeout_seconds": 5}
        config, schema, exporter = self.root / "export-config.json", self.root / "schema.json", self.root / "export-runtime"
        config.write_text(json.dumps({"schemaPath": "schema.json", "readSet": [{"schemaVersion": "hswm:v2", "lineageId": "lineage:test", "atomUid": "atom:test", "revisionId": 1}], "semanticContextDigest": digest(context)}))
        schema.write_text('{"schema":"fixed"}')
        exporter.write_text("fixed exporter")
        manifest = self.root / "closure.json"
        atomic(manifest, {"schema": canonical_readset.DEPENDENCY_MANIFEST_SCHEMA,
                          "config_path": config.name, "schema_path": schema.name,
                          "files": [{"path": path.name, "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                                     "size_bytes": path.stat().st_size} for path in (config, schema, exporter)]})
        registration.update(schema=canonical_readset.REGISTRATION_PINNED_SCHEMA,
                            dependency_manifest_path=manifest.name,
                            dependency_manifest_sha256=hashlib.sha256(manifest.read_bytes()).hexdigest())
        exported = {"schema": canonical_readset.EXPORT_SCHEMA, "status": "VERIFIED_READ_ONLY",
                    "scope": canonical_readset.SCOPE, "execution_authority": "NOT_CONNECTED",
                    "semantic_context_digest": digest(context),
                    "canonical": {"schema_version": "hswm:v2", "lineage_id": "lineage:test", "state_revision": 1,
                                  "state_digest": "sha256:" + "a" * 64},
                    "atoms": [{"schema_version": "hswm:v2", "lineage_id": "lineage:test", "atom_uid": "atom:test",
                               "revision_id": 1, "content_sha256": "sha256:" + "b" * 64}]}
        def stable_export(*args, **kwargs):
            return type("Result", (), {"returncode": 0, "stdout": json.dumps(exported), "stderr": ""})()
        binding = canonical_readset.capture(registration, context, runner=stable_export)
        self.registry = {"registry": "passed through", "policy": {"require_canonical_readset": True},
                         "canonical_readset_registration": registration, "canonical_readset_binding": binding}
        self.plan = self.make_plan()
        calls, captures = [], {"count": 0}
        original_capture, original_owner = canonical_readset.capture, runtime.call_owner
        changed = copy.deepcopy(binding); changed["export"]["atoms"][0]["content_sha256"] = "sha256:" + "c" * 64
        changed["export_digest"] = digest(changed["export"])
        def capture_with_drift(*args, **kwargs):
            captures["count"] += 1
            return binding if captures["count"] <= 3 else changed
        def owner(adapter, request_path, request):
            calls.append(request["phase"])
            return original_owner(adapter, request_path, request)
        canonical_readset.capture, runtime.call_owner = capture_with_drift, owner
        try:
            with self.assertRaisesRegex(runtime.Refused, "differs"):
                runtime.apply(self.registry, self.state_path, self.plan, self.observations, self.config, "canonical-drift", now=1.0,
                              validator=lambda *args, **kwargs: {"ok": True}, history=self.history,
                              replanner=lambda *args: None, clock=lambda: 1.0)
        finally:
            canonical_readset.capture, runtime.call_owner = original_capture, original_owner
        self.assertEqual(calls, ["observe", "reserve", "rollback"])
        terminal = json.loads((self.root / "operations" / "canonical-drift" / "result.json").read_text())
        self.assertEqual(terminal["status"], "ROLLED_BACK")
        self.assertEqual(json.loads(self.state_path.read_text()), self.state)

    def test_disk_move_requires_owner_lease_and_verified_write_before_commit(self):
        disk = {"pool_uid": "pool:bulk", "growth_bytes": 8192}
        self.plan["metrics"]["disk"] = {"requirements": {"work:canary": disk}}
        self.plan["plan_digest"] = digest({k:v for k,v in self.plan.items() if k != "plan_digest"})
        cases = [
            ("legacy", ["observe"]),
            ("short", ["observe", "reserve", "rollback"]),
            ("unfenced", ["observe", "reserve", "rollback"]),
            ("wrong-pool", ["observe", "reserve", "stage", "verify", "rollback"]),
            ("wrong-lease", ["observe", "reserve", "stage", "verify", "rollback"]),
            ("complete", list(runtime.PHASES)),
        ]
        for case, expected in cases:
            calls = []
            def owner(adapter, path, request):
                phase = request["phase"]
                self.assertEqual(request["disk_requirement"], disk)
                calls.append(phase)
                answer = {key: request[key] for key in ("operation", "fence", "phase", "idempotency_key",
                                                        "plan_digest", "adapter_uid", "workload_uid", "target")}
                answer.update(schema="omc-rebalance-owner-result/1", status="OK", **rollback_proof(request))
                if phase == "observe" and case != "legacy":
                    answer["disk_reservation_protocol"] = 1
                if phase == "reserve":
                    answer["disk_reservation"] = {**disk, "growth_bytes": 1 if case == "short" else 8192,
                                                  "source_writes_fenced": case != "unfenced",
                                                  "reservation_id": "lease:bulk"}
                if phase == "verify":
                    answer["disk_write_verification"] = {"verified": True,
                        "pool_uid": "root" if case == "wrong-pool" else "pool:bulk",
                        "reservation_id": "other" if case == "wrong-lease" else "lease:bulk"}
                if phase == "commit":
                    answer["measurements"] = [{"workload_uid": "work:canary", "duration_ms": 1, "verified": True}]
                return answer
            args = (self.registry, self.state_path, self.plan, self.observations, self.config, case)
            kwargs = dict(now=1, validator=lambda *a, **kw: {}, history=self.history,
                          replanner=lambda *a: None, clock=lambda: 1)
            with self.subTest(case=case), patch.object(runtime, "call_owner", side_effect=owner):
                if case == "complete":
                    self.assertEqual(runtime.apply(*args, **kwargs)["status"], "COMPLETE")
                    self.assertEqual(runtime.apply(*args, recover=True, **kwargs)["status"], "COMPLETE")
                else:
                    with self.assertRaises(runtime.Refused):
                        runtime.apply(*args, **kwargs)
                    self.assertEqual(json.loads(self.state_path.read_text()), self.state)
                self.assertEqual(calls, expected)

    def test_configured_memory_requires_reserve_ack_before_stage_or_cas(self):
        identity={"workload_uid":"work:canary","workload_revision":"r1","profile_uid":"p1",
                  "runtime_identity":"runtime-1","hardware_identity":"sha256:"+"a"*64,
                  "semantic_context_digest":"sha256:"+"b"*64,"source_pins":{"owner":"sha256:"+"c"*64}}
        domain={"uid":"ram:host:b","kind":"RAM"}
        prediction={"host_memory_bytes":10,"gpu_memory_bytes":0,"status":"CONFIGURED",
                    "domains":[{"identity":identity,"domain":domain,"owner_minimum_bytes":10}]}
        self.registry["memory_history"] = memory.empty_history()
        self.plan["registry_digest"] = digest(self.registry)
        self.plan["metrics"]["memory_predictions"] = {"work:canary":prediction}
        self.plan["memory_history_digest"] = digest(self.registry["memory_history"])
        self.plan["plan_digest"] = digest({k:v for k,v in self.plan.items() if k != "plan_digest"})
        calls=[]; original=runtime.call_owner
        def owner(adapter, request_path, request):
            calls.append(request["phase"])
            return {"schema":"omc-rebalance-owner-result/1","operation":request["operation"],"fence":request["fence"],
                    "phase":request["phase"],"idempotency_key":request["idempotency_key"],"plan_digest":request["plan_digest"],
                    "adapter_uid":request["adapter_uid"],"workload_uid":request["workload_uid"],"target":request["target"],"status":"OK",**rollback_proof(request)}
        runtime.call_owner=owner
        try:
            with self.assertRaisesRegex(runtime.Refused, "memory reservation"):
                runtime.apply(self.registry,self.state_path,self.plan,self.observations,self.config,"memory-missing",now=1,
                              validator=lambda *a,**k:{},history=self.history,replanner=lambda *a:None,clock=lambda:1)
        finally:
            runtime.call_owner=original
        self.assertEqual(calls,["observe","reserve","rollback"])
        self.assertEqual(json.loads(self.state_path.read_text()),self.state)
        request=json.loads((self.root / "operations" / "memory-missing" / "reserve.request.json").read_text())
        self.assertEqual(request["memory_requirement"], {key:prediction[key] for key in ("host_memory_bytes","gpu_memory_bytes","domains")})

    def test_owner_peak_roundtrip_raises_next_memory_requirement(self):
        identity={"workload_uid":"work:canary","workload_revision":"r1","profile_uid":"p1",
                  "runtime_identity":"runtime-1","hardware_identity":"sha256:"+"a"*64,
                  "semantic_context_digest":"sha256:"+"b"*64,"source_pins":{"owner":"sha256:"+"c"*64}}
        domain={"uid":"ram:host:b","kind":"RAM"}
        prediction={"host_memory_bytes":10,"gpu_memory_bytes":0,"status":"CONFIGURED",
                    "domains":[{"identity":identity,"domain":domain,"owner_minimum_bytes":10}]}
        history=memory.empty_history()
        for index, peak in enumerate((20, 30, 40)):
            history=memory.record(history, {"schema":memory.OUTCOME_SCHEMA,"outcome_id":"trusted-"+str(index),"verified":True,
                "evidence_digest":"sha256:"+"d"*64,"identity":identity,"domain":domain,"completion":"COMPLETE",
                "peak":{"kind":"PEAK","bytes":peak,"source":"OWNER_CGROUP_MEMORY_PEAK"}})
        self.registry["memory_history"] = history
        self.plan["registry_digest"] = digest(self.registry)
        self.plan["metrics"]["memory_predictions"] = {"work:canary":prediction}
        self.plan["memory_history_digest"] = digest(history)
        self.plan["plan_digest"] = digest({k:v for k,v in self.plan.items() if k != "plan_digest"})
        result=runtime.apply(self.registry,self.state_path,self.plan,self.observations,self.config,"memory-roundtrip",now=1,
                             validator=lambda *a,**k:{},history=self.history,replanner=lambda *a:None,clock=lambda:1)
        self.assertEqual(result["memory_peaks"][0]["bytes"],200)
        self.assertEqual(result['receipts'][1]['memory_reservation']['host_memory_bytes'], 200)
        recorded=memory.record_result(history,self.plan,result)
        self.assertEqual(memory.estimate(recorded,identity,domain,10)["required_bytes"],200)

    def test_owner_peak_outside_reservation_blocks_cas_and_blind_rollback(self):
        identity={"workload_uid":"work:canary","workload_revision":"r1","profile_uid":"p1",
                  "runtime_identity":"runtime-1","hardware_identity":"sha256:"+"a"*64,
                  "semantic_context_digest":"sha256:"+"b"*64,"source_pins":{"owner":"sha256:"+"c"*64}}
        self.registry['memory_history'] = memory.empty_history()
        self.plan['registry_digest'] = digest(self.registry)
        self.plan['memory_history_digest'] = digest(self.registry['memory_history'])
        self.plan['metrics']['memory_predictions'] = {'work:canary': {
            'host_memory_bytes': 10, 'gpu_memory_bytes': 0, 'status': 'CONFIGURED',
            'domains': [{'identity': identity, 'domain': {'uid': 'ram:host:b', 'kind': 'RAM'}, 'owner_minimum_bytes': 10}]}}
        self.plan['plan_digest'] = digest({k:v for k,v in self.plan.items() if k != 'plan_digest'})
        self.adapter.write_text(adapter_source().replace('"bytes":200', '"bytes":201'))
        self.config['adapters']['host:b']['sha256'] = hashlib.sha256(self.adapter.read_bytes()).hexdigest()
        with self.assertRaisesRegex(runtime.Refused, 'peak exceeds'):
            runtime.apply(self.registry,self.state_path,self.plan,self.observations,self.config,'bad-peak',now=1,
                          validator=lambda *a,**k:{},history=self.history,replanner=lambda *a:None,clock=lambda:1)
        self.assertEqual(json.loads(self.state_path.read_text()), self.state)
        op = self.root / 'operations' / 'bad-peak'
        self.assertTrue((op / 'commit.json').exists())
        self.assertFalse((op / 'result.json').exists())
        self.assertFalse((op / 'rollback.request.json').exists())

    def test_hswm_pin_drift_before_stage_rolls_back_without_state_mutation(self):
        # The native bridge owns source pinning.  This runtime test exercises
        # its phase boundary: a fast recheck that detects a changed binding
        # before stage must leave the canonical placement untouched.
        phases=[]; original_preflight, original_check = runtime.hswm_preflight, runtime.hswm_phase_check
        runtime.hswm_preflight=lambda registry, context: {"binding":{"test":"pinned"},"checkout":"/direct"}
        calls={"count":0}
        def check(binding, context):
            calls["count"] += 1
            if calls["count"] >= 3:
                raise runtime.Refused("HSWM binding source changed")
        runtime.hswm_phase_check=check
        original=runtime.call_owner
        def owner(adapter, request_path, request):
            phases.append(request["phase"])
            return {"schema":"omc-rebalance-owner-result/1","operation":request["operation"],"fence":request["fence"],
                    "phase":request["phase"],"idempotency_key":request["idempotency_key"],"plan_digest":request["plan_digest"],
                    "adapter_uid":request["adapter_uid"],"workload_uid":request["workload_uid"],"target":request["target"],"status":"OK",**rollback_proof(request)}
        runtime.call_owner=owner
        try:
            with self.assertRaisesRegex(runtime.Refused, "source changed"):
                runtime.apply(self.registry,self.state_path,self.plan,self.observations,self.config,"hswm-drift",now=1,
                              validator=lambda *a,**k:{},history=self.history,replanner=lambda *a:None,clock=lambda:1)
        finally:
            runtime.call_owner=original; runtime.hswm_preflight=original_preflight; runtime.hswm_phase_check=original_check
        self.assertEqual(phases,["observe","reserve","rollback"])
        self.assertEqual(json.loads(self.state_path.read_text()),self.state)

    def test_expiry_after_reserve_still_calls_fenced_rollback_without_cas(self):
        phases=[]; original=runtime.call_owner
        def owner(adapter, request_path, request):
            phases.append(request["phase"])
            return {"schema":"omc-rebalance-owner-result/1","operation":request["operation"],"fence":request["fence"],
                    "phase":request["phase"],"idempotency_key":request["idempotency_key"],"plan_digest":request["plan_digest"],
                    "adapter_uid":request["adapter_uid"],"workload_uid":request["workload_uid"],"target":request["target"],"status":"OK",**rollback_proof(request)}
        ticks=iter((1, 1, 10_001))
        runtime.call_owner=owner
        try:
            with self.assertRaisesRegex(runtime.Refused, "Plan expired"):
                runtime.apply(self.registry,self.state_path,self.plan,self.observations,self.config,"expired-cleanup",now=1,
                              validator=lambda *a,**k:{},history=self.history,replanner=lambda *a:None,
                              clock=lambda:next(ticks))
        finally:
            runtime.call_owner=original
        self.assertEqual(phases,["observe","reserve","rollback"])
        self.assertEqual(json.loads(self.state_path.read_text()),self.state)

    def test_ambiguous_commit_never_rolls_back_or_starts_new_operation(self):
        calls=[]; original=runtime.call_owner
        def owner(adapter, request_path, request):
            calls.append(request["phase"])
            if request["phase"] == "commit": raise subprocess.TimeoutExpired("owner", 1)
            return {"schema":"omc-rebalance-owner-result/1","operation":request["operation"],"fence":request["fence"],"phase":request["phase"],"idempotency_key":request["idempotency_key"],"plan_digest":request["plan_digest"],"adapter_uid":request["adapter_uid"],"workload_uid":request["workload_uid"],"target":request["target"],"status":"OK",**rollback_proof(request)}
        runtime.call_owner=owner
        try:
            with self.assertRaises(subprocess.TimeoutExpired): runtime.apply(self.registry,self.state_path,self.plan,self.observations,self.config,"ambiguous",now=1,validator=lambda *a,**k:{},history=self.history,replanner=lambda *a:None,clock=lambda:1)
            with self.assertRaises(runtime.Refused): runtime.apply(self.registry,self.state_path,self.plan,self.observations,self.config,"new-op",now=1,validator=lambda *a,**k:{},history=self.history,replanner=lambda *a:None,clock=lambda:1)
        finally: runtime.call_owner=original
        self.assertEqual(calls,["observe","reserve","stage","verify","commit"])

    def crash_before_phase(self, operation, phase, proposal_result=None):
        original = runtime.call_owner
        def owner(adapter, request_path, request):
            if request["phase"] == phase:
                raise KeyboardInterrupt("simulated process death")
            return original(adapter, request_path, request)
        runtime.call_owner = owner
        try:
            with self.assertRaises(KeyboardInterrupt):
                runtime.apply(self.registry, self.state_path, self.plan, self.observations, self.config, operation,
                              now=1, validator=lambda *a, **k: {}, history=self.history,
                              replanner=lambda *a: None, clock=lambda: 1, proposal_result=proposal_result)
        finally:
            runtime.call_owner = original

    def test_crashed_precommit_can_abort_after_expiry_and_readset_drift(self):
        self.crash_before_phase("crashed", "stage")
        # Recovery does not reinterpret stale/new telemetry or issue admission.
        def forbidden(*args, **kwargs):
            self.fail("cleanup must not readmit placement")
        original = runtime.canonical_preflight
        runtime.canonical_preflight = forbidden
        try:
            result = runtime.apply(self.registry, self.state_path, self.plan, {}, self.config, "crashed",
                                   recover=True, abort=True, now=100_001, validator=forbidden, replanner=forbidden)
        finally:
            runtime.canonical_preflight = original
        self.assertEqual(result["status"], "ROLLED_BACK")
        self.assertEqual(result["receipts"][0]["phase"], "rollback")
        self.assertEqual(result["fence"], 1)
        self.assertEqual(json.loads(self.state_path.read_text()), self.state)
        replay = runtime.apply(self.registry, self.state_path, self.plan, {}, self.config, "crashed",
                               recover=True, abort=True, now=100_002)
        self.assertEqual(replay, result)

    def test_observe_only_crash_aborts_without_an_owner_reservation(self):
        self.crash_before_phase("observe-crash", "observe")
        original = runtime.call_owner
        runtime.call_owner = lambda *args: self.fail("no reservation was requested")
        try:
            result = runtime.apply(self.registry, self.state_path, self.plan, {}, self.config, "observe-crash",
                                   recover=True, abort=True, now=100_001)
        finally:
            runtime.call_owner = original
        self.assertEqual(result["recovery"], "NO_RESERVATION_REQUESTED")
        self.assertEqual(result["receipts"], [])
        self.assertEqual(json.loads(self.state_path.read_text()), self.state)

    def test_observe_rejection_does_not_request_nonexistent_lease_rollback(self):
        original = runtime.call_owner
        calls = []
        def reject(adapter, path, request):
            calls.append(request["phase"])
            raise runtime.Refused("observation unavailable")
        runtime.call_owner = reject
        try:
            with self.assertRaisesRegex(runtime.Refused, "observation unavailable"):
                runtime.apply(self.registry, self.state_path, self.plan, self.observations, self.config, "observe-fail",
                              now=1, validator=lambda *a, **k: {}, history=self.history,
                              replanner=lambda *a: None, clock=lambda: 1)
        finally:
            runtime.call_owner = original
        self.assertEqual(calls, ["observe"])
        self.assertEqual(json.loads((self.root / "operations/observe-fail/result.json").read_text())["status"], "ROLLED_BACK")

    def test_missing_reserve_request_with_later_phase_cannot_claim_no_effect(self):
        self.crash_before_phase("incomplete-journal", "stage")
        (self.root / "operations/incomplete-journal/reserve.request.json").unlink()
        with self.assertRaisesRegex(runtime.Refused, "journal lacks"):
            runtime.apply(self.registry, self.state_path, self.plan, {}, self.config, "incomplete-journal",
                          recover=True, abort=True, now=100_001)
        self.assertFalse((self.root / "operations/incomplete-journal/result.json").exists())

    def test_abort_rejects_commit_intent_even_when_receipt_missing(self):
        self.crash_before_phase("commit-crashed", "commit")
        with self.assertRaisesRegex(runtime.Refused, "rollback is forbidden"):
            runtime.apply(self.registry, self.state_path, self.plan, {}, self.config, "commit-crashed",
                          recover=True, abort=True, now=100_001)
        self.assertFalse((self.root / "operations/commit-crashed/rollback.request.json").exists())

    def test_abort_rejects_changed_fence(self):
        self.crash_before_phase("changed-fence", "stage")
        atomic(self.root / "fence.json", {"schema": "omc-rebalance-fence/1", "value": 2})
        with self.assertRaisesRegex(runtime.Refused, "fence changed"):
            runtime.apply(self.registry, self.state_path, self.plan, {}, self.config, "changed-fence",
                          recover=True, abort=True, now=100_001)
        self.assertFalse((self.root / "operations/changed-fence/rollback.request.json").exists())

    def test_abort_rechecks_durable_receipt_target(self):
        self.crash_before_phase("wrong-receipt", "stage")
        op_dir = self.root / "operations/wrong-receipt"
        receipt = json.loads((op_dir / "reserve.json").read_text())
        receipt.update(phase="rollback", idempotency_key="wrong-receipt:rollback", target={"host_uid": "wrong"})
        atomic(op_dir / "rollback.json", receipt)
        with self.assertRaisesRegex(runtime.Refused, "receipt mismatch"):
            runtime.apply(self.registry, self.state_path, self.plan, {}, self.config, "wrong-receipt",
                          recover=True, abort=True, now=100_001)
        self.assertEqual(json.loads(self.state_path.read_text()), self.state)

    def test_operation_key_is_validated_before_disk_replay(self):
        with self.assertRaisesRegex(runtime.Refused, "operation key"):
            runtime.apply(self.registry, self.state_path, self.plan, {}, self.config, "../../outside")

    def test_committed_receipt_recovers_expired_state_without_reissuing_effects(self):
        original = runtime.persist
        def persist(path, value):
            if path.name == "prepared-result.json":
                raise KeyboardInterrupt("crash after owner commit before local state CAS")
            return original(path, value)
        runtime.persist = persist
        try:
            with self.assertRaises(KeyboardInterrupt):
                runtime.apply(self.registry, self.state_path, self.plan, self.observations, self.config, "committed-crash",
                              now=1, validator=lambda *a, **k: {}, history=self.history,
                              replanner=lambda *a: None, clock=lambda: 1)
        finally:
            runtime.persist = original
        self.assertEqual(json.loads(self.state_path.read_text()), self.state)
        def forbidden(*args, **kwargs):
            self.fail("committed recovery must only replay already durable evidence")
        original_owner, original_preflight = runtime.call_owner, runtime.canonical_preflight
        runtime.call_owner = runtime.canonical_preflight = forbidden
        try:
            result = runtime.apply(self.registry, self.state_path, self.plan, self.observations, self.config, "committed-crash",
                                   recover=True, now=100_001, validator=forbidden, replanner=forbidden,
                                   history=self.history, clock=lambda: 100_001)
        finally:
            runtime.call_owner, runtime.canonical_preflight = original_owner, original_preflight
        self.assertEqual(result["status"], "COMPLETE")
        after = json.loads(self.state_path.read_text())
        self.assertEqual(after["generation"], 1)
        self.assertEqual(after["semantic_context"], self.state["semantic_context"])

    def test_actual_core_revalidation_accepts_only_fresh_beneficial_plan(self):
        from tests.test_rebalance import NOW, cluster
        import rebalance
        registry, state, observations = cluster()
        registry["workloads"] = [registry["workloads"][0]]
        registry["workloads"][0]["transfer_bytes"] = 0
        registry["workloads"][0]["gpu_memory_bytes"] = 0
        for profile in registry["workloads"][0]["profiles"]:
            profile["runtime_identity"] = "worker-" + profile["profile_uid"]
            profile["memory_source_pins"] = {"owner": "sha256:" + "e" * 64}
        state["placements"] = {"work:a": state["placements"]["work:a"]}
        state["last_moved_at"] = {"work:a": 0.0}
        atomic(self.state_path, state)
        initial = rebalance.make_plan(registry, state, observations, now=NOW)
        target_prediction = initial["metrics"]["memory_predictions"]["work:a"]
        self.assertEqual(target_prediction["status"], "CONFIGURED")
        history = memory.empty_history()
        for index in range(3):
            item = target_prediction["domains"][0]
            history = memory.record(history, {"schema": memory.OUTCOME_SCHEMA, "outcome_id": "trusted-core-" + str(index),
                "verified": True, "evidence_digest": "sha256:" + "f" * 64, "identity": item["identity"],
                "domain": item["domain"], "completion": "COMPLETE",
                "peak": {"kind": "PEAK", "bytes": 120, "source": "OWNER_UMA_MEMORY_PEAK"}})
        registry["memory_history"] = history
        plan = rebalance.make_plan(registry, state, observations, now=NOW)
        self.assertEqual(plan["status"], "READY")
        cfg={"schema":"omc-rebalance-runtime-config/1","canary_workloads":["work:a"],"adapters":{"host:b":{"uid":"adapter:b","executable":str(self.adapter),"sha256":hashlib.sha256(self.adapter.read_bytes()).hexdigest(),"fencing":"MONOTONIC_ENFORCED"}}}
        result=runtime.apply(registry,self.state_path,plan,observations,cfg,"actual-core",now=NOW,clock=lambda:NOW)
        self.assertEqual(result["status"],"COMPLETE")
        updated = memory.record_result(history, plan, result)
        registry["memory_history"] = updated
        target_profile = next(profile for profile in registry["workloads"][0]["profiles"] if profile["host_uid"] == "host:b")
        next_requirement, _ = rebalance.memory_requirement(registry, registry["workloads"][0], target_profile)
        self.assertEqual(next_requirement["host_memory_bytes"], 200)


if __name__ == "__main__": unittest.main()
