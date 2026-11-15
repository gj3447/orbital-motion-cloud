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
from scripts import graph_checks as checks


class SourceChecksTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def pin(self, path, raw):
        (self.root / path).write_bytes(raw)
        return {"path": path, "sha256": hashlib.sha256(raw).hexdigest(), "bytes": len(raw)}

    def test_current_source_drift_and_size_fail_without_repinning(self):
        source = self.pin("source.txt", b"original")
        original_pin = copy.deepcopy(source)
        self.assertEqual(checks.source_bytes(self.root, source), b"original")
        (self.root / "source.txt").write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "digest mismatch"):
            checks.source_bytes(self.root, source)
        self.assertEqual(source, original_pin)
        (self.root / "source.txt").write_bytes(b"original")
        source["bytes"] += 1
        with self.assertRaisesRegex(ValueError, "size mismatch"):
            checks.source_bytes(self.root, source)

    def test_historical_pin_uses_original_commit_not_working_tree(self):
        source = self.pin("source.txt", b"historical evidence")

        def git(*args):
            return subprocess.run(["git", *args], cwd=self.root, capture_output=True, check=True).stdout

        git("init", "-q")
        git("add", "source.txt")
        git("-c", "user.name=Graph test", "-c", "user.email=graph-test@example.invalid",
            "-c", "core.hooksPath=/dev/null", "commit", "--no-gpg-sign", "-qm", "fixture")
        source["revision"] = git("rev-parse", "HEAD").decode().strip()
        (self.root / "source.txt").write_bytes(b"new working tree")
        self.assertEqual(checks.source_bytes(self.root, source), b"historical evidence")
        source["sha256"] = hashlib.sha256(b"new working tree").hexdigest()
        with self.assertRaisesRegex(ValueError, "digest mismatch"):
            checks.source_bytes(self.root, source)
        source["revision"] = "0" * 40
        with self.assertRaisesRegex(ValueError, "Historical source unavailable"):
            checks.source_bytes(self.root, source)
        source["revision"] = "HEAD"
        with self.assertRaisesRegex(ValueError, "Exact local Git revision"):
            checks.source_bytes(self.root, source)

    def test_path_escape_and_symlink_are_rejected(self):
        source = self.pin("source.txt", b"evidence")
        (self.root / "link.txt").symlink_to("source.txt")
        for path in ("../source.txt", str(self.root / "source.txt"), "link.txt"):
            with self.subTest(path=path), self.assertRaises(ValueError):
                checks.source_bytes(self.root, {**source, "path": path})

    def content_fixture(self):
        def row(path, authority):
            source = self.pin(path, path.encode())
            source["repository_path"] = source.pop("path")
            source["authority"] = authority
            return source
        data = {"schema": "apostle-content/1", "documents": [row("original.txt", "SOURCE_DOCUMENT")],
                "guides": [row("guide.md", "SECONDARY_AI")]}
        (self.root / "APOSTLE_CONTENT.json").write_text(json.dumps(data))
        return data

    def test_content_reports_both_archive_and_guide_drift(self):
        self.content_fixture()
        self.assertTrue(checks.check_content(self.root)["ok"])
        original = (self.root / "APOSTLE_CONTENT.json").read_bytes()
        (self.root / "original.txt").write_text("modified source")
        (self.root / "guide.md").write_text("modified guide")
        result = checks.check_content(self.root)
        self.assertFalse(result["ok"])
        self.assertEqual(len(result["errors"]), 2)
        self.assertEqual((self.root / "APOSTLE_CONTENT.json").read_bytes(), original)

    def test_content_duplicate_and_authority_promotion_fail(self):
        data = self.content_fixture()
        data["guides"][0]["authority"] = "USER_PRIMARY"
        data["documents"].append(copy.deepcopy(data["documents"][0]))
        (self.root / "APOSTLE_CONTENT.json").write_text(json.dumps(data))
        result = checks.check_content(self.root)
        self.assertFalse(result["ok"])
        self.assertEqual(len(result["errors"]), 2)

    def test_inventory_rejects_new_and_missing_graphs(self):
        (self.root / "graph").mkdir()
        for name in set(checks.CHECKS) | set(checks.AUXILIARY):
            (self.root / name).write_text("{}")
        self.assertTrue(checks.check_inventory(self.root)["ok"])
        (self.root / "graph/new-model.json").write_text("{}")
        (self.root / "graph/placement.usl.json").unlink()
        result = checks.check_inventory(self.root)
        self.assertFalse(result["ok"])
        self.assertEqual(result["errors"], ["Unregistered graph artifact: graph/new-model.json",
                                             "Missing graph artifact: graph/placement.usl.json"])


