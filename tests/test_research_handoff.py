import unittest
import json

from scripts import development_plan as plan


class ResearchHandoffTests(unittest.TestCase):
    def handoff_model(self):
        return plan.load()

    def handoff(self, model):
        return next(node for node in model["@graph"] if node["type"] == "RepositoryHandoff")

    def test_pending_handoff_is_independent_and_projected_for_related_work(self):
        model = self.handoff_model()
        plan.model_check(model)
        shape = plan.shape_check(plan.dataset(model), handoff_profile=True)
        self.assertTrue(shape["conforms"], shape["report"])
        self.assertEqual(shape["targets"]["handoff"], 1)
        self.assertEqual([row["id"] for row in plan.repository_handoffs(model)],
                         [plan.NS + "handoff:tgf-campaign-research-pin"])
        self.assertEqual([row["id"] for row in plan.repository_handoffs(model, {plan.NS + "d01"})],
                         [plan.NS + "handoff:tgf-campaign-research-pin"])
        self.assertEqual(plan.repository_handoffs(model, {plan.NS + "d02"}), [])
        resolved = plan.resolutions(model, "d01")["items"][0]
        self.assertNotIn(plan.NS + "handoff:tgf-campaign-research-pin",
                         {step for path in resolved["paths"] for step in path["steps"]})

    def test_handoff_rejects_invalid_owner_or_unproven_promotion(self):
        model = self.handoff_model()
        self.handoff(model)["ownerRepository"] = "ftp://example.invalid/research"
        with self.assertRaisesRegex(ValueError, "owner repository"):
            plan.model_check(model)
        model = self.handoff_model()
        self.handoff(model)["stepState"] = "VERIFIED"
        with self.assertRaisesRegex(ValueError, "proof"):
            plan.model_check(model)
        model = self.handoff_model()
        self.handoff(model)["proof"] = plan.NS + "source:plan-doc"
        with self.assertRaisesRegex(ValueError, "Pending"):
            plan.model_check(model)

    def test_verified_handoff_needs_evidence_proof_and_is_not_pending(self):
        model = self.handoff_model()
        handoff = self.handoff(model)
        model["@graph"].append({
            "id": plan.NS + "source:handoff-proof-fixture",
            "type": "SourceArtifact",
            "label": "허브 main pin 재조회 fixture",
            "authority": "SECONDARY_AI",
            "sourceKind": "LIVE_OBSERVATION",
            "sourceStatus": "POINT_IN_TIME",
            "observedOn": "2026-11-29",
            "command": "fixture readback",
            "result": "main pin matched candidate fixture",
            "registryRepository": handoff["ownerRepository"],
            "mainModuleRevision": handoff["expectedModuleRevision"],
        })
        handoff["evidence"].append(plan.NS + "source:handoff-proof-fixture")
        handoff["stepState"] = "VERIFIED"
        handoff["proof"] = plan.NS + "source:handoff-proof-fixture"
        plan.model_check(model)
        self.assertEqual(plan.repository_handoffs(model), [])

    def test_raw_rdf_rejects_candidate_as_a_verified_main_registry_proof(self):
        from rdflib import Graph

        model = self.handoff_model()
        handoff = self.handoff(model)
        handoff["stepState"] = "VERIFIED"
        handoff["proof"] = plan.NS + "source:tgf-hub-candidate-pin-20261129"
        data = Graph().parse(data=json.dumps(model), format="json-ld")
        shape = plan.shape_check(data, handoff_profile=True)
        self.assertFalse(shape["conforms"])
        self.assertIn("matching owner registry", shape["report"])


if __name__ == "__main__":
    unittest.main()
