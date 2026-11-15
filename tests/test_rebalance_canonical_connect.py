import copy
import importlib
import json
from pathlib import Path
import tempfile
import unittest

from scripts import rebalance_canonical as canonical
from scripts.placement import Refused
from tests.test_rebalance import cluster


# Import the fixture module, rather than its TestCase into discovery.
canonical_fixture = importlib.import_module("tests.test_rebalance_canonical")


class CanonicalConnectTests(unittest.TestCase):
    def setUp(self):
        self.fixture = canonical_fixture.CanonicalReadsetBridgeTests("test_capture_binds_pinned_owner_exporter_and_exact_context")
        self.fixture.setUp()
        self.temp = tempfile.TemporaryDirectory()
        self.work = Path(self.temp.name)
        registry, state, _observations = cluster()
        self.fixture.context = state["semantic_context"]
        registry["policy"]["require_canonical_readset"] = False
        self.registry = self.work / "registry.json"; self.state = self.work / "state.json"
        self.registration = self.work / "registration.json"; self.output = self.work / "connected.json"
        self.registry.write_text(json.dumps(registry)); self.state.write_text(json.dumps(state))
        self.registration.write_text(json.dumps(self.fixture.pinned_registration()))

    def tearDown(self):
        self.temp.cleanup(); self.fixture.tearDown()

    def connect(self, runner=None):
        return canonical.connect(self.registry, self.state, self.registration, self.output,
                                 **({} if runner is None else {"runner": runner}))

    def test_connect_pins_v2_capture_and_preserves_state_semantic_bytes(self):
        original_state = self.state.read_bytes()
        summary = self.connect(self.fixture.runner)
        value = json.loads(self.output.read_text())
        self.assertEqual(self.state.read_bytes(), original_state)
        self.assertTrue(value["policy"]["require_canonical_readset"])
        self.assertEqual(value["canonical_readset_registration"], json.loads(self.registration.read_text()))
        self.assertIn("canonical_readset_binding", value)
        self.assertEqual(summary["status"], "CONNECTED_READ_ONLY")

    def test_identical_output_is_idempotent_but_different_existing_output_refuses(self):
        self.connect(self.fixture.runner)
        first = self.output.read_bytes()
        self.assertEqual(self.connect(self.fixture.runner)["status"], "CONNECTED_READ_ONLY")
        self.assertEqual(self.output.read_bytes(), first)
        self.output.write_text(json.dumps({"different": True}))
        with self.assertRaises(Refused): self.connect(self.fixture.runner)

    def test_idempotency_compares_json_types_and_does_not_accept_false_as_zero(self):
        self.connect(self.fixture.runner)
        value = json.loads(self.output.read_text())
        self.assertEqual(value["policy"]["min_gain_fraction"], 0)
        value["policy"]["min_gain_fraction"] = False
        self.output.write_text(json.dumps(value))
        before = self.output.read_bytes()
        with self.assertRaisesRegex(Refused, "different content"):
            self.connect(self.fixture.runner)
        self.assertEqual(self.output.read_bytes(), before)

    def test_owner_context_mapping_is_checked_before_export(self):
        self.fixture.context = {"different": "owner-selected task"}
        self.registration.write_text(json.dumps(self.fixture.pinned_registration()))
        with self.assertRaisesRegex(Refused, "different semantic context"):
            self.connect(lambda *_a, **_k: self.fail("unrelated context must not invoke exporter"))
        self.assertFalse(self.output.exists())

    def test_missing_or_malformed_or_v1_registration_refuses(self):
        self.registration.unlink()
        with self.assertRaises(Refused): self.connect(self.fixture.runner)
        self.registration.write_text("[]")
        with self.assertRaises(Refused): self.connect(self.fixture.runner)
        v1 = copy.deepcopy(self.fixture.registration)
        self.registration.write_text(json.dumps(v1))
        with self.assertRaises(Refused): self.connect(self.fixture.runner)

    def test_output_symlink_or_input_collision_refuses_before_export(self):
        self.output.symlink_to(self.registry)
        with self.assertRaises(Refused): self.connect(lambda *_a, **_k: self.fail("export"))
        self.output.unlink()
        with self.assertRaises(Refused):
            canonical.connect(self.registry, self.state, self.registration, self.registry,
                              runner=lambda *_a, **_k: self.fail("export"))

    def test_runner_input_drift_before_publish_refuses_without_output(self):
        def changed(argv, **kwargs):
            result = self.fixture.runner(argv, **kwargs)
            self.registry.write_text(json.dumps({"changed": True}))
            return result
        with self.assertRaises(Refused): self.connect(changed)
        self.assertFalse(self.output.exists())

    def test_check_refuses_registration_or_native_export_drift_without_writing(self):
        self.connect(self.fixture.runner)
        connected = json.loads(self.output.read_text()); self.registry.write_text(json.dumps(connected))
        before = self.registry.read_bytes()
        self.fixture.launcher.write_text("changed")
        with self.assertRaises(Refused): canonical.check_connection(self.registry, self.state, runner=self.fixture.runner)
        self.assertEqual(self.registry.read_bytes(), before)

    def test_check_recaptures_current_binding_read_only_and_rejects_missing_binding(self):
        self.connect(self.fixture.runner)
        connected = json.loads(self.output.read_text())
        self.registry.write_text(json.dumps(connected))
        checked = canonical.check_connection(self.registry, self.state, runner=self.fixture.runner)
        self.assertEqual(checked["status"], "VERIFIED_READ_ONLY")
        original = json.loads(self.registry.read_text()); original.pop("canonical_readset_binding")
        self.registry.write_text(json.dumps(original))
        with self.assertRaises(Refused): canonical.check_connection(self.registry, self.state, runner=self.fixture.runner)


if __name__ == "__main__":
    unittest.main()
