import copy
import json
import time
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock

from scripts import development_loop as loop, development_plan as plan


class DevelopmentLoopTests(unittest.TestCase):
    def setUp(self):
        self.model = plan.load()
        self.nodes = {node["id"]: node for node in self.model["@graph"]}
        self.step = plan.NS + "resolution-step:"
        self.hoh = self.step + "d01-d05-stage-cap-correction"
        self.eval = self.step + "d05-eval-ready"

    def test_shared_work_and_or_paths_include_owner_budgets_and_handoff(self):
        result = loop.assess(self.model)
        self.assertEqual(result["state"], "AWAITING_EVIDENCE")
        self.assertEqual(result["groups"]["READY"], [])
        steps = {row["id"]: row for row in result["steps"]}
        root = self.step + "d01-d05-vitest-root-cause"
        self.assertNotIn(root, steps)
        self.assertEqual(plan.resolutions(self.model)["steps"][root]["state"], "VERIFIED")
        self.assertNotIn(self.step + "d01-d05-new-fixed-budget", result["frontier"])
        self.assertNotIn(self.step + "d01-repeat-observation", steps)
        d02 = next(w for w in result["workItems"] if w["id"] == plan.NS + "d02")
        self.assertEqual(d02["budget"], self.nodes[d02["id"]]["budget"])
        capacity = next(c for c in d02["conditions"] if c["id"].endswith("wsl-retained-capacity"))
        self.assertEqual(len(capacity["pathIds"]), 2)
        self.assertEqual(result["repositoryHandoffs"], [])

    def test_bhgman_preserves_each_owner_contract_and_shared_frontier(self):
        original = loop.assess(self.model)
        report = loop.bhgman_work(original)
        self.assertEqual([item["id"] for item in report["workItems"]], original["scope"])
        self.assertEqual(len(report["workItems"]), 8)
        self.assertEqual(report["progress"], {"activeSteps":55, "verifiedSteps":29, "remainingSteps":26, "exhaustedSteps":0})
        self.assertEqual([item["id"] for item in report["frontier"]], original["frontier"])
        self.assertEqual(len(set(original["frontier"])), len(report["frontier"]))
        self.assertTrue(any(len(row["workItems"]) > 1 for row in report["frontier"]))
        steps = {row["id"]: row for row in original["steps"]}
        self.assertEqual({row["id"] for row in report["deferred"]},
                         {uid for uid, row in steps.items() if row["unmet"]})
        for item, source in zip(report["workItems"], original["workItems"]):
            self.assertTrue(item["operatingAreas"])
            for uid in item["operatingAreas"]:
                area = report["operatingAreas"][uid]
                roles = {p["id"]: p["role"] for p in area["parts"]}
                self.assertEqual(roles[area["decisionPart"]], "bhgman:trinity:son")
                self.assertEqual(set(roles.values()), {"bhgman:trinity:"+r for r in ("father","son","spirit")})
            for field in ("owner", "inputContract", "requiredOutput", "budget", "stopWhen",
                          "onFailure", "acceptance", "negativeCases"):
                self.assertEqual(item[field], source[field])
        self.assertEqual(report["workloadsSubmitted"], 0)

    def test_bhgman_keeps_scoped_proof_and_probe_match_short_of_acceptance(self):
        d04 = loop.bhgman_work(loop.assess(self.model, "d04"))
        self.assertEqual([w["id"] for w in d04["workItems"]], [plan.NS + "d04"])
        self.assertEqual(set(d04["operatingAreas"]), {"omc:trinity:market", "omc:trinity:recovery_flow"})
        self.assertEqual(d04["workItems"][0]["acceptance"]["state"], "NOT_EVALUATED")
        decisions = {row["id"]: row["nextAction"] for row in d04["frontier"]}
        budget = self.step + "d04-user-budget"
        self.assertNotIn(budget, decisions)
        self.assertIn(budget, d04["verifiedPrerequisites"])
        self.assertEqual(decisions[self.step + "d04-owner-route"], "OWNER_EVIDENCE")
        readback = next(row for row in d04["deferred"] if row["id"] == self.step + "d04-settlement-readback")
        self.assertIn(self.step + "d04-admission", readback["unmet"])
        source = plan.NS + "source:signed-corpus-settlement-20261206"
        self.assertIn(source, readback["evidence"])
        self.assertEqual(d04["sources"][source]["sourceStatus"], "PINNED_BYTES")

        match = Mock(return_value={"status": "MATCH", "reason": "FITS", "evidence": {}})
        d02 = loop.bhgman_work(loop.assess(self.model, "d02", probe=True, reader=match))
        capacity = next(row for row in d02["frontier"] if row["resumeProbe"] == "wsl-retained-2g")
        self.assertEqual((capacity["readiness"], capacity["nextAction"], capacity["observation"]["reason"]),
                         ("WAITING_RESOURCE", "REVIEW_OBSERVATION", "FITS"))
        self.assertEqual(d02["workloadsSubmitted"], 0)

    def test_d04_uses_selected_worker_not_entrypoint_and_cannot_submit(self):
        from scripts import development_d04_probe as probe
        receipt = {"host_uid": probe.HOST, "dispatch_mode": "FEEDBACK_EXTENSION",
                   "enrolled_policy_sha256": "c"*64,
                   "expected_python_sha256": "a"*64, "observed_python_sha256": "a"*64,
                   "entrypoint_sha256": probe.EXPECTED, "worker_sha256": "b"*64, "policy_sha256": "c"*64}
        wrong = probe.classify(receipt, probe.EXPECTED)
        self.assertEqual((wrong["status"], wrong["reason"]), ("WAITING", "WAITING_WORKER_REVISION"))
        matched = probe.classify({**receipt, "worker_sha256": probe.EXPECTED}, probe.EXPECTED)
        self.assertEqual(matched["status"], "MATCH")
        self.assertEqual(probe.classify(receipt, "d"*64)["reason"], "HOH_CAMPAIGN_WORKER_CHANGED")
        with self.assertRaises(ValueError):
            probe.classify({**receipt, "host_uid": "host:other"}, probe.EXPECTED)
        with self.assertRaises(ValueError):
            probe.classify({**receipt, "policy_sha256": ""}, probe.EXPECTED)
        owner = self.step + "d04-owner-route"
        worker = self.step + "d04-worker-pin"
        reader = Mock(return_value={"status": "MATCH", "reason": "ENROLLED_OWNER_RESPONDED", "evidence": {}})
        report = loop.assess(self.model, "d04", probe=True, reader=reader)
        reader.assert_called_once_with("d04-owner-route")
        self.assertEqual(report["reviewSteps"], [owner])
        self.assertIn(worker, report["groups"]["WAITING_DEPENDENCY"])
        self.assertIn(self.step + "d04-admission", report["groups"]["WAITING_DEPENDENCY"])
        self.assertEqual(report["workloadsSubmitted"], 0)
        other = probe.classify({**receipt, "worker_sha256": "e"*64}, probe.EXPECTED)
        self.assertNotEqual(loop.signal({"check": "d04-feedback-worker", **wrong}),
                            loop.signal({"check": "d04-feedback-worker", **other}))

    def test_owner_route_requires_native_status_and_a_stable_interpreter(self):
        from scripts import development_d04_probe as probe
        node = {"uid": probe.HOST, "authority": "Dimension Walker", "adapter": "cluster-job",
                "wsl_distribution": "OMC-CI", "python": "/usr/bin/python3", "ssh": ["enrolled-host"],
                "python_sha256": "a"*64, "policy_sha256": "b"*64, "runner_sha256": "c"*64}
        status = Mock(return_value={"schema": "omc-cluster-status/1", "host_uid": probe.HOST,
                                   "observed_at_epoch": time.time(),
                                   **{k: node[k] for k in ("policy_sha256", "python_sha256", "runner_sha256")}})
        worker = Mock()
        def read(hashes):
            receipt = probe.owner_identity(node, Mock(side_effect=hashes), worker, read_status=status)
            return probe.classify_owner({**receipt, "request_review": {}})
        self.assertEqual(read(["d"*64])["status"], "WAITING")
        status.assert_not_called()
        observed_at = time.time() - 25
        status.return_value["observed_at_epoch"] = observed_at
        result = read(["a"*64, "a"*64])
        self.assertEqual((result["status"], result["evidence"]["valid_until_epoch"]), ("MATCH", observed_at + 30))
        status.return_value["observed_at_epoch"] = time.time() - 86400
        with self.assertRaisesRegex(ValueError, "stale"):
            read(["a"*64, "a"*64])
        status.return_value["observed_at_epoch"] = time.time()
        with self.assertRaises(ValueError):
            read(["a"*64, "d"*64])
        status.return_value["runner_sha256"] = "e"*64
        with self.assertRaises(ValueError):
            read(["a"*64])
        worker.assert_not_called()

    def test_unsettled_original_request_and_parallel_rollout_need_different_evidence(self):
        from scripts import development_d04_probe as probe, owner_receipt
        node = {"uid": probe.HOST, "policy_sha256": "a"*64, "runner_sha256": "b"*64, "python_sha256": "c"*64}
        native = {"key": "uncertain", "task": "fixed-task", "policy_sha256": node["policy_sha256"],
                  "runner_sha256": node["runner_sha256"], "archive_sha256": "d"*64, "revision": "e"*40,
                  "memory_bytes": 128*1024**2, "timeout_seconds": 60}
        binding = owner_receipt.bind(node, native, "f"*64, "cluster-job")
        record = {"run_id": native["key"], "request": {"input_sha256": "f"*64}, "native_request_binding": binding}
        review = {"originalCatalog": {"binding": {"requestMatches": True, "node": node}},
                  "input": {"status": "MATCH"}, "originalOwner": {"uid": probe.HOST, "adapter": "cluster-job"}}
        with TemporaryDirectory() as folder:
            result = probe.original_recovery(record, Path(folder), review)
            self.assertEqual(result["action"], "RECONCILE_SAME_ID_ON_ENROLLED_OWNER")
            self.assertFalse(result["terminal_receipt_verified"])
            self.assertFalse(result["ledger_scope_recorded"])
            self.assertEqual(result["original_request_sha256"], binding["expected"]["request_sha256"])
            review["input"]["status"] = "MISMATCH"
            self.assertEqual(probe.original_recovery(record, Path(folder), review)["action"],
                             "RECOVER_ORIGINAL_REQUEST_BINDING")

    def test_d04_drift_stops_before_worker_read_and_preserves_cursor_evidence(self):
        from scripts import development_d04_probe as probe
        node = {"uid": probe.HOST, "authority": "Dimension Walker", "adapter": "cluster-job",
                "wsl_distribution": "OMC-CI", "python": "/usr/bin/python3", "ssh": ["enrolled-host"],
                "python_sha256": "a"*64, "policy_sha256": "c"*64}
        digest = Mock(return_value="b"*64)
        worker = Mock(return_value={"host_uid": probe.HOST, "policy_sha256": "c"*64,
                                    "dispatch_mode": "FEEDBACK_EXTENSION", "entrypoint_sha256": "e"*64,
                                    "worker_sha256": probe.EXPECTED})
        drift = probe.classify(probe.owner_identity(node, digest, worker), probe.EXPECTED)
        worker.assert_not_called()
        self.assertEqual((drift["status"], drift["reason"]), ("WAITING", "WAITING_INTERPRETER_REVISION"))
        self.assertNotIn("worker_sha256", drift["evidence"])
        self.assertNotIn("policy_sha256", drift["evidence"])
        current = {"check": "d04-feedback-worker", **drift}
        previous = copy.deepcopy(current)
        del previous["evidence"]["enrolled_policy_sha256"]
        del previous["evidence"]["observed_python_sha256"]
        del previous["evidence"]["expected_python_sha256"]
        self.assertEqual(len(loop.signal(previous)[-1]), 8)
        self.assertNotEqual(loop.signal(current), loop.signal(previous))
        changed = copy.deepcopy(current)
        changed["evidence"]["observed_python_sha256"] = "d"*64
        self.assertNotEqual(loop.signal(changed), loop.signal(current))
        stable = probe.owner_identity(node, Mock(return_value=node["python_sha256"]), worker)
        self.assertEqual(probe.classify(stable, probe.EXPECTED)["status"], "MATCH")
        with self.assertRaisesRegex(ValueError, "changed during"):
            probe.owner_identity(node, Mock(side_effect=["a"*64, "b"*64]), worker)
        with self.assertRaisesRegex(ValueError, "Expected enrolled"):
            probe.owner_identity({**node, "wsl_distribution": "another"}, digest, worker)

    def test_d04_rollout_impact_tracks_request_identity_not_order_or_counts_alone(self):
        from scripts import development_d04_probe as probe
        impact = {"node": "windows-metahumo-wsl", "status": "PENDING_REQUESTS",
                  "affected_waiting": ["one", "two"], "unsettled": ["three"], "already_mismatched": []}
        old = probe.impact_summary(impact)
        self.assertEqual(old, probe.impact_summary({**impact, "affected_waiting": ["two", "one"]}))
        new = probe.impact_summary({**impact, "unsettled": ["four"]})
        def evidence(summary):
            return {"check": "d04-feedback-worker", "status": "WAITING", "reason": "WAITING_INTERPRETER_REVISION",
                    "evidence": {"rollout_impact": summary}}
        self.assertNotEqual(loop.signal(evidence(old)), loop.signal(evidence(new)))
        with self.assertRaises(ValueError):
            probe.impact_summary({**impact, "status": "CLEAR_AT_OBSERVATION"})
        with self.assertRaises(ValueError):
            probe.impact_summary({**impact, "unsettled": ["one"]})

    def test_d04_hash_reader_uses_unprivileged_utility_and_exact_enrolled_path(self):
        import base64
        from unittest.mock import patch
        from scripts import development_d04_probe as probe

        digest = "a" * 64
        with patch.object(probe.subprocess, "check_output",
                          return_value=(digest + "  /usr/bin/python3\r\n").encode()) as run:
            self.assertEqual(probe.interpreter_digest({"ssh": ["node"]}, ["ssh"]), digest)
        argv = run.call_args.args[0]
        self.assertEqual(argv[:2], ["ssh", "node"])
        command = base64.b64decode(argv[-1].split()[-1]).decode("utf-16le")
        self.assertIn("-u nobody --exec /usr/bin/sha256sum -- /usr/bin/python3;", command)
        with patch.object(probe.subprocess, "check_output",
                          return_value=(digest + "  /other/interpreter\n").encode()):
            with self.assertRaisesRegex(ValueError, "Invalid enrolled interpreter"):
                probe.interpreter_digest({"ssh": ["node"]}, ["ssh"])

    def test_match_is_only_a_review_and_checks_stay_in_scope(self):
        # Recreate the open gate before the canary and the owner's one-shot permit.
        for name, state in (("d01-d05-paired-accounting-readiness", "WAITING_RESOURCE"),
                            ("d01-d05-paired-first-id-retry-contract", "WAITING_OWNER"),
                            ("d01-pair-closeout-audit", "WAITING_OWNER")):
            step = self.nodes[self.step + name]
            step["stepState"] = state
            step.pop("proof", None)
        read = Mock(return_value={"status": "MATCH", "reason": "MEASURED"})
        one = loop.assess(self.model, "d01", probe=True, reader=read)
        read.assert_called_once_with("dev01-storage-canary-admission")
        accounting = self.step + "d01-d05-paired-accounting-readiness"
        self.assertEqual(one["reviewSteps"], [accounting])
        self.assertIn(accounting, one["groups"]["WAITING_RESOURCE"])
        self.assertEqual((one["state"], one["workloadsSubmitted"]), ("REVIEW_OBSERVATION", 0))
        read.reset_mock()
        proposal = loop.assess(self.model, "d08", probe=True, reader=read)
        read.assert_not_called()
        self.assertEqual(proposal["state"], "AWAITING_EVIDENCE")
        self.assertEqual(proposal["workItems"][0]["acceptance"]["state"], "LOCAL_PROPOSAL_VERIFIED")

    def test_ready_packets_need_verified_predecessors_and_validate_probe_bindings(self):
        holdout = self.step + "d06-holdout-protocol"
        self.nodes[holdout]["stepState"] = "AVAILABLE"
        result = loop.assess(self.model, "d06")
        self.assertEqual(result["groups"]["READY"], [holdout])
        self.assertEqual(result["state"], "READY_FOR_OWNER_WORK")
        self.assertIn(self.step + "d06-materialized-cohort", result["groups"]["WAITING_DEPENDENCY"])
        self.nodes[holdout]["resumeProbe"] = "eval-wsl-3g"
        with self.assertRaisesRegex(ValueError, "resume probe"):
            loop.assess(self.model)

    def test_wsl_fit_reopens_capacity_review_without_approving_cleanup_or_replanning(self):
        step = self.step + "d02-fresh-capacity-readback"
        def observe(status, reason):
            def probe(name):
                if name == "wsl-w08-rollout":
                    return {"status": "WAITING", "reason": "W08_ORIGINAL_ADMISSION_UNCONFIRMED"}
                return {"status": status, "reason": reason, "evidence": {"execution_binding_sha256": "same"}}
            read = Mock(side_effect=probe)
            report = loop.assess(self.model, "d02", probe=True, reader=read)
            self.assertCountEqual([call.args[0] for call in read.call_args_list],
                                  ["wsl-retained-2g", "wsl-w08-rollout"])
            return report
        before = observe("WAITING", "NEEDS_OWNER_MEASUREMENT")
        after = observe("MATCH", "FITS")
        result = loop.watch(lambda: after, 0, before)
        self.assertEqual(result["changes"]["changedObservations"], [step])
        self.assertEqual(result["reviewSteps"], [step])
        self.assertIn(step, result["groups"]["WAITING_RESOURCE"])
        self.assertIn(self.step + "d02-retained-cleanup-scope", result["groups"]["WAITING_USER"])
        self.assertIn(self.step + "d02-replan-owner-decision", result["groups"]["WAITING_OWNER"])
        self.assertEqual(result["workloadsSubmitted"], 0)

    def test_w08_review_cannot_close_other_old_requests(self):
        step = self.step + "d02-parallel-closeout"
        def probe(name):
            if name == "wsl-w08-rollout":
                return {"status": "MATCH", "reason": "W08_ORIGINAL_PREVIEW_FITS"}
            return {"status": "WAITING", "reason": "NEEDS_OWNER_MEASUREMENT"}
        result = loop.assess(self.model, "d02", probe=True, reader=probe)
        self.assertEqual(result["reviewSteps"], [step])
        self.assertIn(step, result["groups"]["WAITING_OWNER"])
        self.assertEqual(result["workloadsSubmitted"], 0)

    def test_capacity_changes_without_a_verdict_change_are_visible(self):
        storage = {"retained_bytes": 100, "retained_limit_bytes": 120,
                   "reserved_disk_bytes": 10, "requested_disk_bytes": 30,
                   "observation_age_seconds": 1.0}
        sample = {"check": "wsl-retained-2g", "status": "WAITING", "reason": "BLOCKED",
                  "evidence": {"retained_storage": storage}}
        before = loop.signal(sample)
        storage["observation_age_seconds"] += 1.0
        self.assertEqual(loop.signal(sample), before)
        storage["retained_bytes"] -= 1
        self.assertNotEqual(loop.signal(sample), before)

    def test_saved_wsl_cursor_from_before_capacity_signals_is_readable(self):
        evidence = {"retained_storage": {"retained_bytes": 100, "retained_limit_bytes": 120,
                                         "reserved_disk_bytes": 10, "requested_disk_bytes": 30}}
        current = loop.assess(self.model, "d02", probe=True,
                              reader=lambda name: {"status": "WAITING", "reason": "BLOCKED",
                                                   "evidence": evidence})
        legacy = copy.deepcopy(current)
        del legacy["fingerprintVersion"]
        legacy["stateFingerprint"] = loop.fingerprint(legacy)
        self.assertNotEqual(legacy["stateFingerprint"], current["stateFingerprint"])
        with TemporaryDirectory() as folder:
            path = Path(folder) / "before-upgrade.json"
            path.write_text(json.dumps(legacy))
            migrated = loop.previous_cursor(path)
        self.assertEqual(migrated["stateFingerprint"], current["stateFingerprint"])

    def test_capacity_match_that_expires_during_other_reads_requires_a_new_observation(self):
        step = self.step + "d02-fresh-capacity-readback"
        reader = Mock(return_value={"status": "MATCH", "reason": "FITS", "evidence": {"valid_until_epoch": 1}})
        result = loop.assess(self.model, "d02", probe=True, reader=reader)
        self.assertNotIn(step, result["reviewSteps"])
        self.assertEqual(result["observations"][step]["reason"], "RESOURCE_OBSERVATION_EXPIRED")

    def test_new_decision_prepares_a_local_update_without_accepting_the_old_packet(self):
        decision = self.step + "d08-user-decision"
        proof = plan.NS + "source:loop-test-decision"
        self.model["@graph"].append({"id": proof, "type": "SourceArtifact", "label": "fixture",
                                     "authority": "USER_PRIMARY", "sourceStatus": "INLINE_QUOTE",
                                     "sourceKind": "USER_MESSAGE", "quote": "시험 입력 · 관계 판정 보류"})
        self.nodes[decision].update(stepState="VERIFIED", proof=proof, evidence=[proof])
        with self.assertRaisesRegex(ValueError, "Delivered proposal differs"):
            plan.acceptance(self.model, "d08")
        result = loop.assess(self.model, "d08")
        self.assertEqual(result["state"], "REVIEW_ACCEPTANCE")
        self.assertEqual(result["reviewOutputs"], [plan.NS + "d08"])
        criterion = result["workItems"][0]["acceptance"]
        self.assertEqual(criterion["state"], "REVIEW_REQUIRED")
        candidate = criterion["candidateOutput"]
        self.assertEqual(candidate["recorded_decisions"][0]["source_uid"], proof)
        self.assertEqual(candidate["unresolved_items"][0]["step"], self.step + "d08-publication-decision")

    def test_signal_changes_on_worker_bytes_or_route_evidence_but_not_readback_clock(self):
        def report(stamp, binding):
            def read(name):
                if name == "eval-wsl-3g":
                    return {"status": "WAITING", "reason": "MEMORY_RESERVE", "evidence": {"checked_at_epoch": stamp,
                        "routes": [{"node": "eval", "eligible": False, "observed_at_epoch": stamp,
                                    "reason": "MEMORY_RESERVE", "execution_binding_sha256": binding}]}}
                return {"status": "WAITING", "reason": "OTHER", "evidence": {}}
            return loop.assess(self.model, "d05", probe=True, reader=read)
        first, second, changed = report(1, "a"), report(2, "a"), report(3, "b")
        self.assertEqual(first["stateFingerprint"], second["stateFingerprint"])
        self.assertNotEqual(first["stateFingerprint"], changed["stateFingerprint"])

    def test_watch_reloads_and_stops_on_new_evidence_or_on_unchanged_limit(self):
        blocked = loop.assess(self.model, "d06")
        self.nodes[self.step + "d06-holdout-protocol"]["stepState"] = "AVAILABLE"
        ready = loop.assess(self.model, "d06")
        now = [0]

        def sleep(seconds):
            now[0] += seconds

        changed = loop.watch(Mock(side_effect=[blocked, ready]), 120, clock=lambda: now[0], sleep=sleep)
        self.assertEqual((changed["state"], changed["loop"]["stopReason"], now[0]),
                         ("READY_FOR_OWNER_WORK", "EVIDENCE_CHANGED", 30))
        self.assertEqual(changed["changes"]["newlyReady"], [self.step + "d06-holdout-protocol"])
        idle = loop.watch(lambda: copy.deepcopy(blocked), 3600, blocked, clock=lambda: now[0], sleep=sleep)
        self.assertEqual((idle["loop"]["stopReason"], idle["loop"]["totalObservations"], now[0]),
                         ("UNCHANGED_LIMIT", 3, 60))
        resumed = loop.watch(lambda: copy.deepcopy(blocked), 3600, idle, clock=lambda: now[0], sleep=sleep)
        self.assertEqual((resumed["loop"]["stopReason"], resumed["loop"]["observations"], now[0]),
                         ("UNCHANGED_LIMIT", 1, 60))
        reopened = loop.watch(lambda: copy.deepcopy(ready), 120, resumed)
        self.assertEqual((reopened["loop"]["unchangedObservations"], reopened["state"]), (1, "READY_FOR_OWNER_WORK"))
        repeated = loop.watch(lambda: copy.deepcopy(ready), 0, ready)
        self.assertEqual(repeated["loop"]["stopReason"], "SAME_EVIDENCE")

    def test_saved_cursor_is_scoped_and_an_invalid_bound_does_not_start_observation(self):
        result = loop.assess(self.model, "d08")
        with TemporaryDirectory() as folder:
            path = Path(folder) / "cursor.json"
            path.write_text(json.dumps(result))
            replay = loop.run(plan.ROOT / plan.GRAPH, "d08", after=path)
            self.assertEqual(replay["loop"]["stopReason"], "SAME_EVIDENCE")
            with self.assertRaisesRegex(ValueError, "scope or probe mode"):
                loop.run(plan.ROOT / plan.GRAPH, "d07", after=path)
            result["workItems"][0]["budget"] = "fixture: changed contract"
            path.write_text(json.dumps(result))
            with self.assertRaisesRegex(ValueError, "fingerprint differs"):
                loop.previous_cursor(path)
            path.write_text('{"schema":"bad"}')
            with self.assertRaisesRegex(ValueError, "Invalid prior"):
                loop.previous_cursor(path)
        read = Mock()
        with self.assertRaises(ValueError):
            loop.watch(read, -1)
        read.assert_not_called()

    def test_separately_issued_hoh_id_changes_the_resume_signal(self):
        scoped = {"ledger_sha256": "first", "worker_revision": "candidate", "worker_sha256": "worker",
                  "issued_run_ids": ["first"]}
        row = {"check": "hoh-deadline-worker", "status": "MATCH", "reason": "SCOPED_CAMPAIGN_RULE_MATCHES_CANDIDATE",
               "scoped_campaign": scoped}
        initial = loop.signal(row)
        scoped.update(ledger_sha256="second", issued_run_ids=["first", "second"])
        self.assertNotEqual(loop.signal(row), initial)

    def test_short_local_watch_reads_a_change_at_its_deadline(self):
        before = loop.assess(self.model, "d06")
        self.nodes[self.step + "d06-holdout-protocol"]["stepState"] = "AVAILABLE"
        after = loop.assess(self.model, "d06")
        observed = Mock(side_effect=[before, after])
        slept = Mock()
        report = loop.watch(observed, 2, clock=Mock(side_effect=[0, 0]), sleep=slept)
        slept.assert_called_once_with(2)
        self.assertEqual(report["loop"]["observations"], 2)
        self.assertEqual(report["changes"]["newlyReady"], [self.step + "d06-holdout-protocol"])


if __name__ == "__main__":
    unittest.main()
