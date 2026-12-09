import copy
import hashlib
from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

from scripts import development_plan as p

class DevelopmentPlanTests(unittest.TestCase):
 def setUp(self):
  self.model=p.load()
 def node(self, suffix):
  return next(n for n in self.model["@graph"] if n["id"]==p.NS+suffix)

 def test_resolution_view_preserves_alternatives_and_join_dependencies(self):
  all_work=p.resolutions(self.model)
  self.assertFalse(all_work["runtimeEffects"])
  self.assertEqual([r["work"] for r in all_work["items"]],[p.NS+"d%02d"%i for i in range(1,9)])
  changed=p.resolutions(self.model,"d02")
  self.assertEqual(changed,p.resolutions(self.model,p.NS+"d02"))
  work,=changed["items"]
  by_blocker={b["id"]:b for b in work["conditions"]}
  self.assertGreaterEqual(len(by_blocker[p.NS+"blocker:wsl-refresh-rollout"]["paths"]),3)
  capacity=p.NS+"blocker:wsl-retained-capacity"
  self.assertEqual(set(by_blocker[capacity]["paths"]),{p.NS+"resolution:d02-capacity-"+name for name in ("readback","recovery")})
  self.assertEqual({path["id"] for path in work["historicalPaths"]},{p.NS+"resolution:d02-approved-census",p.NS+"resolution:d02-retained-observation"})
  choices={path["id"].removeprefix(p.NS+"resolution:"):path for path in work["paths"]}
  budget=p.NS+"resolution-step:d02-retained-budget"
  self.assertNotIn(budget, choices["d02-capacity-recovery"]["steps"])
  cleanup=p.NS+"resolution-step:d02-retained-cleanup-scope"
  self.assertIn(cleanup,choices["d02-capacity-recovery"]["waitingOn"])
  self.assertNotIn(cleanup,choices["d02-capacity-readback"]["steps"])
  self.assertFalse(choices["d02-capacity-recovery"]["goalVerified"])
  self.assertNotIn("d02-approved-census",choices)
  self.assertEqual(work["historicalPaths"][0]["pathState"],"HISTORICAL")
  self.assertEqual(work["historicalPaths"][0]["exhausted"],[p.NS+"resolution-step:d02-census-readback"])
  d04=p.resolutions(self.model,"d04")["items"][0]["paths"][0]
  self.assertNotIn(p.NS+"resolution-step:d04-user-budget",d04["waitingOn"])
  self.assertIn(p.NS+"resolution-step:d04-owner-route",d04["waitingOn"])
  self.assertFalse(d04["goalVerified"])
  shared=set()
  for path in work["paths"]:
   positions={uid:i for i,uid in enumerate(path["steps"])}
   self.assertEqual(path["goal"],path["steps"][-1])
   for uid in path["steps"]:
    shared.add(uid);step=changed["steps"][uid]
    self.assertTrue(all(positions[dep]<positions[uid] for dep in step["requires"]))
    self.assertEqual(uid in path["availableNow"],step["state"]=="AVAILABLE" and not step["unmet"])
   self.assertTrue(set(path["availableNow"]).isdisjoint(path["waitingOn"]))
  self.assertEqual(shared,{uid for path in work["paths"] for uid in path["steps"]})
  self.assertTrue(set(changed["frontier"]["AVAILABLE"]).isdisjoint(changed["frontier"]["WAITING_USER"]))
  self.assertTrue(any(path["goalVerified"] for path in work["historicalPaths"]))
  with self.assertRaisesRegex(ValueError,"Unknown work"):p.resolutions(self.model,"absent")

 def test_resolution_validation_rejects_cycles_fabricated_completion_and_uncovered_gates(self):
  def validate_change(change):
   model=p.load();rows=model["@graph"]
   change(rows)
   with self.assertRaises(ValueError):p.model_check(model)
  def cycle(rows):
   goal=next(n for n in rows if n["type"]=="ResolutionStep")
   goal["requiresStep"]=[goal["id"]]
  def no_paths(rows):
   rows[:]=[n for n in rows if not (n["type"]=="ResolutionPath" and n["forWork"]==p.NS+"d03")]
  def substitute_approval(rows):
   step=next(n for n in rows if n["type"]=="ResolutionStep" and n["stepKind"]=="USER_DECISION")
   step.update(stepState="VERIFIED",proof=p.NS+"source:plan-doc",evidence=[p.NS+"source:plan-doc"])
  def unrelated_decision(rows):
   step=next(n for n in rows if n["id"]==p.NS+"resolution-step:d07-user-scope")
   step["decisionFor"]=[p.NS+"blocker:d08-decision"]
  for change in (cycle,no_paths,substitute_approval,unrelated_decision):
   with self.subTest(mutation=change.__name__):validate_change(change)
  from rdflib import Graph
  substitute_approval(self.model["@graph"])
  shape=p.shape_check(Graph().parse(data=json.dumps(self.model),format="json-ld"))
  self.assertFalse(shape["conforms"])
  self.assertIn("USER_PRIMARY",shape["report"])
  model=p.load();unrelated_decision(model["@graph"])
  shape=p.shape_check(Graph().parse(data=json.dumps(model),format="json-ld"))
  self.assertFalse(shape["conforms"])
  self.assertIn("user-decision step",shape["report"])

 def test_retained_census_keeps_exhausted_path_historical_and_capacity_current(self):
  resolved=p.resolutions(self.model,"d02")
  work,=resolved["items"]
  capacity=p.NS+"blocker:wsl-retained-capacity"
  coverage=p.NS+"blocker:wsl-retained-coverage"
  self.assertIn(capacity,{row["id"] for row in work["conditions"]})
  self.assertIn(coverage,work["historicalBlockers"])
  self.assertNotIn(p.NS+"resolution-step:d02-census-readback",
                   {uid for values in resolved["frontier"].values() for uid in values})
  history=next(path for path in work["historicalPaths"] if path["id"]==p.NS+"resolution:d02-approved-census")
  self.assertEqual((history["pathState"],history["exhausted"]),
                   ("HISTORICAL",[p.NS+"resolution-step:d02-census-readback"]))
  source=self.node("source:wsl-retained-census-20261129")
  self.assertEqual(source["freshnessSeconds"],300)
  self.assertIn("TTL",source["result"])
  model=p.load()
  next(n for n in model["@graph"] if n["id"]==p.NS+"resolution:d02-approved-census")["pathState"]="ACTIVE"
  with self.assertRaisesRegex(ValueError,"historical blocker"):p.model_check(model)
  model=p.load()
  next(n for n in model["@graph"] if n["id"]==p.NS+"resolution-step:d02-census-readback").pop("proof")
  with self.assertRaisesRegex(ValueError,"proof"):p.model_check(model)
  model=p.load()
  next(n for n in model["@graph"] if n["id"]==p.NS+"source:wsl-retained-census-20261129")["freshnessSeconds"]=0
  with self.assertRaisesRegex(ValueError,"Freshness"):p.model_check(model)

 def test_d01_d05_consumed_ids_are_historical_and_need_new_budget(self):
  d01=p.resolutions(self.model,"d01")["items"][0]
  d05=p.resolutions(self.model,"d05")["items"][0]
  budget=p.NS+"resolution-step:d01-d05-new-fixed-budget"
  authorization=p.NS+"resolution-step:d01-d05-user-budget-authorized"
  root=p.NS+"resolution-step:d01-independent-pair-contract"
  self.assertEqual(d01["paths"][0]["waitingOn"],[root])
  previous_budget = p.NS+"blocker:d01-d05-next-campaign"
  for work in ("d01", "d05"):
   observed = self.node("observation:"+work)
   self.assertIn(previous_budget, observed["historicalBlockers"])
   self.assertNotIn(previous_budget, observed["blockedBy"])
  self.assertIn(budget,d01["paths"][0]["steps"])
  self.assertEqual(p.resolutions(self.model,"d01")["steps"][authorization]["state"],"VERIFIED")
  self.assertIn(authorization,p.resolutions(self.model,"d01")["steps"][budget]["requires"])
  self.assertIn(p.NS+"resolution:memory-repeat",{x["id"] for x in d01["historicalPaths"]})
  self.assertIn(p.NS+"resolution:d05-dev01-scratch",{x["id"] for x in d05["historicalPaths"]})
  active={uid for values in p.resolutions(self.model)["frontier"].values() for uid in values}
  self.assertNotIn(p.NS+"resolution-step:d01-repeat-observation",active)
  self.assertNotIn(p.NS+"resolution-step:d05-dev01-accepted-run",active)
  source=self.node("source:d01-fixed-campaign-outcomes-20261129")
  self.assertIn("689.313593초 / 2,400초",source["result"])
  self.assertIn("잔여 시간만으로는 새 실행 권한",source["result"])
  deadline=self.node("source:d01-deadline-campaign-outcomes-20261130")
  self.assertIn("INSUFFICIENT_SAMPLES",deadline["result"])
  model=p.load()
  next(n for n in model["@graph"] if n["id"]==p.NS+"resolution:memory-repeat")["pathState"]="ACTIVE"
  with self.assertRaisesRegex(ValueError,"historical blocker"):p.model_check(model)

 def test_closed_placement_keeps_the_old_permit_out_of_the_new_comparison(self):
  source=self.node("source:d01-pair-closeout-20261209")
  proof=json.loads((p.ROOT/source["path"]).read_bytes())
  self.assertEqual(proof["capacity"]["beforeAndArchivedLeaseSha256"],proof["campaign"]["closure"]["leaseSha256"])
  self.assertEqual(proof["campaign"]["issuedIds"],[proof["runId"]])
  self.assertEqual(proof["campaign"]["closure"]["status"],"CLOSED_INCONCLUSIVE")
  self.assertEqual(proof["campaign"]["verifiedPerformanceSamples"],0)
  diagnosis=proof["dependencyDiagnosis"]
  self.assertEqual(diagnosis["publishedState"],"RUNNING")
  self.assertEqual(diagnosis["additionalUnpublishedPhase"]["status"],"TIMEOUT")
  self.assertFalse(diagnosis["checkoutAndNpmCacheRelocated"])
  self.assertFalse(diagnosis["existingOfflinePreparation"]["sameWorkerAsTimedOutRun"])
  self.assertEqual(diagnosis["existingOfflinePreparation"]["matchingInstalledLockEntries"],254)
  paths=p.resolutions(self.model,"d01")["items"][0]
  for old in ("d01-next-campaign","d01-successor-campaign"):
   item=next(row for row in paths["historicalPaths"] if row["id"]==p.NS+"resolution:"+old)
   self.assertIn(p.NS+"resolution-step:d01-d05-paired-continuation",item["exhausted"])
  current,=paths["paths"]
  self.assertNotIn(p.NS+"resolution-step:d01-d05-paired-continuation",current["steps"])
  self.assertEqual(current["waitingOn"],[p.NS+"resolution-step:d01-independent-pair-contract"])

 def test_shared_campaign_has_distinct_measurement_goals_and_scoped_decisions(self):
  uid=lambda name:p.NS+"resolution-step:"+name
  successor=uid("d01-independent-pair-readback")
  d01path=next(r for r in p.resolutions(self.model,"d01")["items"][0]["paths"] if r["id"]==p.NS+"resolution:d01-independent-comparison")
  d05path=next(r for r in p.resolutions(self.model,"d05")["items"][0]["paths"] if r["id"]==p.NS+"resolution:d05-next-campaign")
  self.assertEqual(d01path["goal"],successor)
  self.assertEqual(d05path["goal"],uid("d05-compare-physical-routes"))
  self.assertIn(successor,self.node("resolution-step:d05-compare-physical-routes")["requiresStep"])
  self.assertFalse(d01path["goalVerified"])
  self.assertEqual(self.node("resolution-step:d03-hoh-scratch-next-plan")["stepState"],"WAITING_RESOURCE")
  self.assertEqual(self.node("resolution-step:d05-compare-physical-routes")["stepState"],"WAITING_RESOURCE")
  d08=p.resolutions(self.model,"d08")
  relation,publication=uid("d08-user-decision"),uid("d08-publication-decision")
  self.assertCountEqual(d08["frontier"]["WAITING_USER"],[relation,publication])
  self.assertCountEqual(d08["steps"][uid("d08-record-definition")]["unmet"],[relation,publication])

 def test_paired_bulk_inventory_failure_requires_same_id_recovery_before_followup_measurements(self):
  uid=lambda name:p.NS+"resolution-step:"+name
  recovery=uid("d01-d05-paired-native-recovery")
  self.assertEqual(self.node("blocker:d01-paired-native-inventory")["needsUserDecision"],False)
  self.assertEqual(self.node("diagnosis:d01-paired-native-inventory")["basisKind"],"CAUSE_UNKNOWN")
  self.assertEqual(self.node("diagnosis:d01-storage-canary-cpu-admission")["basisKind"],"OBSERVED_GATE")
  self.assertEqual(self.node("resolution:d01-next-campaign")["goalStep"],uid("d01-d05-paired-continuation"))
  self.assertEqual(self.node("resolution:d01-successor-campaign")["goalStep"],uid("d01-d05-paired-continuation"))
  self.assertIn(uid("d01-independent-pair-readback"),self.node("resolution-step:d03-hoh-scratch-next-plan")["requiresStep"])
  self.assertIn(uid("d01-independent-pair-readback"),self.node("resolution-step:d05-compare-physical-routes")["requiresStep"])
  self.assertEqual(self.node("resolution-step:d03-hoh-scratch-next-plan")["stepState"],"WAITING_RESOURCE")
  self.assertEqual(self.node("resolution-step:d05-compare-physical-routes")["stepState"],"WAITING_RESOURCE")

 def test_complete_count_readback_does_not_authorize_bulk_retry_or_tmpfs_issue(self):
  uid=lambda name:p.NS+"resolution-step:"+name
  recovery=uid("d01-d05-paired-native-recovery")
  accounting=uid("d01-d05-paired-accounting-readiness")
  retry=uid("d01-d05-paired-first-id-retry-contract")
  continuation=uid("d01-d05-paired-continuation")
  self.assertEqual(self.node(recovery.removeprefix(p.NS))["stepState"],"VERIFIED")
  self.assertEqual(self.node(accounting.removeprefix(p.NS))["proof"],p.NS+"source:d01-canary-full-count-success-20261209")
  self.assertEqual(self.node(retry.removeprefix(p.NS))["proof"],p.NS+"source:d01-bulk-owner-permit-20261209")
  self.assertEqual(self.node(retry.removeprefix(p.NS))["requiresStep"],[accounting])
  self.assertEqual(self.node(continuation.removeprefix(p.NS))["requiresStep"],[retry])
  source=self.node("source:d01-paired-bulk-inventory-timeout-20261203")
  self.assertEqual((source["sourceStatus"],source["path"]),("PINNED_BYTES","records/2026-12-03/d01-placement-comparison/measurement.json"))

 def test_triage_rates_each_open_target_once_and_keeps_difficulty_separate_from_acceptance(self):
  from scripts.development_triage import triage
  view=triage(self.model)
  self.assertEqual(view["total"],12)
  self.assertEqual(view["checkDifficulty"],{"EASY":10,"MODERATE":2})
  self.assertEqual(view["closureDifficulty"],{"MODERATE":4,"HARD":6,"USER_DECISION":2})
  self.assertFalse(view["runtimeEffects"])
  by_id={r["id"]:r for r in view["items"]}
  self.assertNotIn(p.NS+"blocker:d01-bulk-terminal-receipt",by_id)
  shared=by_id[p.NS+"blocker:d01-independent-comparison-contract"]
  self.assertTrue(set(shared["evidence"]+shared["assessment"]["evidence"])<=view["sources"].keys())
  self.assertEqual({w["id"] for w in shared["workItems"]},{p.NS+"d01",p.NS+"d03",p.NS+"d05"})
  d04=triage(self.model,"d04")
  self.assertEqual({r["id"] for r in d04["items"]},{p.NS+"blocker:d04-owner-interpreter",p.NS+"blocker:mhc-uncommitted"})
  self.assertEqual(triage(self.model,"d08")["items"][0]["assessment"]["closureDifficulty"],"USER_DECISION")
  handoff=self.node("handoff:tgf-campaign-research-pin")
  self.assertNotIn(handoff["id"],by_id)
  proof=self.node(handoff["proof"].removeprefix(p.NS))
  self.assertEqual((handoff["stepState"],proof["mainModuleRevision"]),("VERIFIED",handoff["expectedModuleRevision"]))
  source=self.node("source:published-comparison-fields-20261209")
  recorded=json.loads((p.ROOT/source["path"]).read_bytes())
  self.assertEqual(recorded["publishedModule"],proof["mainModuleRevision"])
  self.assertEqual({row["work"] for row in recorded["changedPaths"]},{p.NS+"d01",p.NS+"d03",p.NS+"d05"})
  for row in recorded["changedPaths"]:
   self.assertEqual({field.rsplit(":",1)[1] for field in row["fields"]},
                    {"deadlinePropagation","failureLedger","budgetAuthorization","admissionReadback"})
  for name,axis,level in (("easy-first-checks","checkDifficulty","EASY"),("hard-closeouts","closureDifficulty","HARD")):
   self.assertEqual({r["id"] for r in p.questions(self.model,name)[0]["answers"]},
                    {k for k,v in by_id.items() if v["assessment"][axis]==level})

 def test_triage_handles_missing_and_outdated_advice_without_issuing_work(self):
  from scripts.development_triage import triage
  rating=self.node("assessment:d08-decision")
  self.model["@graph"].remove(rating)
  self.assertEqual(triage(self.model,"d08")["closureDifficulty"],{"UNASSESSED":1})
  self.node("diagnosis:wsl-refresh-rollout")["asOf"]="2026-12-10"
  current=triage(self.model,"d02")
  self.assertEqual(current["closureDifficulty"],{"MODERATE":1,"REVIEW_REQUIRED":1})
  self.assertFalse(current["runtimeEffects"])

 def test_historical_targets_and_conditions_with_a_verified_alternative_leave_triage(self):
  from scripts.development_triage import triage
  self.node("assessment:d04-owner-interpreter")["assesses"]=p.NS+"blocker:d01-bulk-terminal-receipt"
  # Keep the other D02 capacity path waiting. One evidenced goal is enough for this condition.
  goal=self.node("resolution-step:d02-fresh-capacity-readback")
  goal.update(stepState="VERIFIED",proof=goal["evidence"][-1])
  result=triage(self.model)
  current={row["id"] for row in result["items"]}
  self.assertNotIn(p.NS+"blocker:d01-bulk-terminal-receipt",current)
  self.assertNotIn(p.NS+"blocker:wsl-retained-capacity",current)
  self.assertIn(p.NS+"blocker:wsl-refresh-rollout",current)

 def test_assessment_rejects_duplicate_wrong_subject_bad_guidance_and_authority(self):
  import rdflib
  uid="assessment:d01-independent-comparison-contract"
  for field,value in (("assesses",p.NS+"d01"),("assesses",p.NS+"blocker:route-choice"),
                      ("closureDifficulty","USER_DECISION"),("guidance",["informal source"]),
                      ("authority","USER_PRIMARY")):
   with self.subTest(field=field,value=value):
    model=copy.deepcopy(self.model)
    row=next(n for n in model["@graph"] if n["id"]==p.NS+uid)
    row[field]=value
    with self.assertRaises(ValueError):p.model_check(model)
  self.node(uid)["checkDifficulty"]="VERIFIED"
  data=rdflib.Graph().parse(data=json.dumps(self.model),format="json-ld")
  with self.assertRaisesRegex(ValueError,"difficulty"):p.model_check(self.model)
  shapes=p.shape_check(data)
  self.assertEqual(shapes["targets"]["assessment"],13)
  self.assertFalse(shapes["conforms"])
  self.assertIn("checkDifficulty",shapes["report"])

 def test_real_plan_has_exact_answers_and_is_not_execution(self):
  result=p.check(self.model)
  self.assertEqual(result["status"],"PASS")
  self.assertEqual(result["shacl"]["targets"],{"work":8,"implementation":5,"definition":13,"existing":3,"role":5,"observation":9,"blocker":23,"diagnosis":23,"resolutionPath":21,"resolutionStep":64,"option":5,"handoff":1,"terminalPlan":1,"continuationPolicy":1,"loopTransition":5,"assessment":13,"verificationPlan":2,"verificationCheck":9})
  self.assertEqual({k:result["roles"][k] for k in ("roles","externalWorks","externalPaths")},{"roles":5,"externalWorks":29,"externalPaths":20})
  self.assertEqual(result["questions"],38)
  self.assertEqual(result["verifiedOutputs"],[p.NS+"d08"])
  self.assertEqual(result["delegatedWork"],12)
  self.assertEqual(result["execution"],"NOT_STARTED")
  self.assertFalse(result["runtimeEffects"])
  self.assertEqual([x["id"] for x in p.questions(self.model,"unrealized")[0]["answers"]],[p.NS+"def:dw-view",p.NS+"def:philosophy"])
  self.assertEqual([x["id"] for x in p.questions(self.model,"blocked")[0]["answers"]],[p.NS+s for s in ("d01","d02","d03","d04","d05","d07","d08")])
  self.assertEqual([x["id"] for x in p.questions(self.model,"recommended-route")[0]["answers"]],[p.NS+"option:dev01-after-d01"])
  self.assertEqual([x["id"] for x in p.questions(self.model,"implementation-ready")[0]["answers"]],[p.NS+"d01",p.NS+"d02"])
  self.assertEqual([x["id"] for x in p.questions(self.model,"implementation-focus")[0]["answers"]],[p.NS+"d02"])
  self.assertEqual([x["id"] for x in p.questions(self.model,"implementation-units")[0]["answers"]],
                   [p.NS+"unit:fixed-feedback-timing",p.NS+"unit:generic-route-feedback",
                    p.NS+"unit:generic-route-timing",p.NS+"unit:generic-stage-verification-retrieval-timing",
                    p.NS+"unit:retained-storage-preflight"])
  self.assertEqual([x["id"] for x in p.questions(self.model,"resume-probes")[0]["answers"]],
                   [p.NS+"resolution-step:d01-d05-paired-accounting-readiness",
                    p.NS+"resolution-step:d01-d05-stage-cap-correction",
                    p.NS+"resolution-step:d02-fresh-capacity-readback",
                    p.NS+"resolution-step:d02-parallel-closeout",
                    p.NS+"resolution-step:d04-owner-route",
                    p.NS+"resolution-step:d04-worker-pin",
                    p.NS+"resolution-step:d05-eval-ready"])

 def test_d04_interpreter_mismatch_cannot_become_verified_owner_recovery(self):
  from rdflib import Graph
  step=self.node("resolution-step:d04-owner-route")
  source=self.node("source:d04-owner-preflight-20261208")
  step.update(stepState="VERIFIED",proof=source["id"])
  with self.assertRaisesRegex(ValueError,"verified native status"):p.model_check(self.model)
  bad=p.shape_check(Graph().parse(data=json.dumps(self.model),format="json-ld"))
  self.assertFalse(bad["conforms"])
  self.assertIn("D04 owner recovery",bad["report"])
  source["ownerStatusVerified"]=True
  with self.assertRaisesRegex(ValueError,"interpreter observation"):p.model_check(self.model)
  source["observedPythonSha256"]=source["expectedPythonSha256"]
  with self.assertRaisesRegex(ValueError,"fresh owner observation"):p.model_check(self.model)
  source.update(ownerStatusObservedAtMs=1796693730000,ownerStatusCheckedAtMs=1796693760001)
  bad=p.shape_check(Graph().parse(data=json.dumps(self.model),format="json-ld"))
  self.assertFalse(bad["conforms"])
  self.assertIn("fresh owner observation",bad["report"])
  source["ownerStatusCheckedAtMs"]-=1
  self.assertIn(step["id"],p.model_check(self.model))
  source["runId"]="a-different-campaign"
  with self.assertRaisesRegex(ValueError,"interpreter observation"):p.model_check(self.model)

 def test_resume_probe_is_limited_to_the_registered_read_only_step_pairs(self):
  d01=self.node("resolution-step:d01-d05-stage-cap-correction")
  d02=self.node("resolution-step:d02-fresh-capacity-readback")
  d05=self.node("resolution-step:d05-eval-ready")
  self.assertEqual(d01["resumeProbe"],"hoh-deadline-worker")
  self.assertEqual(d02["resumeProbe"],"wsl-retained-2g")
  self.assertEqual(d05["resumeProbe"],"eval-wsl-3g")
  self.assertEqual(self.node("resolution-step:d01-d05-paired-accounting-readiness")["resumeProbe"],"dev01-storage-canary-admission")
  from rdflib import Graph
  for node,probe in ((self.node("resolution-step:d04-worker-pin"),"eval-wsl-3g"),
                     (d02,"eval-wsl-3g"),
                     (d05,"hoh-deadline-worker")):
   with self.subTest(node=node["id"],probe=probe):
    self.model=p.load();node=self.node(node["id"].removeprefix(p.NS));node["resumeProbe"]=probe
    shape=p.shape_check(Graph().parse(data=json.dumps(self.model),format="json-ld"))
    self.assertFalse(shape["conforms"])
    self.assertIn("Resume probe",shape["report"])

 def test_development_view_keeps_implementation_measurement_and_decision_separate(self):
  value=p.development(self.model)
  self.assertEqual([x["id"] for x in value["firstProductImplementation"]],[p.NS+"d02"])
  self.assertEqual([x["id"] for x in value["implementationReady"]],[p.NS+"d01",p.NS+"d02"])
  rows={x["id"]:x for x in value["items"]}
  self.assertEqual(rows[p.NS+"d02"]["category"],"IMPLEMENTATION")
  self.assertEqual(rows[p.NS+"d03"]["category"],"IMPLEMENTATION")
  self.assertEqual(rows[p.NS+"d05"]["category"],"MEASUREMENT")
  self.assertEqual(rows[p.NS+"d07"]["category"],"USER_DECISION")
  self.assertEqual(rows[p.NS+"d02"]["output"]["requiredFields"],self.node("output:d02")["requiredFields"])
  self.assertEqual(rows[p.NS+"d02"]["acceptance"]["successCondition"],self.node("accept:d02")["successCondition"])
  self.assertEqual(rows[p.NS+"d02"]["sources"][0]["id"],self.node("d02")["evidence"][0])
  self.assertEqual([u["status"] for u in rows[p.NS+"d02"]["implementationUnits"]],["IMPLEMENTED","IMPLEMENTED"])
  self.assertEqual(rows[p.NS+"d03"]["implementationUnits"][0]["status"],"IMPLEMENTED")
  self.assertEqual(rows[p.NS+"d03"]["implementationUnits"][-1]["status"],"IMPLEMENTED")
  feedback=rows[p.NS+"d03"]["implementationUnits"][1]
  self.assertIn("INCOMPLETE_ROUTE_COVERAGE",feedback["completion"])
  self.assertNotIn("HOLD_UNCALIBRATED",feedback["completion"])
  retained=rows[p.NS+"d02"]["implementationUnits"][1]
  self.assertIn("NEEDS_OWNER_MEASUREMENT",retained["completion"])
  self.assertIn("tests/test_cluster_admission_storage.py",retained["targetPaths"])

 def test_blocker_diagnoses_keep_current_unknown_and_historical_scopes_separate(self):
  value=p.diagnose(self.model)
  self.assertEqual(value["schema"],"omc-blocker-diagnosis/1")
  self.assertEqual(len(value["items"]),8)
  self.assertEqual([row["work"] for row in value["items"]],[p.NS+"d%02d"%i for i in range(1,9)])
  rows={row["work"]:row for row in value["items"]}
  self.assertEqual(rows[p.NS+"d02"]["blockers"][0]["basisKind"],"REPRODUCED")
  self.assertIn("OBSERVED_GATE",{row["basisKind"] for row in rows[p.NS+"d05"]["blockers"]})
  self.assertTrue(rows[p.NS+"d06"]["verificationGaps"])
  self.assertTrue(rows[p.NS+"d05"]["historicalBlockers"])
  d05={row["id"] for row in rows[p.NS+"d05"]["blockers"]}
  historical={row["id"] for row in rows[p.NS+"d05"]["historicalBlockers"]}
  self.assertIn(p.NS+"blocker:eval-vm-capacity",d05)
  self.assertIn(p.NS+"blocker:eval-vm-reachability",historical)
  storage_gate=p.NS+"blocker:d05-storage-admission"
  self.assertIn(storage_gate,historical)
  self.assertNotIn(storage_gate,d05)
  recovery=self.node("diagnosis:d05-storage-admission")
  self.assertIn(p.NS+"source:obs-d05-hoh-archive-complete-20261128",recovery["evidence"])
  self.assertIn(p.NS+"source:obs-d05-hswm-canary-20261128",recovery["evidence"])
  d01=self.node("observation:d01")
  self.assertEqual(d01["observedOn"],"2026-12-09")
  self.assertEqual(d01["blockedBy"],[p.NS+"blocker:d01-independent-comparison-contract"])
  self.assertIn(p.NS+"blocker:d01-bulk-terminal-receipt",d01["historicalBlockers"])
  self.assertIn(p.NS+"blocker:d01-paired-native-inventory",d01["historicalBlockers"])
  self.assertTrue({p.NS+"blocker:d01-storage-canary-cpu-admission",p.NS+"blocker:d01-canary-storage-admission"}
                  <= set(d01["historicalBlockers"]))
  self.assertIn(p.NS+"source:d01-canary-inventory-timeout-20261209",d01["evidence"])
  self.assertIn(p.NS+"source:obs-d01-dev01-admission-20261126",self.node("observation:d01")["evidence"])
  self.assertIn(p.NS+"source:obs-d03-lifecycle-20261126",self.node("observation:d03")["evidence"])
  self.assertIn(p.NS+"source:obs-d04-test-credit-20261126",self.node("observation:d04")["evidence"])
  self.assertIn(p.NS+"source:obs-d06-four-condition-contract-20261126",self.node("observation:d06")["evidence"])
  for row in value["items"]:
   for field in ("blockers","verificationGaps","historicalBlockers"):
    for diagnosis in row[field]:
     required={"id","diagnosis","basisKind","timeScope","asOf","affectedOperation",
               "symptom","nextCheck","clearWhen","owner","evidence"}
     optional={"mechanism","comparisonEvidence","label","needsUserDecision","authority"}
     self.assertTrue(required<=set(diagnosis)<=required|optional)
     self.assertEqual("comparisonEvidence" in diagnosis,diagnosis["basisKind"]=="REPRODUCED")
     self.assertEqual(diagnosis["owner"]["id"],self.node(diagnosis["id"].removeprefix(p.NS))["actor"])
     self.assertTrue(diagnosis["evidence"])
  self.assertEqual(p.diagnose(self.model,"d02")["items"],[rows[p.NS+"d02"]])
  self.assertEqual(p.diagnose(self.model,p.NS+"d02")["items"],[rows[p.NS+"d02"]])
  with self.assertRaisesRegex(ValueError,"Unknown work"):p.diagnose(self.model,"missing")
  output=io.StringIO()
  with patch.object(sys,"argv",["development_plan.py","diagnose","d02"]),redirect_stdout(output):
   self.assertEqual(p.main(),0)
  self.assertEqual(json.loads(output.getvalue())["items"],[rows[p.NS+"d02"]])

 def test_blocker_diagnosis_questions_and_negative_cases(self):
  result=p.check(self.model)
  self.assertEqual(result["shacl"]["targets"]["diagnosis"],23)
  self.assertEqual(result["questions"],38)
  nodes=p.model_check(self.model)
  diagnoses=[n for n in nodes.values() if n["type"]=="BlockerDiagnosis"]
  by_basis={}
  for diagnosis in diagnoses:by_basis.setdefault(diagnosis["basisKind"],[]).append(diagnosis["diagnoses"])
  self.assertEqual([x["id"] for x in p.questions(self.model,"reproduced-blockers")[0]["answers"]],sorted(by_basis["REPRODUCED"]))
  current_unknown=[n["diagnoses"] for n in diagnoses if n["basisKind"]=="CAUSE_UNKNOWN" and n["timeScope"]=="AS_OF_RECORD"]
  self.assertEqual([x["id"] for x in p.questions(self.model,"unknown-causes")[0]["answers"]],sorted(current_unknown))
  current_gaps=[n["diagnoses"] for n in diagnoses if n["basisKind"]=="EVIDENCE_GAP" and n["timeScope"]=="AS_OF_RECORD"]
  self.assertEqual([x["id"] for x in p.questions(self.model,"verification-gaps")[0]["answers"]],sorted(current_gaps))
  historical=[n["diagnoses"] for n in diagnoses if n["timeScope"]=="HISTORICAL_ONLY"]
  self.assertEqual([x["id"] for x in p.questions(self.model,"historical-blockers")[0]["answers"]],sorted(historical))
  binding=self.node("source:obs-rolling-bindings-1325")
  self.assertEqual({key:binding[key] for key in ("comparedRequests","originalMatches","runnerChangeMatches","metadataControlMatches")},
                   {"comparedRequests":6,"originalMatches":6,"runnerChangeMatches":0,"metadataControlMatches":6})
  reproduced=next(n for n in diagnoses if n["basisKind"]=="REPRODUCED")
  unknown=next(n for n in diagnoses if n["basisKind"]=="CAUSE_UNKNOWN")
  decision=next(n for n in diagnoses if n["basisKind"]=="DECISION_REQUIRED")
  historical_node=next(n for n in diagnoses if n["timeScope"]=="HISTORICAL_ONLY")
  reproduced_id=reproduced["id"].removeprefix(p.NS)
  unknown_id=unknown["id"].removeprefix(p.NS)
  decision_id=decision["id"].removeprefix(p.NS)
  historical_blocker=historical_node["diagnoses"]
  for change,error in [
    (lambda: self.node(reproduced_id).pop("mechanism"),"Reproduced diagnosis needs mechanism"),
    (lambda: self.node(unknown_id).update(mechanism="guessed"),"Only reproduced diagnosis"),
    (lambda: self.node(reproduced_id).update(comparisonEvidence=p.NS+"source:plan-doc",
                                               evidence=[*self.node(reproduced_id)["evidence"],p.NS+"source:plan-doc"]),"Diagnosis evidence"),
    (lambda: self.node(decision_id).update(basisKind="EVIDENCE_GAP"),"Decision diagnosis"),
    (lambda: next(n for n in self.model["@graph"] if historical_blocker in n.get("historicalBlockers",[])).update(blockedBy=[historical_blocker]),"Observation blocker scope overlaps"),
    (lambda: self.node(unknown_id).update(diagnoses=self.node(reproduced_id)["diagnoses"],
                                            asOf=self.node(reproduced_id)["asOf"],
                                            evidence=self.node(reproduced_id)["evidence"]),"Every blocker needs one diagnosis"),
   ]:
   with self.subTest(error=error):
    self.model=p.load();change()
    with self.assertRaisesRegex(ValueError,error):p.model_check(self.model)
  self.model=p.load();reproduced=self.node(reproduced_id)
  reproduced.pop("mechanism")
  from rdflib import Graph
  shape=p.shape_check(Graph().parse(data=json.dumps(self.model),format="json-ld"))
  self.assertFalse(shape["conforms"]);self.assertIn("BlockerDiagnosis",shape["report"])
  comparison_id = reproduced["comparisonEvidence"].removeprefix(p.NS)
  cohort = nodes[reproduced["comparisonEvidence"]]["comparedRequests"]
  self.model=p.load();self.node(comparison_id).update(runnerChangeMatches=cohort + 1)
  with self.assertRaisesRegex(ValueError,"Invalid binding comparison counts"):p.model_check(self.model)
  shape=p.shape_check(Graph().parse(data=json.dumps(self.model),format="json-ld"))
  self.assertFalse(shape["conforms"]);self.assertIn("LessThanOrEquals",shape["report"])
  for field,count in (("runnerChangeMatches",cohort),("metadataControlMatches",0)):
   with self.subTest(field=field):
    self.model=p.load();self.node(comparison_id)[field]=count
    with self.assertRaisesRegex(ValueError,"does not isolate"):p.model_check(self.model)
    shape=p.shape_check(Graph().parse(data=json.dumps(self.model),format="json-ld"))
    self.assertFalse(shape["conforms"]);self.assertIn("does not isolate",shape["report"])

 def test_implementation_units_reject_owner_drift_status_promotion_and_broken_dependency(self):
  for change,error in [
    (lambda: self.node("unit:generic-route-timing").update(unitOwner=p.NS+"owner:mhc"),"owner differs"),
    (lambda: self.node("unit:generic-route-timing").update(implementationStatus="DONE"),"Implementation status"),
    (lambda: self.node("unit:generic-route-feedback").update(unitDependsOn=[p.NS+"unit:generic-route-feedback"]),"dependency cycle"),
    (lambda: self.node("d02").update(implementationUnits=[p.NS+"unit:generic-route-timing"]),"coverage differs"),
  ]:
   with self.subTest(error=error):
    self.model=p.load();change()
    with self.assertRaisesRegex(ValueError,error):p.model_check(self.model)
 def test_status_sits_beside_the_plan_and_never_claims_completion(self):
  # The plan's own nodes keep their design state; observations carry what happened.
  self.assertTrue(all(n["status"]=="PLANNED" for n in self.model["@graph"] if n["type"]=="WorkItem"))
  rows=p.status(self.model)["items"]
  self.assertEqual([r["work"] for r in rows][:8],[p.NS+"d0%d"%i for i in range(1,9)])
  self.assertEqual(next(r for r in rows if r["work"]==p.NS+"d05")["progress"],"PARTIAL")
  for change,error in [
    (lambda: self.node("observation:d02").update(progress="DONE"),"Unproven completion"),
    (lambda: self.node("observation:d04").update(blockedBy=[],progress="BLOCKED"),"Blocked without a blocker"),
    (lambda: (self.model["@graph"].remove(self.node("observation:d06")),self.node("question:status")["expectedIds"].remove(p.NS+"observation:d06")),"Status coverage"),
    (lambda: self.model["@graph"].append(dict(self.node("observation:d06"),id=p.NS+"observation:d06-again")),"More than one current observation"),
    (lambda: self.node("observation:d02").update(observes=p.NS+"blocker:route-choice"),"reversed observes"),
    (lambda: self.node("blocker:d07-decision").update(needsUserDecision=False),"must wait for the user"),
    (lambda: self.node("source:obs-memory").update(path="docs/AI_OPERATIONS.md"),"Point-in-time"),
    (lambda: self.node("source:what-is").update(result="x"),"Only a live observation")]:
   with self.subTest(error=error):
    self.model=p.load();change()
    with self.assertRaisesRegex(ValueError,error):p.model_check(self.model)
 def test_recommendation_cannot_undo_a_user_decision(self):
  # 2026-11-21: restoring VM309 to 12 GiB was first recommended although the user had approved shrinking it.
  self.node("option:eval-vm-12g")["optionStatus"]="RECOMMENDED";self.node("option:dev01-after-d01")["optionStatus"]="ALTERNATIVE"
  with self.assertRaisesRegex(ValueError,"conflicts with a user decision"):p.model_check(self.model)
  from rdflib import Graph
  result=p.shape_check(Graph().parse(data=json.dumps(self.model),format="json-ld"))
  self.assertFalse(result["conforms"]);self.assertIn("RecommendationShape",result["report"])
  for change,error in [
    (lambda: self.node("option:mac")["conflictsWith"].append(p.NS+"source:what-is") if "conflictsWith" in self.node("option:mac") else self.node("option:mac").update(conflictsWith=[p.NS+"source:what-is"]),"point at a user decision"),
    (lambda: self.node("option:eval-vm-reserve-3g").update(optionStatus="RECOMMENDED"),"More than one recommended"),
    (lambda: self.node("option:mac").update(addresses=[p.NS+"blocker:d08-decision"]),"does not have"),
    (lambda: self.node("observation:d07").update(blockedBy=[]),"Unused blocker")]:
   with self.subTest(error=error):
    self.model=p.load();change()
    with self.assertRaisesRegex(ValueError,error):p.model_check(self.model)
 def test_only_the_users_words_decide_a_route(self):
  self.assertEqual([x["id"] for x in p.questions(self.model,"decided-route")[0]["answers"]],[p.NS+"option:dev01-after-d01"])
  # An AI record, even one quoting the user, cannot stand in for the user's choice.
  self.node("option:dev01-after-d01")["decidedBy"]=[p.NS+"source:vm309-decision"]
  with self.assertRaisesRegex(ValueError,"without the user's words"):p.model_check(self.model)
  from rdflib import Graph
  result=p.shape_check(Graph().parse(data=json.dumps(self.model),format="json-ld"))
  self.assertFalse(result["conforms"]);self.assertIn("USER_PRIMARY",result["report"])
  self.model=p.load();self.node("option:eval-vm-reserve-3g")["decidedBy"]=[p.NS+"source:route-decision"]
  with self.assertRaisesRegex(ValueError,"More than one decided"):p.model_check(self.model)
 def test_duplicate_identity_and_reversed_relation_rejected(self):
  self.model["@graph"].append(copy.deepcopy(self.node("d01")))
  with self.assertRaisesRegex(ValueError,"identity"):p.model_check(self.model)
  self.model=p.load();self.node("d04")["realizes"]=[p.NS+"d02"]
  with self.assertRaisesRegex(ValueError,"reversed"):p.model_check(self.model)
 def test_terminal_outputs_cover_all_and_only_plan_endpoints(self):
  from rdflib import Graph
  for bad in ([], [p.NS+"output:d06",p.NS+"output:d08"],
              [p.NS+"output:d02",p.NS+"output:d06",p.NS+"output:d07",p.NS+"output:d08"]):
   with self.subTest(bad=bad):
    self.node("plan:20261110")["terminalOutputs"]=bad
    with self.assertRaisesRegex(ValueError,"terminal output coverage"):p.model_check(self.model)
  self.node("plan:20261110")["terminalOutputs"]=[p.NS+"output:d02",p.NS+"output:d07",p.NS+"output:d08"]
  self.node("d04")["requiresOutput"]=[p.NS+"output:d01"]
  self.node("d05")["dependsOn"].append(p.NS+"d05")
  raw=Graph().parse(data=json.dumps(self.model),format="json-ld")
  result=p.shape_check(raw)
  self.assertFalse(result["conforms"])
  for message in ("no internal consumer","missing from terminalOutputs","outputs of direct prerequisites","dependency cycle"):
   self.assertIn(message,result["report"])
 def test_full_roadmap_links_deliverables_to_work_and_unique_active_steps(self):
  from scripts.development_roadmap import roadmap, mermaid
  r=roadmap(self.model)
  diagram=mermaid(r)
  self.assertIn("```mermaid\n"+diagram+"\n```",(p.ROOT/"docs/DEVELOPMENT_PLAN.md").read_text())
  self.assertEqual(diagram.count(" --> "),sum(len(w["dependsOn"]) for w in r["workItems"]))
  short=lambda uid:uid.rsplit(":",1)[-1]
  self.assertEqual([[short(uid) for uid in group] for group in r["dependencyLayers"]],
                   [["d01","d02","d08"],["d03","d04","d06"],["d05"],["d07"]])
  self.assertEqual({short(row["output"]):set(map(short,row["prerequisiteWork"])) for row in r["terminalDeliverables"]},
                   {"d06":{"d02"},"d07":{"d01","d02","d03","d04","d05"},"d08":set()})
  self.assertEqual(list(map(short,r["outputs"][p.NS+"output:d02"]["consumedBy"])),["d03","d04","d06"])
  shared=p.NS+"resolution-step:d01-d05-paired-accounting-readiness"
  self.assertEqual(set(map(short,r["resolutionSteps"][shared]["workItems"])),{"d01","d03","d05"})
  self.assertEqual(r["resolutionSteps"][shared]["state"], "VERIFIED")
  self.assertNotIn(shared,r["frontier"]["WAITING_RESOURCE"])
  self.assertNotIn(p.NS+"resolution-step:d02-census-readback",r["resolutionSteps"])
  self.assertEqual((r["summary"]["activeSteps"],r["summary"]["verifiedSteps"],r["summary"]["remainingSteps"]),(55,29,26))
  self.assertEqual(r["summary"]["acceptanceStates"],{"NOT_EVALUATED":7,"LOCAL_PROPOSAL_VERIFIED":1})
  for row in r["workItems"]:
   self.assertIn(row["assignedTo"],r["owners"])
   self.assertIn(row["expectsOutput"],r["outputs"])
   self.assertTrue(set(row["observation"]["evidence"]) <= r["sources"].keys())
   for condition in row["conditions"]:
    self.assertTrue(set(condition["evidence"]) <= r["sources"].keys())
  delegated=r["delegations"][p.NS+"existing:memory"]
  self.assertEqual([short(w["assignedTo"]) for w in delegated["workItems"]],["orca","omc","chatgpt-api"])
  self.assertEqual(delegated["graphSha256"],hashlib.sha256((p.ROOT/delegated["graphPath"]).read_bytes()).hexdigest())
 def test_delegation_needs_membership_and_unambiguous_source_identity(self):
  refs=[self.node("existing:mobility-feedback"),self.node("existing:memory")]
  with tempfile.TemporaryDirectory() as temporary:
   root=Path(temporary)
   for ref in refs:
    path=root/ref["graphPath"]
    path.parent.mkdir(parents=True,exist_ok=True)
    model=json.loads((p.ROOT/ref["graphPath"]).read_bytes())
    owner=next(n for n in model["@graph"] if n["id"]==ref["externalPlan"])
    if "workItems" in owner:
     owner["workItems"].remove(ref["externalIds"][0])
     error="Delegated work missing"
    else:
     model["@graph"].append(dict(owner,id=owner["id"]+"-other"))
     error="Ambiguous delegated plan"
    path.write_text(json.dumps(model))
    with self.assertRaisesRegex(ValueError,error):
     p.delegated_work({ref["id"]:ref},root)
    model["@graph"].append(dict(owner))
    path.write_text(json.dumps(model))
    with self.assertRaisesRegex(ValueError,"Duplicate delegated graph identity"):
     p.delegated_work({ref["id"]:ref},root)

 def test_previous_plan_without_terminal_output_profile_still_validates(self):
  from scripts.development_roadmap import roadmap
  del self.model["@context"]["terminalOutputs"]
  del self.node("plan:20261110")["terminalOutputs"]
  self.assertIn(p.NS+"d08",p.model_check(self.model))
  report=roadmap(self.model)
  self.assertEqual(report["terminalOutputBasis"],"DERIVED_FROM_HANDOFFS")
  self.assertEqual([r["output"] for r in report["terminalDeliverables"]],[p.NS+"output:"+w for w in ("d06","d07","d08")])
 def test_dependency_cycle_and_missing_handoff_rejected(self):
  self.node("d02")["dependsOn"]=[p.NS+"d05"];self.node("d02")["requiresOutput"]=[p.NS+"output:d05"]
  with self.assertRaisesRegex(ValueError,"cycle"):p.model_check(self.model)
  self.model=p.load();self.node("d05")["requiresOutput"].pop()
  with self.assertRaisesRegex(ValueError,"handoff"):p.model_check(self.model)
 def test_completion_and_authority_cannot_be_promoted(self):
  for suffix,field,value,error in [("d02","status","VERIFIED","Unproven"),("d02","authority","USER_PRIMARY","Authority"),
    ("def:rebalancing","authority","USER_PRIMARY","Authority"),("source:physical-mhc","authority","USER_PRIMARY","Authority"),
    ("source:what-is","authority","USER_PRIMARY","Authority")]:
   with self.subTest(node=suffix,field=field):
    self.model=p.load();self.node(suffix)[field]=value
    with self.assertRaisesRegex(ValueError,error):p.model_check(self.model)
 def test_definition_coverage_is_enforced_both_ways(self):
  # An in-scope definition cannot silently lose its only work.
  self.node("d06")["realizes"]=[p.NS+"def:rebalancing"]
  with self.assertRaisesRegex(ValueError,"Definition coverage.*tool-growth"):p.model_check(self.model)
  # A perspective the user left undefined cannot be claimed by a work.
  self.model=p.load();self.node("d08")["realizes"].append(p.NS+"def:dw-view")
  with self.assertRaisesRegex(ValueError,"outside development scope"):p.model_check(self.model)
 def test_delegation_must_match_class_and_existing_plan(self):
  del self.node("d03")["delegatesTo"]
  with self.assertRaisesRegex(ValueError,"Delegation mismatch"):p.model_check(self.model)
  self.model=p.load();self.node("existing:mobility-feedback")["externalIds"]=["urn:omc:workload-mobility:w99"]
  with self.assertRaisesRegex(ValueError,"Delegated work missing"):p.verify_delegations(self.model)
  # An output contract of the other plan is not a work item.
  self.model=p.load();self.node("existing:mobility-feedback")["externalIds"]=["urn:omc:workload-mobility:output:w09"]
  with self.assertRaisesRegex(ValueError,"Delegated work missing"):p.verify_delegations(self.model)
 def test_changed_user_source_and_missing_target_rejected(self):
  source=self.node("source:agent-cloud")
  with tempfile.TemporaryDirectory() as tmp:
   root=Path(tmp)
   for n in self.model["@graph"]:
    for path in ([n["path"]] if "path" in n else [])+n.get("targetPaths",[]):
     target=root/"repo"/path;target.parent.mkdir(parents=True,exist_ok=True);shutil.copyfile(p.ROOT/path,target)
   self.assertEqual(p.verify_sources(self.model,root/"repo")["pinned"],34)
   (root/"repo"/source["path"]).write_text("입운구는 다른 것이다\n")
   with self.assertRaisesRegex(ValueError,"Source bytes changed"):p.verify_sources(self.model,root/"repo")
   shutil.copyfile(p.ROOT/source["path"],root/"repo"/source["path"]);(root/"repo/scripts/rebalance.py").unlink()
   with self.assertRaisesRegex(ValueError,"Target missing"):p.verify_sources(self.model,root/"repo")
  self.model=p.load();self.node("source:agent-cloud")["sourceStatus"]="LIVE_PATH";del self.node("source:agent-cloud")["sha256"]
  with self.assertRaisesRegex(ValueError,"immutable"):p.model_check(self.model)
 def test_wrong_question_answer_and_write_query_rejected(self):
  self.node("question:next")["expectedIds"]=[p.NS+"d01"]
  with self.assertRaisesRegex(ValueError,"Wrong competency answer"):p.questions(self.model,"next")
  self.model=p.load();self.node("question:next")["sparql"]="DELETE WHERE { ?s ?p ?o }"
  with self.assertRaisesRegex(ValueError,"Read-only"):p.model_check(self.model)
 def test_shacl_selects_targets_and_rejects_a_known_violation(self):
  from rdflib import Graph
  # Bypass model_check so the violation reaches the shapes themselves.
  self.node("d05")["executionClass"]="AUTOMATIC";del self.node("def:rebalancing")["derivedFrom"]
  result=p.shape_check(Graph().parse(data=json.dumps(self.model),format="json-ld"))
  self.assertFalse(result["conforms"])
  self.assertIn("executionClass",result["report"]);self.assertIn("wasDerivedFrom",result["report"])
  self.model=p.load();self.node("unit:generic-route-timing")["implementationStatus"]="DONE"
  result=p.shape_check(Graph().parse(data=json.dumps(self.model),format="json-ld"))
  self.assertFalse(result["conforms"])
  self.assertIn("implementationStatus",result["report"])
  with self.assertRaisesRegex(ValueError,"target coverage"):p.shape_check(Graph())

 def role_tree(self, tmp, mutate=lambda graphs: None):
  """A root holding the referenced plan graphs and an empty file for every owned path."""
  root=Path(tmp)/"repo";nodes=p.model_check(self.model)
  roles={n["owner"]:n for n in nodes.values() if n["type"]=="RoleBoundary"}
  owner_of={path:r for r in roles.values() for path in r.get("ownsPaths",[])}
  graphs={n["graphPath"]:json.loads((p.ROOT/n["graphPath"]).read_text()) for n in nodes.values() if n["type"]=="ExistingWork"}
  mutate(graphs)
  for graph,data in graphs.items():
   target=root/graph;target.parent.mkdir(parents=True,exist_ok=True);target.write_text(json.dumps(data))
   for row in data["@graph"]:
    if row.get("id") in owner_of:
     f=root/owner_of[row["id"]]["checkout"]/row["path"];f.parent.mkdir(parents=True,exist_ok=True);f.touch()
  for r in roles.values():(root/r["checkout"]).mkdir(parents=True,exist_ok=True)
  return root
 def test_hoh_and_omc_roles_cannot_edit_each_others_paths(self):
  with tempfile.TemporaryDirectory() as tmp:
   self.assertEqual(p.verify_roles(self.model,self.role_tree(tmp))["externalWorks"],29)
  def hoh_places_work(graphs):
   # HOH taking over placement (an OMC execution path) is the case the user ruled out.
   row=next(r for r in graphs["graph/workload-mobility-plan.jsonld"]["@graph"] if r.get("id")=="urn:omc:workload-mobility:w05")
   row["assignedTo"]="urn:omc:memory-plan:owner:hoh"
  def omc_edits_hoh_release(graphs):
   row=next(r for r in graphs["graph/workload-mobility-plan.jsonld"]["@graph"] if r.get("id")=="urn:omc:workload-mobility:w09")
   row["targets"].append("urn:omc:workload-mobility:path:release")
  def unowned_path(graphs):
   graphs["graph/workload-mobility-plan.jsonld"]["@graph"].append({"id":"urn:omc:workload-mobility:path:new","type":"RuntimePath","label":"x","path":"x.py"})
  for mutate,error in [(hoh_places_work,"Role boundary.*w05.*HOH.*path:launch.*입운구"),(omc_edits_hoh_release,"Role boundary.*w09.*path:release"),(unowned_path,"Path without a role")]:
   with self.subTest(case=mutate.__name__),tempfile.TemporaryDirectory() as tmp:
    with self.assertRaisesRegex(ValueError,error):p.verify_roles(self.model,self.role_tree(tmp,mutate))
 def test_own_work_targets_stay_inside_the_owner_checkout(self):
  # MHC settlement receives OMC's run record through D02's output, not by editing OMC.
  self.node("d04")["targetPaths"].append("scripts/resource_selection.py")
  with self.assertRaisesRegex(ValueError,"Role boundary.*d04.*resource_selection"):p.model_check(self.model)
  self.model=p.load();self.node("d02")["targetPaths"].append("../HOH/backend/ts/scripts/verify-feedback.mjs")
  with self.assertRaisesRegex(ValueError,"Role boundary.*d02"):p.model_check(self.model)
 def test_role_definitions_are_exclusive_and_user_decided(self):
  for change,error in [(lambda: self.node("role:hoh")["ownsPaths"].append("urn:omc:workload-mobility:path:launch"),"more than one role"),
    (lambda: self.node("role:omc").update(derivedFrom=[p.NS+"source:operating-model"]),"user's decision"),
    (lambda: self.node("role:hoh")["excludes"].append("HOH 합격 기준"),"Role responsibilities"),
    (lambda: self.node("role:mhc").update(checkout="../HOH"),"Role checkout")]:
   with self.subTest(error=error):
    self.model=p.load();change()
    with self.assertRaisesRegex(ValueError,error):p.model_check(self.model)

 def test_hoh_graph_must_state_the_same_roles(self):
  nodes=p.model_check(self.model)
  hoh={"@graph":[{"@id":"urn:hoh:omc-boundary/role/"+k,"b:counterpart":{"@id":p.NS+"role:"+k},
    "b:responsibilities":list(nodes[p.NS+"role:"+k]["responsibilities"]),"b:excludes":list(nodes[p.NS+"role:"+k]["excludes"])} for k in ("hoh","omc")]}
  p.compare_counterpart(nodes,json.dumps(hoh))
  hoh["@graph"][0]["b:responsibilities"].append("자원 선택·배정·예약")
  with self.assertRaisesRegex(ValueError,"disagree on role: hoh"):p.compare_counterpart(nodes,json.dumps(hoh))
  hoh["@graph"].pop(1)
  with self.assertRaisesRegex(ValueError,"HOH role missing: omc"):p.compare_counterpart(nodes,json.dumps({"@graph":hoh["@graph"][:0]+[dict(hoh["@graph"][0],**{"b:responsibilities":nodes[p.NS+"role:hoh"]["responsibilities"]})]}))

 def test_reviewed_draft_remains_separate_from_publication_and_runtime_acceptance(self):
  report=p.acceptance(self.model)
  reviewed=[row for row in report["items"] if row["state"]!="NOT_EVALUATED"]
  self.assertEqual([row["work"] for row in reviewed],[p.NS+"d08"])
  draft=reviewed[0]
  self.assertEqual(draft["state"],"LOCAL_PROPOSAL_VERIFIED")
  self.assertEqual(set(draft["pendingDecisions"]),set(p.resolutions(self.model,"d08")["frontier"]["WAITING_USER"]))
  self.assertEqual(draft["recordedDecisions"],[])
  self.assertEqual(p.remaining(self.model,"d08")["sources"][draft["proof"]]["sha256"],draft["sha256"])
  self.node("accept:d08")["successCondition"]="실제 공유 KG 발행 완료"
  with self.assertRaisesRegex(ValueError,"requirements changed"):
   p.model_check(self.model)

 def test_a_verified_draft_cannot_be_used_to_accept_measured_work(self):
  from rdflib import Graph
  proposal=self.node("accept:d08")
  measured=self.node("accept:d05")
  for key in ("status","proof","reviewContractSha256"):
   measured[key]=proposal[key]
  with self.assertRaisesRegex(ValueError,"No local proposal reviewer"):
   p.model_check(self.model)
  raw=Graph().parse(data=json.dumps(self.model),format="json-ld")
  self.assertFalse(p.shape_check(raw)["conforms"])

 def test_review_rejects_even_a_repinned_packet_with_fabricated_decisions(self):
  from scripts import omc_definitions
  graph=omc_definitions.load()
  artifact=self.node("source:d08-reviewed-draft-20261129")
  with tempfile.TemporaryDirectory() as tmp:
   root=Path(tmp)
   for path in {omc_definitions.MODEL,"APOSTLE_MODULE.json",artifact["path"],
                *(row["path"] for row in graph["@graph"] if row["type"]=="Source")}:
    dest=root/path
    dest.parent.mkdir(parents=True,exist_ok=True)
    shutil.copyfile(p.ROOT/path,dest)
   file=root/artifact["path"]
   packet=json.loads(file.read_bytes())
   packet["unresolved_items"]=[]
   file.write_text(json.dumps(packet,ensure_ascii=False))
   with self.assertRaisesRegex(ValueError,"digest mismatch"):
    p.acceptance(self.model,"d08",root)
   raw=file.read_bytes()
   artifact.update(bytes=len(raw),sha256=hashlib.sha256(raw).hexdigest())
   with self.assertRaisesRegex(ValueError,"differs from the validated sources"):
    p.acceptance(self.model,"d08",root)

if __name__=="__main__":
 unittest.main()
