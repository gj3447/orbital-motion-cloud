import hashlib
import json
from pathlib import Path
import tempfile
import unittest

from scripts import rebalance_canonical as canonical
from scripts import rebalance
from scripts.placement import Refused
from tests.test_rebalance import NOW, cluster


class CanonicalReadsetBridgeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(); self.root = Path(self.temp.name) / "owner"; self.root.mkdir()
        self.launcher = self.root / "bin/export"; self.launcher.parent.mkdir(); self.launcher.write_text("#!/bin/sh\n")
        self.context = {"usl_graph": {"schema": "usl-resource-graph/v1"}, "hswm_read_set": {"uid": "readset:one"}}
        self.registration = {"schema": canonical.REGISTRATION_SCHEMA, "owner_root": str(self.root), "launcher_path": "bin/export",
                             "launcher_sha256": hashlib.sha256(self.launcher.read_bytes()).hexdigest(), "arguments": ["export"], "timeout_seconds": 5}

    def tearDown(self): self.temp.cleanup()

    def exported(self):
        return {"schema": canonical.EXPORT_SCHEMA, "status": "VERIFIED_READ_ONLY", "scope": canonical.SCOPE,
                "execution_authority": "NOT_CONNECTED", "semantic_context_digest": canonical.digest(self.context),
                "canonical": {"schema_version": "hswm:v2", "lineage_id": "lineage:omc", "state_revision": 4,
                              "state_digest": "sha256:" + "a" * 64},
                "atoms": [{"schema_version": "hswm:v2", "lineage_id": "lineage:omc", "atom_uid": "atom:gpu",
                           "revision_id": 4, "content_sha256": "sha256:" + "b" * 64}]}

    def runner(self, argv, **kwargs):
        self.assertEqual(argv[-2:], ["--semantic-context-digest", canonical.digest(self.context)])
        return type("Result", (), {"returncode": 0, "stdout": json.dumps(self.exported()), "stderr": ""})()

    def pinned_registration(self, read_set=None):
        config = self.root / ".hswm-local/config.json"; config.parent.mkdir(exist_ok=True)
        schema, runtime = self.root / "schema.json", self.root / "runtime-export"
        read_set = [{"schemaVersion": "hswm:v2", "lineageId": "lineage:omc", "atomUid": "atom:gpu", "revisionId": 4}] if read_set is None else read_set
        config.write_text(json.dumps({"schemaPath": "../schema.json", "readSet": read_set,
                                      "semanticContextDigest": canonical.digest(self.context)}))
        schema.write_text('{"schema":"fixed"}')
        runtime.write_text("fixed runtime")
        files = [config, schema, runtime]
        manifest = self.root / "runtime-closure.json"
        manifest.write_text(json.dumps({"schema": canonical.DEPENDENCY_MANIFEST_SCHEMA,
                                        "config_path": ".hswm-local/config.json", "schema_path": "schema.json",
                                        "files": [{"path": str(file.relative_to(self.root)),
                                                   "sha256": hashlib.sha256(file.read_bytes()).hexdigest(),
                                                   "size_bytes": file.stat().st_size} for file in files]}))
        return {"schema": canonical.REGISTRATION_PINNED_SCHEMA, "owner_root": str(self.root), "launcher_path": "bin/export",
                "launcher_sha256": hashlib.sha256(self.launcher.read_bytes()).hexdigest(), "arguments": ["export"], "timeout_seconds": 5,
                "dependency_manifest_path": "runtime-closure.json", "dependency_manifest_sha256": hashlib.sha256(manifest.read_bytes()).hexdigest()}

    def test_capture_binds_pinned_owner_exporter_and_exact_context(self):
        binding = canonical.capture(self.registration, self.context, runner=self.runner)
        checked = canonical.validate_binding(binding, self.registration, self.context)
        self.assertEqual(checked["atom_count"], 1)
        self.assertEqual(binding["execution_authority"], "NOT_CONNECTED")

    def test_refuses_source_context_or_atom_revision_drift(self):
        binding = canonical.capture(self.registration, self.context, runner=self.runner)
        self.launcher.write_text("changed")
        with self.assertRaisesRegex(Refused, "bytes changed"):
            canonical.validate_binding(binding, self.registration, self.context)
        self.launcher.write_text("#!/bin/sh\n")
        with self.assertRaisesRegex(Refused, "semantic context"):
            canonical.validate_binding(binding, self.registration, {"changed": True})
        def duplicate(argv, **kwargs):
            value = self.exported(); value["atoms"].append(dict(value["atoms"][0]))
            return type("Result", (), {"returncode": 0, "stdout": json.dumps(value), "stderr": ""})()
        with self.assertRaisesRegex(Refused, "Duplicate"):
            canonical.capture(self.registration, self.context, runner=duplicate)

    def test_recapture_refuses_canonical_store_drift_and_output_flood(self):
        binding = canonical.capture(self.registration, self.context, runner=self.runner)
        def changed_store(argv, **kwargs):
            value = self.exported(); value["atoms"][0]["content_sha256"] = "sha256:" + "c" * 64
            return type("Result", (), {"returncode": 0, "stdout": json.dumps(value), "stderr": ""})()
        with self.assertRaisesRegex(Refused, "differs"):
            canonical.recapture_binding(binding, self.registration, self.context, runner=changed_store)
        def flooded(argv, **kwargs):
            return type("Result", (), {"returncode": 0, "stdout": "x" * (canonical.MAX_OUTPUT_BYTES + 1), "stderr": ""})()
        with self.assertRaisesRegex(Refused, "exceeds"):
            canonical.capture(self.registration, self.context, runner=flooded)

    def test_default_runner_stops_flood_and_post_capture_launcher_drift(self):
        self.launcher.write_text("#!/bin/sh\nhead -c 2097153 /dev/zero\n")
        self.launcher.chmod(0o755)
        self.registration["launcher_sha256"] = hashlib.sha256(self.launcher.read_bytes()).hexdigest()
        with self.assertRaisesRegex(Refused, "stdout exceeds bound"):
            canonical.capture(self.registration, self.context)
        self.launcher.write_text("#!/bin/sh\n")
        self.launcher.chmod(0o755)
        self.registration["launcher_sha256"] = hashlib.sha256(self.launcher.read_bytes()).hexdigest()
        def replaces_launcher(argv, **kwargs):
            value = self.exported()
            self.launcher.write_text("#!/bin/sh\n# replaced\n")
            return type("Result", (), {"returncode": 0, "stdout": json.dumps(value), "stderr": ""})()
        with self.assertRaisesRegex(Refused, "changed during capture"):
            canonical.capture(self.registration, self.context, runner=replaces_launcher)

    def test_refuses_unpinned_or_unexpected_export_shape(self):
        bad = dict(self.registration); bad["launcher_path"] = "../outside"
        with self.assertRaisesRegex(Refused, "path"):
            canonical.capture(bad, self.context, runner=self.runner)
        def fake(argv, **kwargs):
            value = self.exported(); value["execution_authority"] = "READY"
            return type("Result", (), {"returncode": 0, "stdout": json.dumps(value), "stderr": ""})()
        with self.assertRaisesRegex(Refused, "scope"):
            canonical.capture(self.registration, self.context, runner=fake)

    def test_planner_requires_registered_binding_only_when_policy_opted_in(self):
        registry, state, observations = cluster()
        registry["policy"]["require_canonical_readset"] = True
        with self.assertRaisesRegex(Refused, "Canonical owner read-set required"):
            rebalance.make_plan(registry, state, observations, now=NOW)
        self.context = state["semantic_context"]
        binding = canonical.capture(self.registration, self.context, runner=self.runner)
        registry["canonical_readset_registration"] = self.registration
        registry["canonical_readset_binding"] = binding
        with self.assertRaisesRegex(Refused, "dependency-pinned"):
            rebalance.make_plan(registry, state, observations, now=NOW)
        registration = self.pinned_registration()
        binding = canonical.capture(registration, self.context, runner=self.runner)
        registry["canonical_readset_registration"] = registration
        registry["canonical_readset_binding"] = binding
        self.assertIn(rebalance.make_plan(registry, state, observations, now=NOW)["status"], {"READY", "HOLD", "BLOCKED"})

    def test_planner_refuses_non_boolean_canonical_policy(self):
        registry, state, observations = cluster()
        registry["policy"]["require_canonical_readset"] = "yes"
        with self.assertRaisesRegex(Refused, "Invalid policy require_canonical_readset"):
            rebalance.make_plan(registry, state, observations, now=NOW)

    def test_registration_rejects_non_export_operation(self):
        bad = dict(self.registration); bad["arguments"] = ["query", "atom:gpu"]
        with self.assertRaisesRegex(Refused, "fixed export"):
            canonical.capture(bad, self.context, runner=self.runner)

    def test_pinned_config_requires_nonempty_exact_export_coverage(self):
        with self.assertRaisesRegex(Refused, "read-set bound"):
            canonical.capture(self.pinned_registration([]), self.context, runner=self.runner)
        wrong_revision = [{"schemaVersion": "hswm:v2", "lineageId": "lineage:omc", "atomUid": "atom:gpu", "revisionId": 3}]
        with self.assertRaisesRegex(Refused, "pinned config read-set"):
            canonical.capture(self.pinned_registration(wrong_revision), self.context, runner=self.runner)
        incomplete = [{"schemaVersion": "hswm:v2", "lineageId": "lineage:omc", "atomUid": "atom:gpu", "revisionId": 4},
                      {"schemaVersion": "hswm:v2", "lineageId": "lineage:omc", "atomUid": "atom:missing", "revisionId": 1}]
        with self.assertRaisesRegex(Refused, "pinned config read-set"):
            canonical.capture(self.pinned_registration(incomplete), self.context, runner=self.runner)

    def test_pinned_registration_checks_complete_runtime_closure_before_and_after_real_process(self):
        config = self.root / ".hswm-local/config.json"; config.parent.mkdir()
        schema = self.root / "schema.json"
        payload = json.dumps(self.exported())
        runtime = self.root / "runtime-export"
        config.write_text(json.dumps({"schemaPath": "../schema.json", "readSet": [{"schemaVersion": "hswm:v2", "lineageId": "lineage:omc", "atomUid": "atom:gpu", "revisionId": 4}], "semanticContextDigest": canonical.digest(self.context)}))
        schema.write_text('{"schema":"fixed"}')
        runtime.write_text("#!/bin/sh\nprintf '%s\\n' '" + payload.replace("'", "'\\\"'\\\"'") + "'\n")
        runtime.chmod(0o755)
        self.launcher.write_text("#!/bin/sh\nexec \"$(dirname \"$0\")/../runtime-export\"\n")
        self.launcher.chmod(0o755)
        closure = {"schema": canonical.DEPENDENCY_MANIFEST_SCHEMA, "config_path": ".hswm-local/config.json", "schema_path": "schema.json", "files": []}
        for file in (config, schema, runtime):
            closure["files"].append({"path": str(file.relative_to(self.root)), "sha256": hashlib.sha256(file.read_bytes()).hexdigest(), "size_bytes": file.stat().st_size})
        manifest = self.root / "runtime-closure.json"; manifest.write_text(json.dumps(closure))
        registration = {"schema": canonical.REGISTRATION_PINNED_SCHEMA, "owner_root": str(self.root), "launcher_path": "bin/export",
                        "launcher_sha256": hashlib.sha256(self.launcher.read_bytes()).hexdigest(), "arguments": ["export"], "timeout_seconds": 5,
                        "dependency_manifest_path": "runtime-closure.json", "dependency_manifest_sha256": hashlib.sha256(manifest.read_bytes()).hexdigest()}
        binding = canonical.capture(registration, self.context)
        self.assertEqual(binding["export"]["canonical"]["state_revision"], 4)
        config.write_text(json.dumps({"schemaPath": "../schema.json", "readSet": [{"schemaVersion": "hswm:v2", "lineageId": "lineage:omc", "atomUid": "atom:gpu", "revisionId": 4}], "semanticContextDigest": canonical.digest(self.context), "drift": True}))
        with self.assertRaisesRegex(Refused, "dependency bytes changed"):
            canonical.validate_binding(binding, registration, self.context)

if __name__ == "__main__": unittest.main()
