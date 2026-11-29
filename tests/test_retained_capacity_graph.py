import copy
import json
import unittest

from rdflib import Graph

from scripts import development_plan as plan


SOURCE = plan.NS + "source:wsl-retained-census-20261129"
FIELDS = {
    "retainedBytes": 35_020_446_837,
    "retainedLimitBytes": 34_359_738_368,
    "reservedBytes": 0,
    "requestBytes": 2_147_483_648,
    "reclaimShortfallBytes": 2_808_192_117,
}


class RetainedCapacityGraphTests(unittest.TestCase):
    def model_with_capacity(self, source_id=SOURCE):
        model = copy.deepcopy(plan.load())
        source = next(row for row in model["@graph"] if row["id"] == SOURCE)
        if source_id != SOURCE:
            def replace(value):
                if isinstance(value, list):
                    return [replace(item) for item in value]
                if isinstance(value, dict):
                    return {key: replace(item) for key, item in value.items()}
                return source_id if value == SOURCE else value
            model = replace(model)
            source = next(row for row in model["@graph"] if row["id"] == source_id)
        source.update(FIELDS)
        source["freshnessSeconds"] = 300
        return model, source

    def assert_rejected(self, mutate, message):
        model, source = self.model_with_capacity()
        mutate(source)
        with self.assertRaisesRegex(ValueError, message):
            plan.model_check(model)

    def test_complete_census_uses_exact_nonnegative_integer_shortfall(self):
        model, _ = self.model_with_capacity()
        plan.model_check(model)
        resolved = plan.resolutions(model, "d02")
        source = resolved["sources"][SOURCE]
        self.assertEqual({field: source[field] for field in FIELDS}, FIELDS)
        diagnosed = plan.diagnose(model, "d02")
        evidence = diagnosed["items"][0]["blockers"][1]["evidence"]
        census = next(row for row in evidence if row["id"] == SOURCE)
        self.assertEqual({field: census[field] for field in FIELDS}, FIELDS)
        shape = plan.shape_check(Graph().parse(data=json.dumps(model), format="json-ld"))
        self.assertTrue(shape["conforms"], shape["report"])

    def test_new_retained_capacity_observation_id_is_valid_when_fully_bound(self):
        alternate = plan.NS + "source:wsl-retained-census-20261201"
        model, _ = self.model_with_capacity(alternate)
        plan.model_check(model)
        shape = plan.shape_check(Graph().parse(data=json.dumps(model), format="json-ld"))
        self.assertTrue(shape["conforms"], shape["report"])

    def test_partial_fractional_negative_or_wrong_shortfall_is_rejected(self):
        cases = (
            (lambda source: source.pop("requestBytes"), "complete retained-capacity"),
            (lambda source: source.update(retainedBytes=1.5), "nonnegative integers"),
            (lambda source: source.update(reservedBytes=-1), "nonnegative integers"),
            (lambda source: source.update(reclaimShortfallBytes=1), "reclaim shortfall"),
            (lambda source: source.update(freshnessSeconds=301), "five-minute"),
        )
        for mutate, message in cases:
            with self.subTest(message=message):
                self.assert_rejected(mutate, message)

    def test_shacl_rejects_a_wrong_optional_group_arithmetic(self):
        model, source = self.model_with_capacity()
        source["reclaimShortfallBytes"] = 0
        data = Graph().parse(data=json.dumps(model), format="json-ld")
        shape = plan.shape_check(data)
        self.assertFalse(shape["conforms"])
        self.assertIn("Retained capacity", shape["report"])

    def test_shacl_rejects_capacity_numbers_on_a_non_observation_subject(self):
        model, _ = self.model_with_capacity()
        model["@graph"].append({
            "id": "urn:omc:development-plan:non-observation:retained-bytes",
            "type": "DefinitionElement",
            "label": "잘못 붙인 보관량",
            "authority": "SECONDARY_AI",
            "retainedBytes": 1,
        })
        data = Graph().parse(data=json.dumps(model), format="json-ld")
        shape = plan.shape_check(data)
        self.assertFalse(shape["conforms"])
        self.assertIn("SourceArtifact", shape["report"])


if __name__ == "__main__":
    unittest.main()
