import copy
import hashlib
import io
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import cli
from scripts import omc_presentation as model


class PresentationTests(unittest.TestCase):
    def setUp(self):
        self.graph = model.load()

    def node(self, uid):
        return next(n for n in self.graph["nodes"] if n["uid"] == uid)

    def check(self):
        return model.validate(self.graph)

    def edge(self, start, predicate, end):
        self.graph["edges"].append({"uid": "test:" + str(len(self.graph["edges"])),
            "source": start, "predicate": predicate, "target": end,
            "authority": "SECONDARY_AI", "relationship_status": "ANALYTIC_LINK"})

    def test_current_graph_and_feedback_cycle_validate(self):
        result = self.check()
        self.assertTrue(result["ok"])
        self.assertEqual(result["byte_checked_sources"], 7)
        self.assertEqual(result["reference_sources_not_rechecked"], 4)
        self.assertEqual(result["questions"], 8)

    def test_economy_question_never_invents_presentation_evidence(self):
        question = next(q for q in self.graph["competency_questions"] if q["uid"] == "Q05")
        result = model.query(self.graph, question)
        self.assertEqual({n["uid"] for n in result["sources"]}, {
            "omc:source:architecture", "omc:source:economy", "omc:source:energy", "omc:source:perspectives"})
        self.assertNotIn("seminar:2026-10", {n["source_ref"] for n in result["statements"]})

    def test_queries_use_edges_and_preserve_page_provenance(self):
        question = next(q for q in self.graph["competency_questions"] if q["uid"] == "Q01")
        result = model.query(self.graph, question)
        self.assertEqual({n["slide"] for n in result["statements"]}, {13})
        self.assertEqual(len(result["subjects"]), 3)
        self.assertEqual(result["sources"][0]["origin"]["repository"], "gj3447/HOW_TO_AGENT_UNIVERSE")
        # Removing evidence affects the computed answer, not a stored answer list.
        self.graph["edges"] = [e for e in self.graph["edges"] if e["predicate"] != "QUOTED_FROM"]
        self.assertEqual(model.query(self.graph, question)["sources"], [])

    def test_quote_drift_and_wrong_slide_fail(self):
        statement = self.node("omc:statement:dt")
        original = copy.deepcopy(statement)
        statement["quote"] += " 발명한 발언"
        with self.assertRaisesRegex(ValueError, "Quote mismatch"):
            self.check()
        statement.update(original)
        statement["slide"] = 12
        with self.assertRaisesRegex(ValueError, "Quote mismatch"):
            self.check()

    def test_source_and_ai_authority_promotion_fail(self):
        for uid in ("omc:claim:embodied-execution", "seminar:2026-10"):
            with self.subTest(uid=uid):
                node = self.node(uid)
                original = node["authority"]
                node["authority"] = "USER_PRIMARY"
                with self.assertRaisesRegex(ValueError, "authority mismatch|interpretation promoted"):
                    self.check()
                node["authority"] = original

    def test_experiments_cannot_claim_execution(self):
        self.node("omc:experiment:E1")["epistemic_state"] = "PASS"
        with self.assertRaisesRegex(ValueError, "Unproved state promoted"):
            self.check()

    def test_predicate_contract_cannot_weaken_validation(self):
        self.graph["predicates"]["DERIVED_FROM"]["out_min"] = 0
        with self.assertRaisesRegex(ValueError, "Predicate contract"):
            self.check()

    def test_duplicate_uid_and_dangling_endpoint_fail(self):
        self.graph["nodes"].append(copy.deepcopy(self.graph["nodes"][0]))
        with self.assertRaisesRegex(ValueError, "Duplicate/empty node UID"):
            self.check()
        self.graph["nodes"].pop()
        self.graph["edges"][0]["target"] = "absent"
        with self.assertRaisesRegex(ValueError, "missing endpoint"):
            self.check()

    def test_wrong_relation_type_and_duplicate_edge_fail(self):
        edge = self.graph["edges"][0]
        old = edge["target"]
        edge["target"] = "omc:experiment:E1"
        with self.assertRaisesRegex(ValueError, "domain/range"):
            self.check()
        edge["target"] = old
        self.graph["edges"].append({**edge, "uid": "duplicate-triple"})
        with self.assertRaisesRegex(ValueError, "Duplicate edge triple"):
            self.check()

    def test_quote_cardinality_and_attribution_fail(self):
        edge = next(e for e in self.graph["edges"] if e["source"] == "omc:statement:dt")
        edge["target"] = "omc:source:architecture"
        with self.assertRaisesRegex(ValueError, "attribution mismatch"):
            self.check()
        self.graph["edges"].remove(edge)
        with self.assertRaisesRegex(ValueError, "cardinality"):
            self.check()

    def test_requires_cycle_rejected_but_feedback_allowed(self):
        self.edge("omc:claim:physical-model", "REQUIRES", "omc:claim:embodied-execution")
        with self.assertRaisesRegex(ValueError, "dependency cycle"):
            self.check()
        self.graph["edges"][-1]["predicate"] = "MAY_ENABLE"
        self.assertTrue(self.check()["ok"])

    def test_missing_basis_and_wrong_competency_answers_fail(self):
        original = copy.deepcopy(self.graph)
        self.graph["edges"] = [e for e in self.graph["edges"] if not (
            e["source"] == "omc:claim:physical-model" and e["predicate"] == "DERIVED_FROM")]
        with self.assertRaisesRegex(ValueError, "cardinality"):
            self.check()
        for field in ("expected_sources", "expected_subjects"):
            self.graph = copy.deepcopy(original)
            self.graph["competency_questions"][0][field] = ["invented"]
            with self.assertRaisesRegex(ValueError, "Question Q01"):
                self.check()

    def test_source_digest_and_pdf_binding_fail(self):
        self.node("omc:source:architecture")["sha256"] = "0" * 64
        with self.assertRaisesRegex(ValueError, "digest mismatch"):
            self.check()
        self.graph = model.load()
        self.node("omc:source:pdf")["sha256"] = "0" * 64
        with self.assertRaisesRegex(ValueError, "PDF/transcript binding"):
            self.check()

    def test_missing_hydration_is_not_a_pass(self):
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaisesRegex(ValueError, "NOT_HYDRATED"):
                model.validate(self.graph, Path(directory))

    def test_foundation_reference_must_resolve(self):
        self.node("omc:reference:field")["external_uid"] = "claim:invented"
        with self.assertRaisesRegex(ValueError, "Reference UID absent"):
            self.check()

    def test_public_cli_routes_and_returns_nonzero_on_failure(self):
        for question, expected in (("Q01", 0), ("ABSENT", 1)):
            output = io.StringIO()
            with patch.object(cli.sys, "argv", ["cli.py", "philosophy", "query", "--question", question]), \
                 patch.object(cli.sys, "stdout", output):
                self.assertEqual(cli.main(), expected)
            self.assertEqual(json.loads(output.getvalue())["ok"], expected == 0)


