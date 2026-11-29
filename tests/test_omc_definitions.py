"""Definition questions and provenance counterexamples for the OMC reading graph."""
import copy
import hashlib
import json
import subprocess
import sys
import unittest
from unittest.mock import patch

from scripts import omc_definitions as definitions


class DefinitionGraphTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.graph = definitions.load()

    def test_proposal_cli_matches_the_d08_output_and_anchors_both_surfaces(self):
        from scripts import development_plan

        packet = json.loads(subprocess.check_output(
            [sys.executable, "-B", "cli.py", "definition", "proposal"], cwd=definitions.ROOT))
        rows = development_plan.model_check(development_plan.load())
        contract = rows[development_plan.NS + "output:d08"]
        self.assertTrue(set(contract["requiredFields"]).issubset(packet))
        self.assertEqual((packet["status"], packet["subject_uid"]), ("DRAFT", definitions.CONCEPT))
        kg, module = packet["proposed_changes"]
        self.assertEqual(module["persona_uid"], definitions.SUBJECT)
        self.assertEqual(module["base_sha256"], hashlib.sha256(
            (definitions.ROOT / module["target"]).read_bytes()).hexdigest())
        self.assertEqual(module["proposed_definition_refs"]["claim_uids"],
                         [claim["claim_uid"] for claim in kg["candidate_claims"]])
        self.assertTrue(all(claim["authority"] == "SECONDARY_AI" for claim in kg["candidate_claims"]))
        for ref in packet["source_refs"]:
            self.assertEqual(ref["authority"], "USER_PRIMARY")
            source = ref["source"]
            self.assertEqual(hashlib.sha256((definitions.ROOT / source["path"]).read_bytes()).hexdigest(),
                             source["sha256"])
        self.assertEqual(len(packet["unresolved_items"]), 2)
        self.assertEqual(packet["recorded_decisions"], [])

    def test_recorded_relation_does_not_select_publication(self):
        from scripts import development_plan

        model = development_plan.load()
        uid = development_plan.NS + "resolution-step:d08-user-decision"
        proof = development_plan.NS + "source:test-relation-decision"
        step = next(row for row in model["@graph"] if row["id"] == uid)
        model["@graph"].append({"id": proof, "type": "SourceArtifact", "label": "fixture",
                                "authority": "USER_PRIMARY", "sourceStatus": "INLINE_QUOTE",
                                "sourceKind": "USER_MESSAGE", "quote": "fixture: 관계 판정 보류"})
        step.update(stepState="VERIFIED", proof=proof, evidence=[proof])
        with patch.object(development_plan, "load", return_value=model):
            packet = definitions.proposal(self.graph)
        self.assertEqual([item["step"] for item in packet["unresolved_items"]],
                         [development_plan.NS + "resolution-step:d08-publication-decision"])
        self.assertEqual(packet["recorded_decisions"][0]["source_uid"], proof)

    def test_proposal_rejects_a_claim_bound_to_the_other_subject(self):
        graph = copy.deepcopy(self.graph)
        claim = next(row for row in graph["@graph"] if row["id"].endswith(":claim:multicluster-p2p-os"))
        claim["about"] = definitions.SUBJECT
        with self.assertRaisesRegex(ValueError, "Missing project definition"):
            definitions.proposal(graph)

    def test_names_find_both_subjects_and_exact_uid_narrows(self):
        for name in ("입운구", "입체운행구름", "OMC", "Orbital Motion Cloud"):
            with self.subTest(name=name):
                subjects = definitions.query(self.graph, name=name)["subjects"]
                self.assertEqual({row["id"] for row in subjects}, {definitions.SUBJECT, definitions.CONCEPT})
        for uid in (definitions.SUBJECT, definitions.CONCEPT):
            claims = definitions.query(self.graph, name=uid)["claims"]
            self.assertEqual({row["about"] for row in claims}, {uid})
        for unrelated in ("OM", "OMD", "비행기맨"):
            with self.assertRaises(ValueError):
                definitions.query(self.graph, name=unrelated)

    def test_core_function_and_example_follow_different_sources(self):
        claims = definitions.query(self.graph, facet="리밸런싱", name=definitions.CONCEPT)["claims"]
        by_id = {claim["id"]: claim for claim in claims}
        core = by_id["urn:omc:definition:claim:core"]
        placement = by_id["urn:omc:definition:claim:placement"]
        self.assertEqual(placement["aspectOf"], core["id"])
        self.assertTrue(any(
            e["authority"] == "USER_PRIMARY" and e["date"] == "2026-11-11"
            and "컴퓨터 클러스터 인터넷 자원 리밸런싱" in e["quote"]
            and "core-resource-rebalancing" in e["source"]["path"] for e in core["evidence"]))
        self.assertTrue(any("역할중 하나" in e["quote"] and e["date"] == "2026-10-10"
                            for e in placement["evidence"]))

    def test_os_definition_applies_to_the_project_and_retains_user_attribution(self):
        claims = definitions.query(self.graph, facet="멀티클러스터OS", name=definitions.CONCEPT)["claims"]
        self.assertEqual(len(claims), 1)
        claim = claims[0]
        self.assertIn("omc:architecture:scope:multicluster-p2p-os", claim["relatedUid"])
        self.assertEqual(claim["authority"], "SECONDARY_AI")
        self.assertEqual(claim["evidence"][0]["authority"], "USER_PRIMARY")
        self.assertIn("멀티 클러스터 기반의 os", claim["evidence"][0]["quote"])
        self.assertEqual(definitions.query(
            self.graph, facet="멀티클러스터OS", name=definitions.SUBJECT)["claims"], [])

    def test_perspectives_and_quoted_philosophy_keep_authority(self):
        views = definitions.query(self.graph, name=definitions.SUBJECT, facet="관점")["claims"]
        self.assertEqual({v["id"] for v in views if v["status"] == "OPEN"},
                         {"urn:omc:definition:claim:walker"})
        self.assertTrue(any("디멘션 워커가 보는 omc" in e["quote"] and e["authority"] == "USER_PRIMARY"
                            for v in views for e in v["evidence"]))
        philosophy = definitions.query(self.graph, facet="철학")["claims"]
        energy = next(row for row in philosophy if row["id"].endswith(":energy"))
        self.assertEqual(energy["authority"], "SECONDARY_AI")
        self.assertTrue(any("원리를 동작하게" in e["quote"] and e["authority"] == "SOURCE_DOCUMENT"
                            for e in energy["evidence"]))

    def test_current_roster_points_to_its_own_history(self):
        rows = definitions.query(self.graph, facet="조직", name=definitions.SUBJECT)["claims"]
        roster = next(row for row in rows if row["id"].endswith(":commanders"))
        old = next(row for row in rows if row["id"] == roster["supersedes"])
        self.assertEqual(old["status"], "HISTORICAL")
        self.assertTrue(any("CRL" in e["quote"] and "HSWM" in e["quote"] for e in roster["evidence"]))
        self.assertTrue(any("옴마니반메훔" in e["quote"] for e in old["evidence"]))

    def test_graph_passes_and_rejects_invalid_provenance_and_relations(self):
        self.assertTrue(definitions.validate(self.graph)["ok"])
        bad_cases = [
            ("claim:core", {"id": "urn:omc:definition:claim:placement"}),
            ("claim:core", {"authority": "USER_PRIMARY"}),
            ("claim:core", {"derivedFrom": ["urn:omc:definition:claim:placement"]}),
            ("claim:core", {"about": "missing:uid"}),
            ("claim:core", {"aspectOf": "urn:omc:definition:claim:placement"}),
            ("claim:core", {"supersedes": "urn:omc:definition:claim:placement"}),
            ("excerpt:physical", {"quote": "this was never said"}),
            ("excerpt:physical", {"locator": "L13-L16"}),
            ("excerpt:energy", {"authority": "USER_PRIMARY"}),
        ]
        for suffix, change in bad_cases:
            with self.subTest(suffix=suffix, field=list(change)):
                graph = copy.deepcopy(self.graph)
                row = next(n for n in graph["@graph"] if n["id"] == "urn:omc:definition:" + suffix)
                row.update(change)
                with self.assertRaises(ValueError):
                    definitions.validate(graph)

    def test_mixed_record_cannot_attribute_editorial_prose_to_user(self):
        graph = copy.deepcopy(self.graph)
        e = next(n for n in graph["@graph"] if n["id"].endswith(":excerpt:physical"))
        e.update(locator="L9-L16", quote="최적 성능을 달성했다는 관측이 아니다.")
        with self.assertRaises(ValueError):
            definitions.validate(graph)

    def test_orphan_and_wrong_source_revision_fail(self):
        graph = copy.deepcopy(self.graph)
        source = next(n for n in graph["@graph"] if n["type"] == "Source")
        source["sha256"] = "0" * 64
        with self.assertRaises(ValueError):
            definitions.validate(graph)
        graph = copy.deepcopy(self.graph)
        excerpt = next(n for n in graph["@graph"] if n["type"] == "Excerpt")
        graph["@graph"].append(dict(excerpt, id="urn:omc:definition:excerpt:orphan"))
        with self.assertRaises(ValueError):
            definitions.validate(graph)
