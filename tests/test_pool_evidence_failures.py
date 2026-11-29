"""Fault injection for publication freshness and persisted measurement history."""
import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts import pool_thresholds as water


class PublisherEvidenceTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.path = self.root/'policy.json'
        adapter = self.root/'adapter'
        adapter.write_text('pass')
        self.policy = dict(schema='omc-pool-watermark-policy/v1', enabled=True, pool_uuid='p',
                           min_stop_percent=70, max_stop_percent=85, baseline_start_percent=85,
                           baseline_stop_percent=80, emergency_percent=98, headroom_floor_bytes=water.GIB,
                           forecast_hours=4, growth_quantile=.9, sample_window_seconds=7200,
                           max_sample_gap_seconds=300, decision_ttl_seconds=60, wait_per_batch_seconds=60,
                           min_rate_samples=2, upward_points_per_hour=1, archive_config='test',
                           guard_config=str(self.root/'guard'), pool_observation=str(self.root/'pool'),
                           watch_state=str(self.root/'watch'), capacity_cli=str(adapter),
                           capacity_cli_sha256=hashlib.sha256(adapter.read_bytes()).hexdigest(),
                           destination_uuids={'primary':'P','backup':'B'})
        water.save(self.path,self.policy)
        water.save(self.root/'guard',{'pool_uuid':'p','pool_emergency_percent':98})
        self.watcher = dict(status='COMPLETE', observed_at_epoch=1000, started_at_epoch=900,
                            finished_at_epoch=1000,input_fingerprint={'candidate_allocated_bytes':90*water.GIB},
                            last_result=dict(id='r1',phase='COMPLETE',service_preserved=True,
                                             source_allocated_bytes_retired=2*water.GIB))
        water.save(self.root/'watch',self.watcher)

    def tick(self, now, measured=None, usage=80, **changes):
        water.save(self.root/'pool',dict(schema='storage-pool-observation/v1',pool_uuid='p',epoch=now,
                                         data_percent=usage,size_bytes=200*water.GIB))
        report=dict(schema='hoh/archive-capacity@1',observed_at_epoch=now if measured is None else measured,
                    destinations=[dict(role=role,volume_uuid=identity,free_bytes=101*water.GIB,eligible_bytes=99*water.GIB)
                                  for role,identity in self.policy['destination_uuids'].items()])
        report['destinations'][1].update(changes)
        with patch.object(water.time,'time',return_value=now), patch.object(water.subprocess,'run') as run:
            run.return_value.stdout=json.dumps(report)
            return water.publish(self.path)

    def warm(self):
        self.tick(1000); self.tick(1020)
        return self.tick(1040)

    def test_route_receipt_cannot_reissue_its_remaining_second_as_a_fresh_minute(self):
        self.warm()
        result=self.tick(1060,measured=1001)
        self.assertEqual(result['mode'],'ADAPTIVE')
        self.assertLessEqual(result['valid_until_epoch'],1061)
        self.assertEqual(water.resolve(self.path,'p',1062)['mode'],'BASELINE')

    def test_route_report_cannot_offer_more_than_the_volume_has_free(self):
        self.warm()
        result=self.tick(1060,free_bytes=0)
        self.assertEqual(result['mode'],'BASELINE')

    def test_non_object_history_and_invalid_rounds_do_not_crash_publisher(self):
        self.warm()
        hist=self.root/'history.json'
        before=water.read(hist)
        for broken in ([], {**before,'rounds':[dict(id='bad',epoch=1030,duration=-60,retired=50,candidates=1024)]}):
            with self.subTest(history=type(broken).__name__):
                water.save(hist,broken)
                self.assertEqual(self.tick(1060)['mode'],'BASELINE')
                self.tick(1080)
                self.assertEqual(self.tick(1100)['mode'],'ADAPTIVE')

    def test_same_epoch_conflicting_values_do_not_extend_measurement_history(self):
        self.warm()
        self.assertEqual(self.tick(1040,usage=97)['mode'],'BASELINE')

    def test_old_owner_state_and_changed_guard_identity(self):
        self.policy['archive_state_ttl_seconds']=50
        water.save(self.path,self.policy)
        self.assertEqual(self.warm()['mode'],'ADAPTIVE')
        self.assertEqual(self.tick(1060)['mode'],'BASELINE')
        water.save(self.root/'guard',{'pool_uuid':'other','pool_emergency_percent':98})
        self.assertEqual(self.tick(1070)['reason'],'OBSERVATION_UNAVAILABLE')

    def test_empty_current_inventory_overrides_older_successful_throughput(self):
        self.warm()
        owner=dict(self.watcher,started_at_epoch=1041,finished_at_epoch=1050,
                   last_result={**self.watcher['last_result'],'id':'r2','source_allocated_bytes_retired':0},
                   input_fingerprint={'candidate_allocated_bytes':0})
        water.save(self.root/'watch',owner)
        d=self.tick(1060)
        self.assertEqual(d['mode'],'ADAPTIVE')
        self.assertEqual(d['stop_percent'],self.policy['min_stop_percent'])
        self.assertEqual(d['reason'],'NO_VERIFIED_RECOVERY_CAPACITY')

    def test_foreign_route_cannot_reimport_prior_receipt(self):
        self.warm()
        self.policy['archive_config']='different-source'
        water.save(self.path,self.policy)
        for now in (1060,1080,1100):
            self.assertEqual(self.tick(now)['mode'],'BASELINE')
        self.assertEqual(water.read(self.root/'history.json')['rounds'],[])

    def test_new_publication_respects_an_accepted_agent_margin(self):
        d=self.warm()
        with patch.object(water.time,'time',return_value=1059):
            water.advise(self.path,'p',d['decision_id'],71,'operator-agent','keep room')
        next_decision=self.tick(1060)
        self.assertGreater(next_decision['stop_percent'],71)
        self.assertLess(next_decision['stop_percent'],71.001)
