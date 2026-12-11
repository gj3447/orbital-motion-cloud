import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from scripts import d04_resume as watch


class ResumeTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.checkpoint = self.root / "cursor.json"
        self.seed = self.root / "seed.json"
        self.catalog = self.root / "catalog.json"
        self.graph = self.root / "graph.jsonld"
        original_dir = self.root / "runs" / watch.ORIGINAL
        original_dir.mkdir(parents=True)
        (original_dir / "run.json").write_text(json.dumps({"run_id": watch.ORIGINAL, "status": "START_INTENT"}))
        self.inputs = {"owner": "one", "original": "intent", "campaign": "none", "graph": "g"}
        self.node = {"uid": watch.probe.HOST, "adapter": "cluster-job", "authority": "Dimension Walker",
                     "wsl_distribution": "OMC-CI", "python": "/usr/bin/python3", "python_sha256": "a"*64,
                     "policy_sha256": "b"*64, "ssh": ["registered"]}
        previous = {"scope": watch.SCOPE, "probesEnabled": True, "observedAt": "previous",
                    "loop": {"totalObservations": 14}, "observations": {}}
        self.seed.write_text(json.dumps(previous))
        self.sampling = self.start_patch(watch, "read_inputs", side_effect=lambda *_: (dict(self.inputs), self.node))
        self.start_patch(watch, "scoped_cursor", side_effect=lambda p: json.loads(p.read_bytes()))
        self.sample = self.start_patch(watch.loop, "run", side_effect=self.observe)
        self.queue_unchanged = self.start_patch(watch, "same_recovery_queue", return_value=True)
        self.digest = self.start_patch(watch.probe, "interpreter_digest", return_value="c"*64)
        self.now = self.start_patch(watch.time, "time", return_value=10000)

    def start_patch(self, target, name, **kwargs):
        p = patch.object(target, name, **kwargs)
        self.addCleanup(p.stop)
        return p.start()

    def observe(self, graph, name, *, probe, after):
        previous = json.loads(after.read_bytes())
        self.assertEqual(name, "d04")
        self.assertTrue(probe)
        return {**previous, "observedAt": "new", "loop": {"totalObservations": previous["loop"]["totalObservations"] + 1},
                "observations": {watch.OWNER_STEP: {"status": "WAITING", "reason": "WAITING_INTERPRETER_REVISION",
                                                    "evidence": {"observed_python_sha256": self.digest.return_value}}}}

    def cycle(self):
        return watch.cycle(self.checkpoint, self.catalog, self.graph, seed=self.seed, retry=True)

    def test_stable_timer_does_not_reset_cursor_or_submit_work(self):
        result = self.cycle()
        self.assertEqual((result["outcome"], result["totalObservations"]), ("WAITING_INTERPRETER_REVISION", 15))
        old_bytes = self.checkpoint.read_bytes()
        self.assertEqual(self.cycle(), result)
        self.assertEqual(self.checkpoint.read_bytes(), old_bytes)
        self.digest.assert_not_called()
        self.now.return_value += watch.IDENTITY_INTERVAL
        self.assertEqual(self.cycle()["totalObservations"], 15)
        self.digest.assert_called_once()
        self.sample.assert_called_once()
        self.now.return_value += watch.IDENTITY_INTERVAL
        self.digest.return_value = "d"*64
        self.assertEqual(self.cycle()["totalObservations"], 16)
        self.inputs["owner"] = "new"
        self.assertEqual(self.cycle()["totalObservations"], 17)

    def test_changed_rollout_obligations_resume_even_with_the_same_interpreter(self):
        self.assertEqual(self.cycle()["totalObservations"], 15)
        self.now.return_value += watch.IDENTITY_INTERVAL
        self.queue_unchanged.return_value = False
        result = self.cycle()
        self.assertEqual(result["totalObservations"], 16)
        self.assertEqual(result["outcome"], "WAITING_INTERPRETER_REVISION")
        self.queue_unchanged.assert_called_once()

    def test_unreadable_queue_preserves_cursor_until_a_verified_change(self):
        self.cycle()
        self.now.return_value += watch.IDENTITY_INTERVAL
        self.queue_unchanged.side_effect = [OSError("busy"), False]
        held = self.cycle()
        self.assertEqual((held["totalObservations"], held["queueCheckError"]), (15, "OSError"))
        self.now.return_value += watch.IDENTITY_INTERVAL
        resumed = self.cycle()
        self.assertEqual(resumed["totalObservations"], 16)
        self.assertNotIn("queueCheckError", resumed)

    def test_transient_retry_budget_survives_timer_and_event_reentry(self):
        with patch.object(watch, "next_step", side_effect=ValueError("owner unavailable")):
            self.assertEqual(self.cycle()["retries"], 0)
            self.cycle()
            self.sample.assert_called_once()
            for n in range(1, 4):
                self.now.return_value += watch.RETRY_INTERVAL + 1
                self.assertEqual(self.cycle()["retries"], n)
            self.now.return_value += watch.RETRY_INTERVAL + 1
            self.assertEqual(self.cycle()["retries"], 3)
            self.assertEqual(self.sample.call_count, 4)
            self.inputs["original"] = "owner-receipt"
            self.assertEqual(self.cycle()["retries"], 0)

    def test_no_reconcile_without_fresh_and_exact_binding(self):
        self.node["runner_sha256"] = "a"*64
        catalog = {"nodes": {watch.ALIAS: self.node}}
        directory = self.root / "runs" / watch.ORIGINAL
        directory.mkdir(parents=True, exist_ok=True)
        record = {"status": "START_INTENT", "run_id": watch.ORIGINAL}
        (directory/"run.json").write_text(json.dumps(record))
        evidence = {"owner_status_verified": True, "host_uid": watch.probe.HOST,
                    "enrolled_policy_sha256": self.node["policy_sha256"],
                    "observed_python_sha256": self.node["python_sha256"], "valid_until_epoch": self.now() + 30,
                    "request_review": {"requests": [{"run_id": watch.ORIGINAL, "native_recovery": {
                        "action": "RECONCILE_SAME_ID_ON_ENROLLED_OWNER", "original_request_sha256": watch.REQUEST}}]}}
        inputs = {"owner": watch.launch.digest(self.node), "original": watch.launch.digest(record)}
        def check(e):
            return watch.reconcile_original(self.catalog, inputs, {"status": "MATCH", "evidence": e})
        with patch.object(watch.launch,"load", side_effect=lambda p: catalog if p == self.catalog else json.loads(p.read_bytes())), \
                patch.object(watch.launch,"validate",side_effect=lambda c:c), \
                patch.object(watch.launch,"original_node",return_value=self.node), \
                patch.object(watch.owner_receipt,"from_record",return_value={"expected":{"request_sha256":watch.REQUEST}}), \
                patch.object(watch.cluster_owner,"reconcile",return_value={"status":"UNKNOWN"}) as read:
            self.assertEqual(check({**evidence,"valid_until_epoch":self.now()}), "RECHECK_OWNER_AND_INTENT")
            self.assertEqual(check({**evidence,"request_review":{"requests":[]}}), "REVIEW_ORIGINAL_BINDING")
            read.assert_not_called()
            self.assertEqual(check(evidence), "WAITING_ORIGINAL_TERMINATION")
            self.assertEqual(read.call_count, 1)
            self.assertEqual(json.loads((directory/"run.json").read_bytes()),record)
            self.assertFalse((directory/"stdout").exists())

    def test_native_output_publishes_only_with_confirmed_release(self):
        directory = self.root / "runs" / watch.ORIGINAL
        directory.mkdir(parents=True, exist_ok=True)
        expected = {"host_uid": watch.probe.HOST, "key": watch.ORIGINAL, "request_sha256": watch.REQUEST,
                    "policy_sha256": "b"*64, "python_sha256": "c"*64, "runner_sha256": "d"*64,
                    "input_sha256": "e"*64}
        binding = {"schema":"omc-native-request-binding/1","adapter":"cluster-job","expected":expected,"output_limit":8192}
        record = {"run_id":watch.ORIGINAL, "status":"START_INTENT", "node":"wsl",
                  "request":{"input_sha256":expected["input_sha256"]}, "native_request_binding":binding,
                  "plan":{"candidates":[{"node":"wsl","observation":{"owner_identity":{
                      k:expected[k] for k in ("host_uid","policy_sha256","runner_sha256","python_sha256")}}}]}}
        (directory/"run.json").write_text(json.dumps(record))
        response = {**expected,"status":"SUCCEEDED","returncode":0,"stdout":"verified output","stderr":""}
        with patch.object(watch.cluster_owner, "query", side_effect=lambda *_:dict(response)):
            with self.assertRaisesRegex(ValueError, "termination unconfirmed"):
                watch.reconcile_bound(self.node, record, directory, binding)
            self.assertFalse((directory/"stdout").exists())
            self.assertEqual(json.loads((directory/"run.json").read_bytes()),record)
            response["termination"] = {"confirmed":True,"cgroup_empty":True}
            response["missing_output_files"] = ["stderr"]
            self.assertEqual(watch.reconcile_bound(self.node, record, directory, binding), "OUTPUTS_UNCONFIRMED")
            self.assertFalse((directory/"stdout").exists())
            self.assertEqual(json.loads((directory/"run.json").read_bytes()), record)
            del response["missing_output_files"]
            self.assertEqual(watch.reconcile_bound(self.node, record, directory, binding),"SUCCEEDED")
        self.assertEqual((directory/"stdout").read_text(),"verified output")
        self.assertEqual(json.loads((directory/"run.json").read_bytes())["status"],"SUCCEEDED")

    def test_offline_handoff_requires_the_pretransport_binding_and_input(self):
        directory = self.root / "runs" / watch.ORIGINAL
        data = b"original input"
        expected = {"host_uid":watch.probe.HOST,"key":watch.ORIGINAL,"request_sha256":watch.REQUEST,
                    "input_sha256":watch.launch.sha(data)}
        binding = {"schema":"omc-native-request-binding/1","adapter":"cluster-job","expected":expected,"output_limit":8192}
        record = {"run_id":watch.ORIGINAL,"status":"SUCCEEDED","request":{"input_sha256":expected["input_sha256"]},
                  "native_request_binding":binding,"owner_receipt":{**expected,"status":"SUCCEEDED","returncode":0,
                                                                  "termination":{"confirmed":True,"cgroup_empty":True}}}
        with self.assertRaises(FileNotFoundError):
            watch.original_handoff(record, directory)
        watch.owner_receipt.persist(directory, binding)
        (directory/"input").write_bytes(data)
        self.assertIsNone(watch.original_handoff(record, directory))
        (directory/"stdout").write_bytes(b"reported")
        (directory/"stderr").write_bytes(b"")
        record["owner_output_sha256"] = {"stdout":watch.launch.sha(b"reported"), "stderr":watch.launch.sha(b"")}
        (directory/"run.json").write_text(json.dumps(record))
        with patch.object(watch.cluster_owner, "query") as remote:
            self.assertEqual(watch.check_original(self.catalog)["status"], "VERIFIED")
            remote.assert_not_called()
        self.assertEqual(watch.original_handoff(record,directory),"SUCCEEDED")
        (directory/"stdout").write_bytes(b"changed")
        self.assertIsNone(watch.original_handoff(record, directory))
        self.assertEqual(watch.check_original(self.catalog)["status"], "WAITING_OUTPUT_EVIDENCE")
        observation = {"status":"MATCH","evidence":{"owner_status_verified":True,
                       "request_review":{"requests":[]}, "host_uid":watch.probe.HOST,
                       "enrolled_policy_sha256":self.node["policy_sha256"],
                       "observed_python_sha256":self.node["python_sha256"], "valid_until_epoch":self.now()+30}}
        inputs = {"owner":watch.launch.digest(self.node), "original":watch.launch.digest(record)}
        catalog = {"nodes":{watch.ALIAS:self.node}}
        self.catalog.write_text(json.dumps(catalog))
        with (patch.object(watch.launch,"validate",return_value=catalog),
              patch.object(watch.launch,"original_node",return_value=self.node),
              patch.object(watch,"reconcile_bound",return_value="SUCCEEDED") as recover):
            self.assertEqual(watch.reconcile_original(self.catalog,inputs,observation), "ORIGINAL_SUCCEEDED")
            self.assertEqual(recover.call_args.args[-1], binding)
        (directory/"stdout").write_bytes(b"reported")
        (directory/"stderr").unlink()
        self.assertIsNone(watch.original_handoff(record, directory))
        (directory/"input").write_bytes(b"different")
        with self.assertRaises(ValueError):
            watch.original_handoff(record,directory)

    def test_settled_checkpoint_stops_all_owner_calls(self):
        self.cycle()
        report = json.loads(self.checkpoint.read_bytes())
        report["d04Follow"]["outcome"] = "D04_SETTLED"
        self.checkpoint.write_text(json.dumps(report))
        self.sampling.reset_mock()
        self.assertEqual(self.cycle()["outcome"], "D04_SETTLED")
        self.sampling.assert_not_called()

    def test_separate_reader_result_keeps_its_status_when_primary_is_held(self):
        directory = self.root / "runs" / watch.ORIGINAL
        (directory / "run.json").write_text(json.dumps({"run_id":watch.ORIGINAL,"status":"FAILED"}))
        report = self.observe(self.graph, "d04", probe=True, after=self.seed)
        with patch.object(watch,"original_handoff",return_value="FAILED"), patch.object(watch,"reconcile_original") as run:
            result, _ = watch.next_step(self.catalog,self.inputs,report)
            self.assertEqual(result, {"outcome":"WAITING_INTERPRETER_REVISION","originalOutcome":"ORIGINAL_FAILED"})
            run.assert_not_called()
        with patch.object(watch,"original_handoff",return_value="EFFECT_UNKNOWN"):
            self.assertEqual(watch.next_step(self.catalog,self.inputs,report)[0], {"outcome":"ORIGINAL_EFFECT_UNKNOWN"})

    def test_worker_mismatch_cannot_advance_admission(self):
        report = self.observe(self.graph, "d04", probe=True, after=self.seed)
        with patch.object(watch, "reconcile_original", return_value="ORIGINAL_SUCCEEDED"), \
                patch.object(watch.probe, "observe", return_value={"status":"WAITING","reason":"WAITING_WORKER_REVISION"}), \
                patch.object(watch, "campaign_readback") as campaign:
            result,_ = watch.next_step(self.catalog, self.inputs, report)
        self.assertEqual(result["outcome"],"WAITING_WORKER_REVISION")
        campaign.assert_not_called()
