"""Request coalescing must save planner calls without manufacturing admission."""
import json
from pathlib import Path
import tempfile
import unittest

from scripts.request_rebalance import check, gate
from tests.test_rebalance import cluster, NOW


class RequestGateTests(unittest.TestCase):
    def previous(self):
        return {'schema': 'omc-request-rebalance-gate/1', 'checked_at': NOW,
                'pressure': False, 'fingerprint': 'original'}

    def test_changed_inputs_wait_for_cooldown_but_pressure_does_not(self):
        before = self.previous()
        self.assertIsNone(gate(before, 'changed', NOW + 1))
        self.assertEqual(gate(before, 'changed', NOW + 60), 'INPUT_CHANGED')
        self.assertEqual(gate(before, 'original', NOW + 1, True), 'PRESSURE_ENTERED')
        before['pressure'] = True
        self.assertIsNone(gate(before, 'original', NOW + 2, True))

    def test_time_boundaries(self):
        self.assertEqual(gate(None, 'original', NOW), 'FIRST_CHECK')
        self.assertIsNone(gate(self.previous(), 'original', NOW + 299))
        self.assertEqual(gate(self.previous(), 'original', NOW + 300), 'PERIODIC_REFRESH')
        for now in (NOW - 1, float('nan'), float('inf')):
            with self.assertRaises(ValueError):
                gate(self.previous(), 'original', now)

    def test_real_planner_runs_once_then_coalesces_and_preserves_inputs(self):
        registry, state, observations = cluster()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = {}
            for key, value in zip(('registry', 'state', 'observations'), (registry, state, observations)):
                path = root / (key + '.json')
                path.write_text(json.dumps(value))
                config[key] = str(path)
            original = {key: Path(path).read_bytes() for key, path in config.items()}
            path = root / 'gate.json'
            first = check(config, path, 'a' * 64, now=NOW)
            self.assertEqual(first['status'], 'HOLD')
            self.assertEqual(first['planner_calls'], 1)
            self.assertFalse(first['execution_authority'])
            gate_bytes = path.read_bytes()
            second = check(config, path, 'a' * 64, now=NOW + 1,
                           planner=lambda *a, **kw: self.fail('Repeated planner call'))
            self.assertEqual(second['planner_calls'], 0)
            self.assertEqual(second['status'], 'COALESCED')
            self.assertEqual(path.read_bytes(), gate_bytes)
            changed = check(config, path, 'b' * 64, now=NOW + 2)
            self.assertTrue(changed['pending_change'])
            stale = check(config, path, 'b' * 64, now=NOW + 301)
            self.assertEqual(stale['status'], 'BLOCKED')
            self.assertFalse(stale['execution_authority'])
            self.assertEqual(original, {key: Path(value).read_bytes() for key, value in config.items()})


if __name__ == '__main__':
    unittest.main()