class HydrationTests(unittest.TestCase):
    def test_exact_git_revision_and_corrupt_cache_never_use_working_tree(self):
        with tempfile.TemporaryDirectory() as directory:
            parent = Path(directory)
            root, checkout = parent / "omc", parent / "AGENT_UNIVERSE"
            root.mkdir()
            (checkout / "source").mkdir(parents=True)
            path = checkout / "source/seminar-20261021.slides.json"
            original = b'{"pinned": true}\n'
            path.write_bytes(original)

            def git(*args):
                return subprocess.run(["git", *args], cwd=checkout, capture_output=True, check=True).stdout

            git("init", "-q")
            git("add", "source")
            git("-c", "user.name=Graph test", "-c", "user.email=graph-test@example.invalid",
                "-c", "core.hooksPath=/dev/null", "commit", "--no-gpg-sign", "-qm", "fixture")
            source = copy.deepcopy(model.load()["nodes"][0])
            source.update(bytes=len(original), sha256=hashlib.sha256(original).hexdigest())
            source["path"] = ".local/philosophy-sources/" + source["sha256"] + ".json"
            source["origin"]["revision"] = git("rev-parse", "HEAD").decode().strip()
            path.write_text('{"pinned": false}')
            graph = {"nodes": [source]}
            self.assertEqual(model.hydrate(graph, root)["restored"], [source["uid"]])
            self.assertEqual((root / source["path"]).read_bytes(), original)
            self.assertEqual(model.hydrate(graph, root)["restored"], [])
            (root / source["path"]).write_text("corrupt")
            with self.assertRaisesRegex(ValueError, "digest mismatch"):
                model.hydrate(graph, root)
            self.assertEqual((root / source["path"]).read_text(), "corrupt")
            (root / source["path"]).unlink()
            source["origin"]["revision"] = "0" * 40
            with self.assertRaisesRegex(ValueError, "Pinned origin unavailable"):
                model.hydrate(graph, root)
            self.assertFalse((root / source["path"]).exists())


if __name__ == "__main__":
    unittest.main()
