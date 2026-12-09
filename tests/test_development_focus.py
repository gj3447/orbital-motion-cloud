import copy
import json
from pathlib import Path
import tempfile
import unittest

from scripts import development_focus as design, development_plan as plan
from scripts.development_triage import triage


class VerificationDesignTests(unittest.TestCase):
    def setUp(self):
        self.model = plan.load()
        self.nodes = {n["id"].split(":")[-1]: n for n in self.model["@graph"]
                      if n["type"] in {"VerificationPlan", "VerificationCheck"}}
        self.check = plan.NS+"verification-check:"
        self.protocol = plan.NS+"verification:"

    def test_two_independent_plans_bind_exact_targets_and_order_their_checks(self):
        view = design.focus(self.model)
        self.assertFalse(view["runtimeEffects"])
        wsl, vit = view["plans"]
        self.assertEqual(wsl["subjectKey"], "hoh-paper-archive-166deab-public")
        self.assertEqual(wsl["recordedObservation"]["remoteOutcome"], "UNKNOWN")
        self.assertEqual(wsl["subjectSha256"], "35a2bf31292b96e3b80f202b33fabb4a5bdea747a056fe45b8e10191adc789c8")
        self.assertEqual(wsl["checks"][2]["requiresCheck"], [self.check+"wsl-bind", self.check+"wsl-reader"])
        self.assertEqual(vit["subjectKey"], "backend/ts/test/program-feed-chat-turns.test.ts:159")
        self.assertTrue({"first_receipt_sha256","second_receipt_sha256","additional_submissions"} <=
                        set(wsl["checks"][-1]["requiredFields"]))
        self.assertTrue({"case_name","executed_case_count","report_sha256","native_receipt","lease_return"} <=
                        set(vit["checks"][-1]["requiredFields"]))
        self.assertEqual(vit["caseTimeoutMs"], 5000)
        self.assertEqual(vit["recordedObservation"]["targetOutcomeInClosedPair"], "UNMEASURED")
        self.assertEqual(vit["caseName"], "archives completed turns without losing replay identities, lineage or stable pagination")
        self.assertEqual(vit["checks"][3]["requiresCheck"], [self.check+"vit-prep", self.check+"vit-budget"])
        for p in view["plans"]:
            self.assertEqual(p["status"], "PROPOSED")
            self.assertEqual(p["checks"][-1]["id"], p["goalCheck"])
            seen = set()
            for c in p["checks"]:
                self.assertTrue(set(c["requiresCheck"]) <= seen)
                self.assertTrue(set(c["evidence"]) <= view["sources"].keys())
                seen.add(c["id"])
                self.assertNotIn("stepState", c)
            self.assertEqual(design.focus(self.model,p["id"])["plans"],[p])
        self.assertEqual(design.focus(self.model,"wsl-original-id")["plans"],[wsl])
        with self.assertRaisesRegex(ValueError,"Unknown verification plan"):
            design.focus(self.model,"missing")

    def test_only_related_open_conditions_offer_the_design(self):
        rows = triage(self.model,"d02")["items"]
        links = {r["id"].split(":")[-1]: r["verificationPlans"] for r in rows}
        self.assertEqual(links, {"wsl-refresh-rollout":[self.protocol+"wsl-original-id"], "wsl-retained-capacity":[]})
        self.assertEqual(triage(self.model,"d07")["items"][0]["verificationPlans"], [])
        projection = plan.resolutions(self.model)
        self.assertNotIn(self.check+"vit-receipt", projection["steps"])

    def test_readbacks_follow_each_plan_and_do_not_promote_a_performance_sample(self):
        records = {}
        for slug, source in [("wsl-original-id", "wsl"), ("dev01-focused-vitest", "vitest")]:
            view = design.focus(self.model, slug)
            protocol = view["plans"][0]
            uid = plan.NS + "source:focus-" + source + "-readback-20261209"
            self.assertIn(uid, protocol["evidence"])
            packet = json.loads((plan.ROOT / view["sources"][uid]["path"]).read_bytes())
            self.assertEqual((packet["verificationPlan"], packet["subjectKey"]), (protocol["id"], protocol["subjectKey"]))
            records[source] = packet
        wsl, vitest = records["wsl"], records["vitest"]
        self.assertEqual((wsl["remoteOutcome"], wsl["nativeTerminalReceiptVerified"], wsl["additionalSubmissions"]),
                         ("UNKNOWN", False, 0))
        self.assertEqual([stage["targetCaseStarts"] for stage in vitest["launches"]], [0, 0, 1])
        self.assertEqual(vitest["launches"][-1]["runId"], vitest["executionRunId"])
        self.assertEqual(vitest["declaredReportSha256"], vitest["collectedReportSha256"])
        self.assertEqual((vitest["status"], vitest["caseTimeoutMs"], vitest["retryCount"], vitest["performanceSample"]),
                         ("PASSED", 5000, 0, False))

    def test_native_checker_rejects_wrong_dependencies_authority_and_bindings(self):
        cases = [("wsl-read","requiresCheck",[self.check+"vit-pin"]),
                 ("wsl-read","requiresCheck",[self.check+"wsl-repeat"]),
                 ("wsl-repeat","requiresCheck",[self.check+"wsl-bind"]),
                 ("wsl-original-id","runtimeEffects",True),
                 ("wsl-original-id","relatedWork",[plan.NS+"d08"]),
                 ("wsl-original-id","caseTimeoutMs",5000),
                 ("dev01-focused-vitest","goalCheck",self.check+"wsl-repeat"),
                 ("dev01-focused-vitest","caseTimeoutMs",True),
                 ("vit-case","stepState","VERIFIED")]
        for slug,field,value in cases:
            with self.subTest(slug=slug,field=field):
                model=copy.deepcopy(self.model)
                node=next(n for n in model["@graph"] if n["id"]==self.nodes[slug]["id"])
                node[field]=value
                with self.assertRaises(ValueError):plan.model_check(model)

    def test_input_file_hash_and_meaning_are_both_checked(self):
        self.nodes["wsl-original-id"]["subjectSha256"] = "a"*64
        with self.assertRaisesRegex(ValueError,"Pinned verification subjects differ"):design.focus(self.model)
        with self.assertRaisesRegex(ValueError,"Pinned verification subjects differ"):plan.verify_sources(self.model)
        source=next(n for n in self.model["@graph"] if n["id"]==self.nodes["wsl-original-id"]["bindingSource"])
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);p=root/source["path"];p.parent.mkdir(parents=True);p.write_text("{}")
            with self.assertRaisesRegex(ValueError,"input file changed"):design.focus(self.model,root=root)

    def test_shacl_rejects_ambiguous_goals_and_cross_plan_edges(self):
        from rdflib import Graph
        self.nodes["wsl-original-id"]["goalCheck"]=self.check+"vit-receipt"
        self.nodes["vit-budget"]["requiresCheck"]=[self.check+"wsl-reader"]
        self.nodes["vit-case"]["requiresCheck"].append(self.check+"vit-case")
        self.nodes["dev01-focused-vitest"]["inputSha256"]="a"*64
        data=Graph().parse(data=json.dumps(self.model),format="json-ld")
        shapes=plan.shape_check(data)
        self.assertEqual(shapes["targets"]["verificationCheck"],9)
        self.assertFalse(shapes["conforms"])
        for msg in ("Verification goal", "cross-plan dependency", "Xone"):
            self.assertIn(msg,shapes["report"])
