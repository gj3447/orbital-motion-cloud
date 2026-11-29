import fcntl
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from scripts import pool_thresholds as water


class AdviceConflictTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / 'policy.json'
        self.policy = dict(schema='omc-pool-watermark-policy/v1', enabled=True, pool_uuid='pool',
                           min_stop_percent=70, max_stop_percent=90, baseline_start_percent=85,
                           baseline_stop_percent=80, emergency_percent=98, headroom_floor_bytes=8*water.GIB,
                           forecast_hours=4, growth_quantile=.9, sample_window_seconds=3600,
                           max_sample_gap_seconds=300, decision_ttl_seconds=180,
                           wait_per_batch_seconds=300, min_rate_samples=2, upward_points_per_hour=2)
        water.save(self.path, self.policy)
        value = water.result(self.policy, 'ADAPTIVE', 'MEASURED_HEADROOM', 80, {'source': 'fixture'})
        value.update(observed_at_epoch=1000, valid_until_epoch=1100)
        value.pop('decision_id')
        value['decision_id'] = water.digest(value)
        water.save(self.path.with_name('decision.json'), value)
        self.decision = value

    def effective(self, now=1001):
        return water.resolve(self.path, 'pool', now)

    def test_concurrent_agents_must_compare_and_swap_the_effective_id(self):
        with patch.object(water.time, 'time', return_value=1001):
            first = water.advise(self.path, 'pool', self.decision['decision_id'], 72, 'agent-a', 'reserve')
            self.assertEqual(first['stop_percent'], 72)
            with self.assertRaisesRegex(ValueError, 'Stale advice input'):
                water.advise(self.path, 'pool', self.decision['decision_id'], 73, 'agent-b', 'older view')
            with self.assertRaisesRegex(ValueError, 'upward rate limit'):
                water.advise(self.path, 'pool', first['decision_id'], 73, 'agent-b', 'raise too soon')
            second = water.advise(self.path, 'pool', first['decision_id'], 71, 'agent-b', 'fresh view')
        self.assertEqual(second['stop_percent'], 71)
        saved = json.loads(self.path.with_name('advice.json').read_text())
        self.assertEqual(saved['base'], self.decision['decision_id'])
        self.assertEqual(saved['parent'], first['decision_id'])

    def test_malformed_or_expired_advice_cannot_change_the_effective_decision(self):
        cases = [
            dict(parent=self.decision['decision_id'], actor='agent', rationale='ok', stop_percent=72,
                 expires_epoch=1001),
            dict(base=self.decision['decision_id'], parent=self.decision['decision_id'], actor='', rationale='ok',
                 stop_percent=72, expires_epoch=1050),
            dict(base=self.decision['decision_id'], parent=self.decision['decision_id'], actor='agent', rationale='ok',
                 stop_percent=True, expires_epoch=1050),
            dict(base=self.decision['decision_id'], parent=self.decision['decision_id'], actor='agent', rationale='ok',
                 stop_percent=72, expires_epoch=1050, injected='forbidden'),
        ]
        for proposal in cases:
            with self.subTest(proposal=proposal):
                water.save(self.path.with_name('advice.json'), proposal)
                self.assertEqual(self.effective()['decision_id'], self.decision['decision_id'])

    def test_advice_does_not_wait_behind_the_publisher(self):
        with patch.object(water.fcntl, 'flock', side_effect=BlockingIOError):
            with self.assertRaisesRegex(ValueError, 'publisher is busy'):
                water.advise(self.path, 'pool', self.decision['decision_id'], 72, 'agent', 'reserve')

    def test_invalid_new_advice_is_rejected_before_it_is_saved(self):
        for stop, actor, rationale in ((True, 'agent', 'ok'), (72, '', 'ok'), (72, 'agent', 'x' * 501)):
            with self.subTest(stop=stop, actor=actor):
                with self.assertRaises(ValueError):
                    water.advise(self.path, 'pool', self.decision['decision_id'], stop, actor, rationale)
                self.assertFalse(self.path.with_name('advice.json').exists())


if __name__ == '__main__':
    unittest.main()
