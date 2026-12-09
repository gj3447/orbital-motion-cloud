import hashlib
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from scripts import development_continuation as cont, development_loop as loop, development_plan as plan


class ContinuationTests(unittest.TestCase):
    def setUp(self):
        self.model = plan.load()
        self.nodes = {r["id"]: r for r in self.model["@graph"]}
        self.policy = self.nodes[plan.NS + "loop:whole-plan"]

    def test_unfinished_independent_implementation_is_offered_while_devices_wait(self):
        self.nodes[plan.NS + "unit:generic-stage-verification-retrieval-timing"]["implementationStatus"] = "IN_PROGRESS"
        report = loop.assess(self.model)
        result = cont.decide(self.nodes, self.policy, report)
        self.assertFalse(result["complete"])
        self.assertEqual(result["state"], "READY_FOR_OWNER_WORK")
        self.assertEqual([p["id"] for p in result["implementationReviews"]],
                         [plan.NS + "unit:generic-stage-verification-retrieval-timing"])
        self.assertEqual(len(result["pendingCriteria"]), 7)
        self.assertIn(plan.NS + "resolution-step:d04-owner-route", result["waiting"]["WAITING_OWNER"])
        self.assertEqual(report["workloadsSubmitted"], 0)

    def test_completion_requires_all_work_one_goal_per_condition_units_and_handoffs(self):
        report = loop.assess(self.model)
        for w in report["workItems"]:
            if w["acceptance"]["state"] != "LOCAL_PROPOSAL_VERIFIED":
                w["acceptance"]["state"] = "OWNER_ACCEPTED"  # verified owner reader is exercised separately
            w["conditions"] = []
        work = next(w for w in report["workItems"] if w["id"] == plan.NS + "d02")
        choices = work["paths"][:2]
        work["conditions"] = [{"id":"fixture-condition", "pathIds":[p["id"] for p in choices]}]
        for uid in self.policy["requiredUnits"]:
            self.nodes[uid]["implementationStatus"] = "IMPLEMENTED"
        handoff, = self.policy["requiredHandoffs"]
        self.nodes[handoff]["stepState"] = "WAITING_OWNER"
        check = lambda: cont.decide(self.nodes, self.policy, report)
        self.assertFalse(check()["complete"])
        self.nodes[choices[0]["goal"]]["stepState"] = "VERIFIED"
        self.assertEqual(check()["pendingHandoffs"], [handoff])
        self.nodes[handoff]["stepState"] = "VERIFIED"
        self.assertNotEqual(self.nodes[choices[1]["goal"]]["stepState"], "VERIFIED")
        self.assertEqual((check()["complete"], check()["nextAction"]), (True, "END"))
        work["acceptance"]["state"] = "REVIEW_REQUIRED"
        self.assertFalse(check()["complete"])
        self.assertIn(work["id"], check()["reviewWork"])
        report["workItems"].pop()
        with self.assertRaisesRegex(ValueError, "scope"):
            check()

    def test_budget_resume_corruption_and_waits_preserve_last_good_checkpoint(self):
        with TemporaryDirectory() as folder:
            checkpoint = Path(folder)/"run.json"
            args = (plan.ROOT/plan.GRAPH, checkpoint)
            one = cont.advance(*args, observation_limit=1)
            self.assertEqual(one["loop"]["totalObservations"], 1)
            with patch.object(loop, "assess", side_effect=AssertionError("exhausted cursor sampled again")):
                held = cont.advance(*args)
                self.assertEqual(held["loop"]["observations"], 0)
                packet = cont.handoff(held, checkpoint)
                self.assertEqual(packet["nextAction"], "REVIEW_OBSERVATION_LIMIT")
                self.assertEqual(packet["implementationReviews"], [])
                self.assertEqual(packet["lastEvaluatedState"], one["state"])
            resumed = cont.advance(*args, observation_limit=3)
            self.assertEqual(resumed["loop"]["totalObservations"], 2)
            before = checkpoint.read_bytes()
            with self.assertRaisesRegex(ValueError, "mode"):
                cont.advance(*args, probe=True)
            self.assertEqual(before, checkpoint.read_bytes())
            bad = json.loads(before)
            bad["loop"]["totalObservations"] = 0
            checkpoint.write_text(json.dumps(bad))
            with self.assertRaisesRegex(ValueError, "checkpoint digest"):
                cont.advance(*args)

    def test_follow_parks_stable_inputs_and_reopens_once_on_change(self):
        with TemporaryDirectory() as folder:
            checkpoint = Path(folder)/"run.json"
            args = (plan.ROOT/plan.GRAPH, checkpoint)
            with patch.object(cont,"local_inputs",side_effect=["old","old","changed"]), \
                 patch.object(cont.time,"sleep") as sleep:
                feed = cont.follow(*args, observation_limit=2)
                first = next(feed)
                last = next(feed)
                with self.assertRaises(StopIteration):
                    next(feed)
                self.assertEqual((first["loop"]["totalObservations"], last["loop"]["totalObservations"]), (1,2))
                self.assertEqual(last["loop"]["stopReason"],"OBSERVATION_BUDGET_EXHAUSTED")
                self.assertEqual(sleep.call_count,2)

    def test_interruption_during_wait_resumes_from_the_saved_observation(self):
        for uid in self.policy["requiredUnits"]:
            self.nodes[uid]["implementationStatus"] = "IMPLEMENTED"
        with TemporaryDirectory() as folder:
            graph, cursor = Path(folder)/"plan.jsonld", Path(folder)/"cursor.json"
            graph.write_text(json.dumps(self.model))
            watch = loop.watch
            def interrupt(_):
                raise KeyboardInterrupt
            with patch.object(loop, "watch", side_effect=lambda *a, **kw: watch(*a, sleep=interrupt, **kw)):
                with self.assertRaises(KeyboardInterrupt):
                    cont.advance(graph, cursor, wait_seconds=60, observation_limit=3)
            previous = loop.previous_cursor(cursor)
            self.assertEqual(previous["loop"]["stopReason"], "POLLING")
            resumed = cont.advance(graph, cursor)
            self.assertEqual(resumed["loop"]["totalObservations"], 2)
            self.assertEqual(resumed["observationLimit"], 3)

    def test_policy_shacl_and_native_validation_reject_incomplete_or_ambiguous_loop(self):
        from rdflib import Graph
        self.policy["requiredCriteria"].pop()
        with self.assertRaisesRegex(ValueError,"coverage"):
            plan.model_check(self.model)
        self.nodes[self.policy["transitions"][0]]["onState"] = "PLAN_COMPLETE"
        raw = Graph().parse(data=json.dumps(self.model),format="json-ld")
        result = plan.shape_check(raw)
        self.assertFalse(result["conforms"])
        for msg in ("Continuation must cover", "Each loop state needs one transition"):
            self.assertIn(msg,result["report"])


class OwnerReviewTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.model = plan.load()
        self.nodes = {x["id"]:x for x in self.model["@graph"]}
        self.git("init","-q","-b","main")
        self.git("config","user.name","Fixture")
        self.git("config","user.email","fixture@example.invalid")
        self.git("remote","add","origin",self.nodes["urn:omc:memory-plan:owner:omc"]["repository"])

    def git(self,*args):
        return subprocess.check_output(["git",*args],cwd=self.root,stderr=subprocess.PIPE,text=True).strip()

    def publish(self):
        self.git("add","--all")
        self.git("commit","-qm","fixture owner decision")
        self.git("fetch","-q",".","main:refs/remotes/origin/main")
        return self.git("rev-parse","HEAD")

    def accept(self, name, inputs):
        w=self.nodes[plan.NS+name]
        output=self.nodes[w["expectsOutput"]]
        criterion=self.nodes[w["acceptance"]]
        contract=plan.review_contract_digest(w,output,criterion)
        evidence=(self.root/"native.json")
        evidence.write_text('{"fixture":"isolated native evidence"}')
        ref={"path":evidence.name,"sha256":hashlib.sha256(evidence.read_bytes()).hexdigest()}
        packet={"schema":"omc-owner-acceptance/1","verdict":"ACCEPTED","owner":w["assignedTo"],"work":w["id"],
                "criterion":criterion["id"],"output":output["id"],"contractSha256":contract,"inputs":inputs,
                "values":dict.fromkeys(output["requiredFields"],"fixture value"),
                "checks":{criterion["successCondition"]:{"verdict":"MET",**ref},
                          **{case:{"verdict":"RULED_OUT",**ref} for case in criterion["negativeCases"]}}}
        path=self.root/(name+".json")
        path.write_text(json.dumps(packet,ensure_ascii=False))
        sha=hashlib.sha256(path.read_bytes()).hexdigest()
        source={"id":plan.NS+"source:fixture-"+name,"type":"SourceArtifact","label":"Fixture review",
                "authority":"SECONDARY_AI","sourceStatus":"PINNED_BYTES","sourceKind":"OWNER_REVIEW",
                "reviewOwner":w["assignedTo"],"path":path.name,"revision":self.publish(),"sha256":sha,"bytes":path.stat().st_size}
        self.model["@graph"].append(source)
        criterion.update(status="OWNER_ACCEPTED",proof=source["id"],reviewContractSha256=contract)
        return sha

    def test_published_verdict_and_upstream_revision_are_reread_and_revocation_reopens(self):
        upstream=self.accept("d02",{})
        self.accept("d03",{plan.NS+"output:d02":upstream})
        shapes = plan.shape_check(plan.dataset(self.model))
        self.assertTrue(shapes["conforms"], shapes["report"])
        def read():
            return plan.acceptance(self.model,"d03",self.root,prepare_updates=True)["items"][0]
        self.assertEqual(read()["state"],"OWNER_ACCEPTED")
        self.assertEqual(read()["consumedOutputs"],{plan.NS+"output:d02":upstream})
        # An uncommitted file does not replace the owner's published decision.
        (self.root/"d02.json").write_text("withdrawn")
        self.assertEqual(read()["state"],"OWNER_ACCEPTED")
        self.publish()
        self.assertEqual(read()["state"],"REVIEW_REQUIRED")
        with self.assertRaisesRegex(ValueError,"Unverified owner acceptance"):
            plan.acceptance(self.model,"d03",self.root)

    def test_wrong_owner_and_incomplete_checks_do_not_close_measured_work(self):
        self.accept("d02",{})
        source=self.model["@graph"][-1]
        source["reviewOwner"]="urn:omc:memory-plan:owner:hoh"
        with self.assertRaisesRegex(ValueError,"own published owner verdict"):
            plan.model_check(self.model)
        source["reviewOwner"]="urn:omc:memory-plan:owner:omc"
        packet=json.loads((self.root/"d02.json").read_bytes())
        packet["checks"].pop(next(iter(packet["checks"])))
        (self.root/"d02.json").write_text(json.dumps(packet))
        data=(self.root/"d02.json").read_bytes()
        source.update(revision=self.publish(),bytes=len(data),sha256=hashlib.sha256(data).hexdigest())
        with self.assertRaisesRegex(ValueError,"Incomplete owner acceptance checks"):
            plan.acceptance(self.model,"d02",self.root)

    def test_complete_checkpoint_reopens_when_published_decision_is_withdrawn(self):
        # Isolate one real contract and one measured path in the fixture owner's repository.
        rows = self.model["@graph"]
        def first(kind):
            return next(n for n in rows if n["type"] == kind)

        work = self.nodes[plan.NS + "d05"]
        criterion = self.nodes[work["acceptance"]]
        output = self.nodes[work["expectsOutput"]]
        owner = self.nodes[work["assignedTo"]]
        role = self.nodes[plan.NS + "role:omc"]
        definition = self.nodes[work["realizes"][0]]
        request = self.nodes[plan.NS + "source:request"]
        measured = self.nodes[plan.NS + "source:obs-memory"]
        policy = first("ContinuationPolicy")
        header = first("Plan")
        diagnosis = next(n for n in rows if n.get("basisKind") == "OBSERVED_GATE" and
                         n.get("timeScope") == "AS_OF_RECORD" and not self.nodes[n["diagnoses"]]["needsUserDecision"])
        blocker = self.nodes[diagnosis["diagnoses"]]
        goal = first("ResolutionStep")
        path = first("ResolutionPath")
        scope = [self.nodes[uid] for uid in policy["transitions"]]
        scope.extend([work, criterion, output, owner, role, definition, request, measured, policy,
                      header, diagnosis, blocker, goal, path, self.nodes["urn:omc:agent:codex"]])
        for target, blocked in ((header, []), (work, [blocker["id"]])):
            obs = next(n for n in rows if n.get("observes") == target["id"])
            obs.update(blockedBy=blocked, historicalBlockers=[], verificationGaps=[], progress="PARTIAL")
            scope.append(obs)
        work.update(targetPaths=["native.json"], dependsOn=[], requiresOutput=[], implementationUnits=[],
                    realizes=[definition["id"]])
        header.update(workItems=[work["id"]], terminalOutputs=[output["id"]])
        policy.update(requiredCriteria=[criterion["id"]], requiredUnits=[], requiredHandoffs=[])
        blocker.update(actor=owner["id"])
        diagnosis.update(asOf="2026-12-09")
        path.update(pathState="ACTIVE", forWork=work["id"], addresses=[blocker["id"]], goalStep=goal["id"])
        goal.update(assignedTo=owner["id"], proof=measured["id"], stepState="VERIFIED", requiresStep=[])
        for node in scope:
            if "attributedTo" in node:
                node["attributedTo"] = "urn:omc:agent:codex"
            if "derivedFrom" in node:
                node["derivedFrom"] = [request["id"]]
            if "evidence" in node:
                node["evidence"] = [measured["id"]]

        self.model["@graph"] = scope
        self.accept("d05", {})
        graph, checkpoint = self.root/"plan.jsonld", self.root/"cursor.json"
        graph.write_text(json.dumps(self.model))
        assess = loop.assess
        with patch.object(loop, "assess", side_effect=lambda model, **kw: assess(model, root=self.root, **kw)):
            feed = cont.follow(graph, checkpoint)
            finished = next(feed)
            self.assertEqual(finished["state"], "PLAN_COMPLETE", finished.get("detail"))
            self.assertEqual((finished["complete"], finished["loop"]["stopReason"]), (True, "PLAN_COMPLETE"))
            with self.assertRaises(StopIteration):
                next(feed)
            (self.root/"d05.json").write_text("withdrawn")
            self.publish()
            result = cont.handoff(cont.advance(graph, checkpoint), checkpoint)
            self.assertEqual(result["state"], "REVIEW_ACCEPTANCE")
            self.assertEqual(result["reviewWork"], [work["id"]])
            self.assertFalse(result["complete"])
            self.assertEqual(result["loop"]["totalObservations"], 2)
