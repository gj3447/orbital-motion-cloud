import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts import ops
from scripts import ops_memory_loop as memory


class ImportProgressTests(unittest.TestCase):
    def test_failure_or_staleness_takes_priority_over_retained_gaps(self):
        for status in ('ADMISSION_FAILED', 'EXECUTION_FAILED', 'INTERRUPTED',
                       'STALE', 'UNAVAILABLE', 'NOT_RUN', 'INVALID_SUCCESS_TIME'):
            with self.subTest(status=status):
                row = {'healthy': False, 'status': status,
                       'cycle_status': 'COMPLETED_WITH_VISIBLE_GAPS'}
                self.assertEqual(ops.import_progress({'ailab': row}), 'BLOCKED')

    def test_one_live_import_does_not_hide_another_failed_import(self):
        for status in ('RUNNING', 'WAITING'):
            with self.subTest(status=status):
                rows = {'running': {'healthy': False, 'status': 'STALE',
                                    'admission_status': status, 'admission_live': True},
                        'failed': {'healthy': False, 'status': 'ADMISSION_FAILED'}}
                self.assertEqual(ops.import_progress(rows), 'BLOCKED')

    def test_live_refresh_can_progress_while_prior_content_is_stale(self):
        for status, expected in (('RUNNING', 'IN_PROGRESS'), ('WAITING', 'WAITING')):
            with self.subTest(status=status):
                row = {'healthy': False, 'status': 'STALE',
                       'cycle_status': 'COMPLETED_WITH_VISIBLE_GAPS',
                       'admission_status': status, 'admission_live': True}
                self.assertEqual(ops.import_progress({'ailab': row}), expected)

    def test_fresh_content_gaps_and_no_registration_remain_distinct(self):
        self.assertEqual(ops.import_progress({}), 'NOT_CONFIGURED')
        self.assertEqual(ops.import_progress({'ailab': {'healthy': True}}), 'FRESH')
        row = {'healthy': True, 'cycle_status': 'COMPLETED_WITH_VISIBLE_GAPS'}
        self.assertEqual(ops.import_progress({'ailab': row}), 'GAPS')


class FeedbackInspectionTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = self.root / 'feedback.json'
        self.config = {'memory_loop': {'enabled': True, 'state_path': str(self.path)},
                       'memory_targets': {}}
        self.state = {'schema': 'omc-memory-feedback/1', 'status': 'OBSERVED',
                      'observed_at_epoch': 1000., 'actions': 1, 'requested_bytes': 4096,
                      'decision': {'action': 'HOLD', 'reason': 'COOLDOWN'},
                      'config_digest': ops.digest({'policy': self.config['memory_loop'],
                                                   'targets': {}})}

    def inspect(self, at=1001):
        return memory.inspect_state(self.config, at=at)

    def save(self):
        ops.write(self.path, self.state)

    def test_recent_record_is_observation_not_proof_of_running_process(self):
        self.save()
        result = self.inspect()
        self.assertEqual(result['status'], 'OBSERVED')
        self.assertEqual(result['freshness'], 'FRESH')
        self.assertEqual(result['age_seconds'], 1.)
        self.assertEqual(result['basis'], 'PERSISTED_FEEDBACK_STATE_NOT_PROCESS_LIVENESS')
        self.assertEqual(result['actions'], 1)
        self.assertEqual(result['requested_bytes'], 4096)

    def test_old_observation_is_stale_without_modifying_state(self):
        self.save()
        original = self.path.read_bytes()
        result = self.inspect(at=1000 + memory.STATE_MAX_AGE_SECONDS + 1)
        self.assertEqual(result['status'], 'STALE')
        self.assertEqual(result['record_status'], 'OBSERVED')
        self.assertEqual(result['freshness'], 'STALE')
        self.assertEqual(self.path.read_bytes(), original)
        self.assertEqual(list(self.root.iterdir()), [self.path])

    def test_terminal_reason_and_budget_survive_staleness(self):
        for status in memory.TERMINAL:
            with self.subTest(status=status):
                self.state['status'] = status
                self.state['decision'] = {'action': 'HOLD', 'reason': 'original stop reason'}
                self.save()
                result = self.inspect(at=10000)
                self.assertEqual(result['status'], status)
                self.assertEqual(result['freshness'], 'STALE')
                self.assertEqual(result['decision']['reason'], 'original stop reason')
                self.assertEqual(result['requested_bytes'], 4096)

    def test_changed_policy_is_not_reported_as_current_observation(self):
        self.save()
        self.config['memory_targets']['new'] = {'inode': 123}
        result = self.inspect()
        self.assertEqual(result['status'], 'POLICY_CHANGED')
        self.assertFalse(result['policy_matches'])

    def test_missing_policy_digest_does_not_match_by_default(self):
        del self.state['config_digest']
        self.save()
        self.assertEqual(self.inspect()['status'], 'POLICY_CHANGED')

    def test_applying_intent_remains_visible_and_is_never_replayed(self):
        self.state['status'] = 'APPLYING'
        self.state['intent'] = {'operation_id': 'session:1', 'bytes': 4096}
        self.save()
        original = self.path.read_bytes()
        with patch.object(ops, 'reclaim') as actuator:
            result = self.inspect(at=10000)
        actuator.assert_not_called()
        self.assertEqual(result['status'], 'APPLYING')
        self.assertEqual(result['record_status'], 'APPLYING')
        self.assertTrue(result['pending_intent'])
        self.assertEqual(result['freshness'], 'STALE')
        self.assertEqual(self.path.read_bytes(), original)

    def test_invalid_future_or_absent_time_is_not_fresh(self):
        for stamp in (1002, None, '1000', True, float('inf'), float('nan')):
            with self.subTest(stamp=stamp), patch.object(ops, 'read', return_value={
                    **self.state, 'observed_at_epoch': stamp}):
                result = self.inspect()
                self.assertEqual(result['status'], 'UNAVAILABLE')
                self.assertEqual(result['freshness'], 'UNKNOWN')

    def test_missing_malformed_or_wrong_schema_state_is_unavailable(self):
        self.assertEqual(self.inspect()['status'], 'UNAVAILABLE')
        for raw in ('{', '[]', '{"schema":"wrong"}',
                    '{"schema":"omc-memory-feedback/1","status":"made-up"}'):
            with self.subTest(raw=raw):
                self.path.write_text(raw)
                self.assertEqual(self.inspect()['status'], 'UNAVAILABLE')

    def test_invalid_registration_is_reported_without_breaking_other_inspection(self):
        for policy in (None, [], 'enabled'):
            with self.subTest(policy=policy):
                self.assertEqual(memory.inspect_state({'memory_loop': policy})['status'], 'UNAVAILABLE')
        self.config['memory_loop']['state_path'] = [str(self.path)]
        self.assertEqual(self.inspect()['status'], 'UNAVAILABLE')

    def test_bad_counter_is_not_reported_as_a_valid_budget(self):
        for counter in (-1, True, '1'):
            with self.subTest(counter=counter):
                self.state['actions'] = counter
                self.save()
                self.assertEqual(self.inspect()['status'], 'UNAVAILABLE')

    def test_disabled_and_unregistered_states_are_not_guessed(self):
        self.assertEqual(memory.inspect_state({})['status'], 'DISABLED')
        self.config['memory_loop'].pop('state_path')
        self.assertEqual(self.inspect()['status'], 'STATE_NOT_REGISTERED')
        self.assertEqual(list(self.root.iterdir()), [])

    def test_inspect_exposes_blockage_even_when_all_endpoints_are_healthy(self):
        self.state['status'] = 'STOPPED_NO_PROGRESS'
        self.save()
        self.config.update(health={'grafana': 'http://127.0.0.1/health'}, imports={'ailab': 'owner.json'})
        failure = {'healthy': False, 'status': 'ADMISSION_FAILED',
                   'cycle_status': 'COMPLETED_WITH_VISIBLE_GAPS'}
        real_read = ops.read
        with patch.object(ops, 'url_read', return_value='ok'), \
             patch.object(ops, 'memory_status', return_value={}), \
             patch.object(ops, 'read', side_effect=lambda path: {'schema': 'omc-ailab-import/1'}
                          if path == 'owner.json' else real_read(path)), \
             patch('scripts.ailab_runtime.automation_health', return_value=failure):
            result = ops.inspect(self.config)
        self.assertEqual(result['endpoints']['grafana']['status'], 'HEALTHY')
        self.assertEqual(result['import_progress'], 'BLOCKED')
        self.assertEqual(result['memory_feedback']['status'], 'STOPPED_NO_PROGRESS')
        self.assertEqual(result['imports']['ailab'], failure)
