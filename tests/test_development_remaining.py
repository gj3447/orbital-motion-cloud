import copy
import unittest

from scripts import development_plan as plan


class DevelopmentRemainingTests(unittest.TestCase):
 def setUp(self):
  self.model = plan.load()

 def test_active_paths_keep_or_choices_and_steps_are_deduplicated(self):
  value = plan.remaining(self.model)
  self.assertFalse(value["runtimeEffects"])
  self.assertEqual(value["scope"], "RECORDED_PLAN_AND_ACTIVE_RESOLUTION_PATHS; no live execution or authority")
  ids = [row["id"] for row in value["steps"]]
  self.assertEqual(len(ids), len(set(ids)))
  self.assertNotIn(plan.NS + "resolution-step:d01-repeat-observation", ids)
  self.assertNotIn(plan.NS + "resolution-step:d05-dev01-accepted-run", ids)
  d02 = next(item for item in value["workItems"] if item["id"] == plan.NS + "d02")
  self.assertGreaterEqual(len(d02["paths"]), 3)
  capacity = next(choice for choice in d02["paths"]
                  if choice["id"] == plan.NS + "resolution:d02-capacity-recovery")
  capacity_condition = next(condition for condition in d02["conditions"]
                            if condition["id"] == plan.NS + "blocker:wsl-retained-capacity")
  self.assertEqual(set(capacity_condition["pathIds"]), {
   capacity["id"], plan.NS + "resolution:d02-capacity-readback"})
  self.assertNotEqual(set(capacity["stepIds"]),
                      {step for choice in d02["paths"] for step in choice["stepIds"]})
  rollout = next(condition for condition in d02["conditions"]
                 if condition["id"] == plan.NS + "blocker:wsl-refresh-rollout")
  self.assertGreaterEqual(len(rollout["pathIds"]), 3)
  source = value["sources"][plan.NS + "source:wsl-retained-census-20261129"]
  self.assertEqual(source["reclaimShortfallBytes"], 2808192117)
  self.assertIn("launch plan hoh-feedback-browser", source["command"])

 def test_readiness_separates_ready_owner_user_resource_and_prerequisites(self):
  value = plan.remaining(self.model)
  rows = {row["id"]: row for row in value["steps"]}
  holdout = rows[plan.NS + "resolution-step:d06-holdout-protocol"]
  self.assertEqual((holdout["state"], holdout["readiness"]), ("WAITING_OWNER", "WAITING_OWNER"))
  user = rows[plan.NS + "resolution-step:d07-user-scope"]
  self.assertEqual(user["readiness"], "WAITING_USER")
  self.assertNotIn(plan.NS + "resolution-step:d01-d05-new-fixed-budget", rows)
  self.assertEqual(plan.resolutions(self.model,"d01")["steps"][plan.NS + "resolution-step:d01-d05-new-fixed-budget"]["state"], "VERIFIED")
  route = plan.NS + "resolution-step:d04-owner-route"
  worker = plan.NS + "resolution-step:d04-worker-pin"
  self.assertIn(route, value["groups"]["WAITING_OWNER"])
  self.assertEqual(rows[worker]["unmet"], [route])
  self.assertIn(worker, value["groups"]["WAITING_DEPENDENCY"])
  for step in ("d03-two-eligible-attempts", "d03-attested-async-run"):
   self.assertNotIn(plan.NS + "resolution-step:" + step, rows)
   self.assertEqual(plan.resolutions(self.model, "d03")["steps"][plan.NS + "resolution-step:" + step]["state"], "VERIFIED")
  self.assertEqual(rows[plan.NS + "resolution-step:d03-hoh-scratch-next-plan"]["readiness"],
                   "WAITING_DEPENDENCY")
  ready_model = copy.deepcopy(self.model)
  next(node for node in ready_model["@graph"]
       if node["id"] == plan.NS + "resolution-step:d06-holdout-protocol")["stepState"] = "AVAILABLE"
  ready = plan.remaining(ready_model)
  self.assertIn(plan.NS + "resolution-step:d06-holdout-protocol", ready["groups"]["READY"])

 def test_filter_rejects_unknown_work_and_does_not_include_other_work(self):
  value = plan.remaining(self.model, "d06")
  self.assertEqual([item["id"] for item in value["workItems"]], [plan.NS + "d06"])
  self.assertTrue(value["steps"])
  self.assertTrue(all(plan.NS + "d06" in {work["id"] for work in row["workItems"]}
                      for row in value["steps"]))
  with self.assertRaisesRegex(ValueError, "Unknown work"):
   plan.remaining(self.model, "missing")

 def test_exhausted_steps_do_not_reappear_when_an_active_path_references_one(self):
  model = copy.deepcopy(self.model)
  path = next(node for node in model["@graph"]
              if node["id"] == plan.NS + "resolution:d01-independent-comparison")
  path["goalStep"] = plan.NS + "resolution-step:d01-repeat-observation"
  path["addresses"] = [plan.NS + "blocker:d01-independent-comparison-contract"]
  with self.assertRaisesRegex(ValueError, "exhausted step"):
   plan.remaining(model)
