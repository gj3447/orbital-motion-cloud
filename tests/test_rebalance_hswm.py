import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest

from scripts import rebalance_hswm as hswm
from scripts.placement import Refused


class HswmBridgeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name) / "hswm"; self.root.mkdir()
        for relative, text in ((hswm.MANIFEST, "manifest"), (hswm.LAUNCHER, "launcher"),
                               (hswm.RUNTIME, "runtime"), ("ontology/example.json", "bundle")):
            path = self.root / relative; path.parent.mkdir(parents=True, exist_ok=True); path.write_text(text)
        source = self.root / "docs/source.txt"; source.parent.mkdir(parents=True); source.write_text("source")
        self.context = {"usl_graph": {"schema": "usl-resource-graph/v1"}, "hswm": "read-set"}

    def tearDown(self): self.temp.cleanup()

    def _reply(self, command):
        common = {"schema_version": hswm.WORKSPACE_SCHEMA, "scope": "READ_ONLY_WORKTREE_OBSERVATION",
                  "claim_ceiling": "TEST_ONLY", "manifest": hswm.MANIFEST}
        bundle_sha = hashlib.sha256((self.root / "ontology/example.json").read_bytes()).hexdigest()
        if command == "show": return {**common, "entry": {"id": "example", "bundle": "ontology/example.json"},
                                       "bundle": {"path": "ontology/example.json", "sha256": bundle_sha, "byteLength": 6, "bundleUid": "sym:AbstractNode:example"}}
        if command == "bindings": return {**common, "id": "example", "worktreeBindingsMatch": True,
                                            "rows": [{"path": "docs/source.txt", "sha256": hashlib.sha256((self.root / "docs/source.txt").read_bytes()).hexdigest(), "actualSha256": hashlib.sha256((self.root / "docs/source.txt").read_bytes()).hexdigest(), "status": "MATCH"}]}
        return {**common, "id": "example", "selectedSources": [{"id": "example", "binding": "CURRENT_OBSERVED", "sha256": bundle_sha}], "conforms": True, "worktreeBindingsMatch": True, "structuralIssues": [], "shapes": [{"conforms": True, "results": []}], "bindingSummary": {"MATCH": 1}, "interpretation": "read-only"}

    def _runner(self, argv, **kwargs):
        command = argv[1]
        return type("Result", (), {"returncode": 0, "stdout": json.dumps(self._reply(command)), "stderr": ""})()

    def test_capture_and_fast_pin_check_bind_context_without_execution_authority(self):
        value = hswm.capture(self.root, "example", self.context, runner=self._runner)
        self.assertEqual(value["status"], "VERIFIED_READ_ONLY")
        self.assertEqual(value["execution_authority"], "NOT_CONNECTED")
        checked = hswm.validate_binding(value, self.context, self.root)
        self.assertEqual(checked["status"], "VERIFIED_READ_ONLY")

    def test_rejects_context_or_current_byte_drift(self):
        value = hswm.capture(self.root, "example", self.context, runner=self._runner)
        with self.assertRaisesRegex(Refused, "semantic context"):
            hswm.validate_binding(value, {"different": True}, self.root)
        (self.root / "ontology/example.json").write_text("changed")
        with self.assertRaisesRegex(Refused, "bundle changed"):
            hswm.validate_binding(value, self.context, self.root)

    def test_rejects_referenced_binding_source_drift_or_unsafe_path(self):
        value = hswm.capture(self.root, "example", self.context, runner=self._runner)
        (self.root / "docs/source.txt").write_text("changed")
        with self.assertRaisesRegex(Refused, "binding source"):
            hswm.validate_binding(value, self.context, self.root)
        (self.root / "docs/source.txt").write_text("source")
        def unsafe(argv, **kwargs):
            result = self._reply(argv[1])
            if argv[1] == "bindings": result["rows"][0]["path"] = "../outside"
            return type("Result", (), {"returncode": 0, "stdout": json.dumps(result), "stderr": ""})()
        with self.assertRaisesRegex(Refused, "relative path"):
            hswm.capture(self.root, "example", self.context, runner=unsafe)
        source = self.root / "docs/source.txt"
        source.unlink(); os.symlink("../source.txt", source)
        with self.assertRaisesRegex(Refused, "Symlink"):
            hswm.validate_binding(value, self.context, self.root)

    def test_capture_rejects_nonmatching_or_nonconforming_native_results(self):
        def bad(argv, **kwargs):
            result = self._reply(argv[1])
            if argv[1] == "bindings": result["rows"][0]["status"] = "WORKTREE_DIFFERS"
            return type("Result", (), {"returncode": 0, "stdout": json.dumps(result), "stderr": ""})()
        with self.assertRaisesRegex(Refused, "binding"):
            hswm.capture(self.root, "example", self.context, runner=bad)

if __name__ == "__main__": unittest.main()
