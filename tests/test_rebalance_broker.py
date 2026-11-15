import copy
from contextlib import nullcontext
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from scripts import rebalance_broker as broker
from scripts import rebalance_finalize as finalizer
from scripts.placement import Refused, canonical, digest
from tests.test_rebalance import NOW, cluster


def bundle():
    registry, state, observations = cluster()
    return broker.prepare(registry, state, observations, "omc:service:dgx-main", "GPU-B", now=NOW)


def succeeded_job(value, candidate_id="candidate:keep"):
    raw = canonical(value["input"])
    source = {"input_inline": raw.decode(), "sha256": hashlib.sha256(raw).hexdigest(), "size_bytes": len(raw)}
    service = {"model_id": "registered-model", "service_uid": value["input"]["service_uid"],
               "container_id": "container-1", "container_started_at": "2026-10-16T00:00:00Z",
               "boot_id": "boot-dgx", "registration_digest": "registration-pin", "max_tokens": 32}
    spec = {"template": broker.TEMPLATE, "input": source, "code_sha256": "code-pin", "service": service}
    receipt = {"run_id": "run-1", "code_sha256": "code-pin", "sha256": source["sha256"],
               "size_bytes": source["size_bytes"], "input": source, "limits_verified": True,
               "spec_sha256": hashlib.sha256(json.dumps(spec, sort_keys=True, separators=(",", ":")).encode()).hexdigest(),
               "workload": {"schema": broker.RESULT_SCHEMA, "verified": True,
                            "context_digest": value["input"]["context_digest"],
                            "candidate_id": candidate_id, "duration_ms": 12.5,
                            "prompt_sha256": "a" * 64, "completion_tokens": 5,
                            **{key: service[key] for key in ("model_id", "service_uid", "container_id",
                                                              "container_started_at", "boot_id", "registration_digest")}}}
    return {"job_id": "job-1", "state": "SUCCEEDED", "reservation_active": False,
            "reservation_id": "reservation-1", "run_id": "run-1", "spec": spec,
            "runner": {"termination_confirmed": True, "spec": spec, "run_id": "run-1", "receipt": receipt}}


class BrokerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name) / "owner"
        for name in broker.OWNER_FILES:
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(name + "\n")
        self.operation = Path(self.temp.name) / "state" / "broker-operation.json"
        self.original_locked = broker.locked
        self.original_verify_shared_owner = broker.verify_shared_owner
        broker.locked = lambda path: nullcontext()
        self.verified_roots = []
        broker.verify_shared_owner = lambda root: self.verified_roots.append(Path(root).resolve())

    def tearDown(self):
        broker.locked = self.original_locked
        broker.verify_shared_owner = self.original_verify_shared_owner
        self.temp.cleanup()

    def test_verified_gpu_proposal_is_consumed_but_never_executes_placement(self):
        value = bundle()
        result = broker.consume(value, succeeded_job(value), now=NOW)
        self.assertEqual(result["status"], "VERIFIED")
        self.assertEqual(result["plan"]["status"], "HOLD")
        self.assertTrue(result["inference_executed"])
        self.assertFalse(result["placement_executed"])
        self.assertFalse(result["plan"]["reservations_acquired"])

    def knowledge_bundle(self):
        registry, state, observations = cluster()
        return broker.prepare(registry, state, observations, "omc:service:dgx-main", "GPU-B",
                              now=NOW, with_knowledge=True)

    def test_knowledge_reaches_bounded_prompt_without_changing_candidates_or_bindings(self):
        old, value = bundle(), self.knowledge_bundle()
        self.assertNotIn("knowledge_context", old)
        old_identity = {'registry': digest(old['registry']), 'state': digest(old['state']),
                        'observations': {uid: digest(row) for uid, row in old['observations'].items()},
                        'history': digest(old['history'])}
        self.assertEqual(old['input']['context_digest'], digest(old_identity))
        self.assertNotEqual(value['input']['context_digest'], old['input']['context_digest'])
        self.assertEqual(value['candidates'], old['candidates'])
        self.assertEqual(value['semantic_context_digest'], old['semantic_context_digest'])
        self.assertEqual(value['state']['semantic_context'], old['state']['semantic_context'])
        self.assertEqual(set(value['input']),
                         {'schema', 'uuid', 'service_uid', 'context_digest', 'hardware_summary', 'candidates'})
        self.assertLessEqual(len(canonical(value['input'])), 4096)
        self.assertLessEqual(len(value['input']['hardware_summary']), 64)
        self.assertTrue(all(type(item) in (str, int, bool, float)
                            for item in value['input']['hardware_summary'].values()))
        self.assertEqual(value['input']['hardware_summary']['knowledge.graph_digest'],
                         value['knowledge_context']['graph_digest'])
        result = broker.consume(value, succeeded_job(value), now=NOW)
        self.assertEqual(result['plan']['status'], 'HOLD')
        self.assertFalse(result['placement_executed'])

    def test_knowledge_prompt_and_frozen_provenance_are_bound_to_decision(self):
        value = self.knowledge_bundle()
        cases = []
        altered_prompt = copy.deepcopy(value)
        altered_prompt['input']['hardware_summary']['knowledge.status'] = 'EXECUTE_NOW'
        cases.append((altered_prompt, 'Knowledge prompt context changed'))
        altered_provenance = copy.deepcopy(value)
        source_uid = next(iter(altered_provenance['knowledge_context']['source_pins']))
        altered_provenance['knowledge_context']['source_pins'][source_uid] = '0' * 64
        cases.append((altered_provenance, 'Inference context changed'))
        removed_context = copy.deepcopy(value)
        del removed_context['knowledge_context']
        cases.append((removed_context, 'Inference context changed'))
        for changed, message in cases:
            changed['bundle_digest'] = digest({key: item for key, item in changed.items()
                                               if key != 'bundle_digest'})
            with self.subTest(message=message), self.assertRaisesRegex(Refused, message):
                broker.validate_bundle(changed)

    def test_unchecked_or_stale_knowledge_cannot_prepare_owner_job(self):
        from scripts import rebalance_knowledge as knowledge
        with patch.object(knowledge, 'load_checked', side_effect=Refused('Stale source')):
            with self.assertRaisesRegex(Refused, 'Stale source'):
                self.knowledge_bundle()

    def test_graph_enrichment_keeps_existing_owner_input_byte_budget(self):
        registry, state, observations = cluster()
        with self.assertRaisesRegex(Refused, 'exceeds 4 KiB'):
            broker.prepare(registry, state, observations, 'omc:service:' + 'x' * 4096,
                           'GPU-B', now=NOW, with_knowledge=True)

    def test_consume_refuses_forged_model_choice_and_owner_evidence(self):
        value = bundle()
        cases = []
        unknown = succeeded_job(value)
        unknown["runner"]["receipt"]["workload"]["candidate_id"] = "candidate:root-shell"
        cases.append((unknown, "unregistered"))
        bad_pin = succeeded_job(value)
        bad_pin["spec"]["input"]["sha256"] = "0" * 64
        cases.append((bad_pin, "input pin"))
        forged = succeeded_job(value)
        forged["runner"]["receipt"]["code_sha256"] = "different-code"
        cases.append((forged, "worker evidence"))
        wrong_spec = succeeded_job(value)
        wrong_spec["runner"]["receipt"]["spec_sha256"] = "0" * 64
        cases.append((wrong_spec, "worker evidence"))
        wrong_model = succeeded_job(value)
        wrong_model["runner"]["receipt"]["workload"]["model_id"] = "other-model"
        cases.append((wrong_model, "service identity"))
        wrong_start = succeeded_job(value)
        wrong_start["runner"]["receipt"]["workload"]["container_started_at"] = "different-start"
        cases.append((wrong_start, "service identity"))
        unconfirmed = succeeded_job(value)
        unconfirmed["runner"]["termination_confirmed"] = False
        cases.append((unconfirmed, "Unconfirmed"))
        for job, message in cases:
            with self.subTest(message=message), self.assertRaisesRegex(Refused, message):
                broker.consume(value, job, now=NOW)

    def test_stale_or_unsafe_context_cannot_turn_gpu_success_into_ready_execution(self):
        value = bundle()
        with self.assertRaisesRegex(Refused, "Stale/future"):
            broker.consume(value, succeeded_job(value, "candidate:move-1"), now=NOW + 61)
        unsafe = copy.deepcopy(value)
        unsafe["observations"]["host:b"]["admission"]["cpu"] = "UNKNOWN"
        unsafe["input"]["context_digest"] = broker.context_digest(unsafe["registry"], unsafe["state"],
                                                                       unsafe["observations"], unsafe["history"])
        unsafe["bundle_digest"] = digest({key: item for key, item in unsafe.items() if key != "bundle_digest"})
        result = broker.consume(unsafe, succeeded_job(unsafe, "candidate:move-1"), now=NOW)
        self.assertEqual(result["plan"]["status"], "HOLD")
        self.assertFalse(result["placement_executed"])

    def test_dispatch_transport_failure_keeps_start_intent_and_never_submits_twice(self):
        calls = []

        def owner(root, *argv):
            calls.append(argv)
            if argv[0] == "submit":
                return {"job_id": "job-1", "state": "QUEUED", "revision": 1}
            if argv[0] == "dispatch":
                raise Refused("synthetic lost reply after START_INTENT")
            if argv[0] == "show":
                return {"job_id": "job-1", "state": "RUNNING", "revision": 2,
                        "reservation_id": "reservation-1", "run_id": "run-1", "reservation_active": True}
            if argv[0] == "reconcile":
                return {"job_id": "job-1", "state": "RUNNING", "revision": 2,
                        "reservation_id": "reservation-1", "run_id": "run-1", "reservation_active": True}
            raise AssertionError(argv)

        value = bundle()
        first = broker.run(self.root, self.operation, value, "broker-1", call=owner)
        second = broker.run(self.root, self.operation, value, "broker-1", call=owner)
        self.assertEqual(first["operation"]["dispatch_message"], "synthetic lost reply after START_INTENT")
        self.assertEqual(first["next_action"], "RECONCILE_SAME_JOB")
        self.assertEqual(second["job"]["job_id"], "job-1")
        self.assertEqual(sum(argv[0] == "submit" for argv in calls), 1)

    def test_policy_change_during_submit_blocks_dispatch_of_that_job(self):
        calls = []

        def owner(root, *argv):
            calls.append(argv)
            if argv[0] == "submit":
                (self.root / "graph/resource-policy.json").write_text("changed during submit\n")
                return {"job_id": "job-1", "state": "QUEUED", "revision": 1}
            if argv[0] == "show":
                return {"job_id": "job-1", "state": "QUEUED", "revision": 1,
                        "reservation_active": False}
            raise AssertionError(argv)

        with self.assertRaisesRegex(Refused, "Owner implementation changed during execution"):
            broker.run(self.root, self.operation, bundle(), "broker-submit-race", call=owner)
        self.assertEqual(sum(argv[0] == "submit" for argv in calls), 1)
        self.assertEqual(sum(argv[0] == "dispatch" for argv in calls), 0)
        self.assertTrue(self.verified_roots)

    def test_owner_policy_change_blocks_resume_and_unknown_job_retains_reservation(self):
        calls = []

        def owner(root, *argv):
            calls.append(argv)
            if argv[0] == "submit":
                return {"job_id": "job-1", "state": "QUEUED", "revision": 1}
            if argv[0] == "dispatch":
                return {"job_id": "job-1", "state": "UNKNOWN", "revision": 2,
                        "reservation_id": "reservation-1", "run_id": "run-1", "reservation_active": True}
            if argv[0] in ("show", "reconcile"):
                return {"job_id": "job-1", "state": "UNKNOWN", "revision": 2,
                        "reservation_id": "reservation-1", "run_id": "run-1", "reservation_active": True}
            raise AssertionError(argv)

        value = bundle()
        result = broker.run(self.root, self.operation, value, "broker-2", call=owner)
        self.assertEqual(result["next_action"], "RECONCILE_SAME_JOB")
        self.assertTrue(result["job"]["reservation_active"])
        policy = self.root / "graph/resource-policy.json"
        policy.write_text("changed policy\n")
        with self.assertRaisesRegex(Refused, "Owner code/policy changed"):
            broker.run(self.root, self.operation, value, "broker-2", call=owner)
        self.assertEqual(sum(argv[0] == "submit" for argv in calls), 1)

    def test_live_owner_verification_refuses_a_different_checkout(self):
        other = Path(self.temp.name) / "different-owner"
        other.mkdir()
        completed = SimpleNamespace(returncode=0, stdout=str(self.root) + "\n" + str(other) + "\n")
        with patch.object(broker.subprocess, "run", return_value=completed):
            with self.assertRaisesRegex(Refused, "not the live shared broker owner"):
                self.original_verify_shared_owner(self.root)

    def test_prepare_cli_loads_the_single_feedback_state_for_both_histories(self):
        registry, state, observations = cluster()
        # The source registry has no memory history.  A feedback-driven bundle
        # must contain the explicit (even empty) memory history field, proving
        # prepare used the same helper as the planner instead of duration-only.
        feedback = finalizer.empty_feedback()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            paths = {name: root / (name + ".json") for name in ("registry", "state", "observations", "feedback", "bundle")}
            for name, value in (("registry", registry), ("state", state), ("observations", observations),
                                ("feedback", feedback)):
                paths[name].write_text(json.dumps(value))
            with patch.object(broker.time, "time", return_value=NOW):
                code = broker.main(["prepare", "--registry", str(paths["registry"]), "--state", str(paths["state"]),
                                    "--observations", str(paths["observations"]), "--feedback", str(paths["feedback"]),
                                    "--service-uid", "omc:service:dgx-main", "--gpu-uuid", "GPU-B", "--out", str(paths["bundle"])])
            self.assertEqual(code, 0)
            prepared = json.loads(paths["bundle"].read_text())
            self.assertEqual(prepared["history"], feedback["duration_history"])
            self.assertEqual(prepared["registry"]["memory_history"], feedback["memory_history"])
            self.assertNotIn("memory_history", registry)

    def test_prepare_cli_rejects_history_and_feedback_together(self):
        with self.assertRaises(SystemExit):
            broker.main(["prepare", "--registry", "r", "--state", "s", "--observations", "o",
                         "--service-uid", "service", "--gpu-uuid", "GPU", "--out", "out",
                         "--history", "history", "--feedback", "feedback"])


if __name__ == "__main__":
    unittest.main()