class FoundationTests(unittest.TestCase):
    def setUp(self):
        self.graph = json.loads((checks.ROOT / "graph/omc-foundations.json").read_bytes())

    def validate(self):
        return checks.check_foundations(checks.ROOT, self.graph)

    def test_current_foundation_preserves_conditional_cycles_and_external_limit(self):
        result = self.validate()
        self.assertTrue(result["ok"])
        self.assertEqual(result["external_sources_without_byte_pin"], 1)
        self.assertIn("not semantic proof", result["scope"])

    def test_duplicate_node_rejected(self):
        self.graph["nodes"].append(copy.deepcopy(self.graph["nodes"][0]))
        with self.assertRaisesRegex(ValueError, "Duplicate foundation node"):
            self.validate()

    def test_dangling_endpoint_rejected(self):
        self.graph["edges"][0]["target"] = "missing"
        with self.assertRaisesRegex(ValueError, "missing endpoint"):
            self.validate()

    def test_interpretation_cannot_become_user_canon(self):
        next(n for n in self.graph["nodes"] if n["type"] == "Claim")["authority"] = "USER_PRIMARY"
        with self.assertRaisesRegex(ValueError, "AI interpretation promoted"):
            self.validate()

    def test_claim_source_and_edge_must_agree(self):
        next(e for e in self.graph["edges"] if e["predicate"] == "DERIVED_FROM")["target"] = "source:technical-flywheel"
        with self.assertRaisesRegex(ValueError, "Claim attribution mismatch"):
            self.validate()

    def test_stage_cardinality_is_checked(self):
        stage = next(n["uid"] for n in self.graph["nodes"] if n["type"] == "Stage")
        self.graph["edges"] = [e for e in self.graph["edges"] if e["source"] != stage]
        with self.assertRaisesRegex(ValueError, "Foundation cardinality"):
            self.validate()

    def test_dependency_cycle_rejected_even_with_matching_claim_field(self):
        node = next(n for n in self.graph["nodes"] if n["type"] == "Claim")
        node["depends_on"].append(node["uid"])
        self.graph["edges"].append({"uid": "test:cycle", "source": node["uid"], "target": node["uid"],
                                    "predicate": "REQUIRES", "authority": "SECONDARY_AI", "relationship_status": "PROPOSED"})
        with self.assertRaisesRegex(ValueError, "dependency cycle"):
            self.validate()

    def test_missing_competency_answer_rejected(self):
        self.graph["competency_questions"][0]["answers"][0] = "claim:missing"
        with self.assertRaisesRegex(ValueError, "Missing foundation answer reference"):
            self.validate()


class EntryPointTests(unittest.TestCase):
    def test_owner_shacl_contracts_preserve_success_and_failure(self):
        for shacl, expected in ((True, True), ({"conforms": True}, True), ("PASS", True),
                                (False, False), ({"conforms": False}, False), ("FAIL", False),
                                ("false", False), ({"conforms": "true"}, False), (None, False)):
            result = {"status": "PASS", "shacl": shacl}
            with self.subTest(shacl=shacl), patch.object(checks.subprocess, "run", return_value=
                    subprocess.CompletedProcess(["validator"], 0, json.dumps(result), "")):
                checked = checks.check_command(checks.ROOT, ["validator"])
                self.assertEqual(checked["ok"], expected)
                if expected:
                    self.assertIs(checked["shacl"], True)

    def test_validator_requires_positive_result_and_zero_exit(self):
        cases = [({"ok": True}, 0, True), ({"status": "PASS"}, 0, True),
                 ({"status": "NOT_HYDRATED"}, 0, False), ({}, 0, False),
                 ({"ok": False, "status": "PASS"}, 0, False), ({"status": "PASS"}, 1, False)]
        for output, code, expected in cases:
            with self.subTest(output=output, code=code), patch.object(checks.subprocess, "run", return_value=
                    subprocess.CompletedProcess(["validator"], code, json.dumps(output), "")):
                self.assertEqual(checks.check_command(checks.ROOT, ["validator"])["ok"], expected)

    def test_missing_dependency_timeout_and_invalid_output_fail(self):
        for error in (FileNotFoundError("node unavailable"), subprocess.TimeoutExpired(["validator"], 60)):
            with self.subTest(error=error), patch.object(checks.subprocess, "run", side_effect=error):
                self.assertFalse(checks.check_command(checks.ROOT, ["validator"])["ok"])
        with patch.object(checks.subprocess, "run", return_value=subprocess.CompletedProcess(["validator"], 0, "invalid json", "")):
            self.assertFalse(checks.check_command(checks.ROOT, ["validator"])["ok"])

    def test_aggregate_continues_after_failure(self):
        with patch.object(checks, "CHECKS", {"graph/first.json": ["first"], "graph/second.json": ["second"]}), \
             patch.object(checks, "check_inventory", return_value={"ok": True}), \
             patch.object(checks, "check_content", return_value={"ok": True}), \
             patch.object(checks, "check_command", side_effect=[{"ok": False}, {"ok": True}]) as run:
            result = checks.check_all()
        self.assertFalse(result["ok"])
        self.assertEqual(run.call_count, 2)
        self.assertTrue(result["graphs"]["graph/second.json"]["ok"])
        self.assertEqual(result["errors"], ["graph/first.json"])

    def test_public_check_propagates_graph_failure(self):
        for passed in (False, True):
            output = io.StringIO()
            with self.subTest(passed=passed), patch.object(checks, "check_all", return_value={
                    "ok": passed, "errors": [] if passed else ["graph/placement.json"]}), \
                 patch.object(cli.sys, "argv", ["cli.py", "check"]), patch.object(cli.sys, "stdout", output):
                code = cli.main()
            value = json.loads(output.getvalue())
            self.assertEqual(code, 0 if passed else 1)
            self.assertEqual(value["ok"], passed)
            self.assertEqual(value["graph_checks"]["ok"], passed)
            self.assertEqual(value["pin_verification"], "PIN_METADATA_ONLY")


if __name__ == "__main__":
    unittest.main()
