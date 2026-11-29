import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts import pool_thresholds as water


class PoolThresholdTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name)/'policy.json'
        self.p = dict(schema='omc-pool-watermark-policy/v1', enabled=True, pool_uuid='pool',
                      min_stop_percent=70, max_stop_percent=90, baseline_start_percent=85,
                      baseline_stop_percent=80, emergency_percent=98, headroom_floor_bytes=8*water.GIB,
                      forecast_hours=4,growth_quantile=.9,sample_window_seconds=3600,max_sample_gap_seconds=300,
                      decision_ttl_seconds=180,wait_per_batch_seconds=300,min_rate_samples=2,upward_points_per_hour=2)
        self.path.write_text(json.dumps(self.p))
        self.rounds=[dict(id='a',retired=2*water.GIB,duration=200,candidates=90*water.GIB,epoch=1000)]
        self.caps=dict(primary=200*water.GIB,backup=200*water.GIB)

    def model(self,growth, caps=None, rounds=None):
        points=[dict(epoch=i*120,size_bytes=100*water.GIB,data_percent=81+i*growth) for i in range(3)]
        return water.optimize(self.p,points,self.rounds if rounds is None else rounds,self.caps if caps is None else caps)

    def published(self,value):
        d=dict(value, observed_at_epoch=1010,valid_until_epoch=1120)
        d.pop('decision_id')
        d['decision_id']=water.digest(d)
        water.save(self.path.with_name('decision.json'),d)
        return d

    def test_measured_growth_and_changed_recovery_route(self):
        quiet=self.model(0)
        busy=self.model(.02)
        self.assertLess(busy['stop_percent'],quiet['stop_percent'])
        self.assertEqual(busy['start_percent']-busy['stop_percent'],5)
        self.assertLess(self.model(.02,dict(primary=100*water.GIB,backup=4*water.GIB))['stop_percent'],busy['stop_percent'])
        delayed=self.model(.02,rounds=[dict(self.rounds[0],duration=3600)])
        self.assertLess(delayed['stop_percent'],busy['stop_percent'])
        self.assertEqual(self.model(2)['stop_percent'],70)
        full=self.model(.02,dict(primary=0,backup=100*water.GIB))
        self.assertEqual((full['mode'],full['reason'],full['stop_percent']),('ADAPTIVE','ARCHIVE_ROUTE_FULL',70))

    def test_changed_policy_stale_decision_and_tampering(self):
        d=self.published(self.model(.02))
        self.assertEqual(water.resolve(self.path,'pool',1011)['decision_id'],d['decision_id'])
        self.assertEqual(water.resolve(self.path,'pool',1121)['reason'],'DECISION_EXPIRED')
        water.save(self.path.with_name('decision.json'),dict(d,start_percent=97))
        self.assertEqual(water.resolve(self.path,'pool',1011)['reason'],'INVALID_DECISION')
        self.p['baseline_start_percent']=86
        water.save(self.path,self.p)
        self.assertEqual(water.resolve(self.path,'pool',1011)['start_percent'],86)
        with self.assertRaises(ValueError): water.resolve(self.path,'wrong',1011)

    def test_agent_advice_expires_and_cannot_override_the_measured_bound(self):
        d=self.published(self.model(.02))
        with patch.object(water.time,'time',return_value=1011):
            out=water.advise(self.path,'pool',d['decision_id'],72,'operator-agent','Higher reserve')
            self.assertEqual(out['stop_percent'],72)
            self.assertNotEqual(out['decision_id'],d['decision_id'])
            revised=water.advise(self.path,'pool',out['decision_id'],71,'operator-agent','Updated preference')
            self.assertEqual(revised['stop_percent'],71)
            with self.assertRaises(ValueError):water.advise(self.path,'pool',d['decision_id'],95,'agent','test')
            with self.assertRaises(ValueError):water.advise(self.path,'pool','stale',72,'agent','test')
        self.assertEqual(water.resolve(self.path,'pool',1121)['mode'],'BASELINE')

    def test_only_completed_distinct_receipts_count(self):
        history=[]
        state=dict(status='RUNNING',started_at_epoch=100,finished_at_epoch=200,
                   input_fingerprint=dict(candidate_allocated_bytes=1000),
                   last_result=dict(id='abc',phase='COMPLETE',service_preserved=True,source_allocated_bytes_retired=100))
        water.add_round(history,state,201,3600)
        self.assertFalse(history)
        state['status']='COMPLETE'
        for _ in range(2):water.add_round(history,state,201,3600)
        self.assertEqual(len(history),1)
        self.assertEqual(history[0]['candidates'],900)

    def test_publisher_tracks_samples_once_and_restores_baseline_on_stale_inputs(self):
        base=self.path.parent
        pool=base/'pool'
        watcher=base/'watch'
        guard=base/'guard'
        self.p.update(pool_observation=str(pool),watch_state=str(watcher),guard_config=str(guard),
                      destination_uuids={'primary':'disk-a','backup':'disk-b'})
        water.save(guard,{'pool_uuid':'pool','pool_emergency_percent':98})
        water.save(self.path,self.p)
        water.save(watcher,dict(status='COMPLETE',started_at_epoch=500,finished_at_epoch=900,
                   input_fingerprint=dict(candidate_allocated_bytes=90*water.GIB),
                   last_result=dict(id='r1',phase='COMPLETE',service_preserved=True,
                                    source_allocated_bytes_retired=2*water.GIB)))
        with patch.object(water,'capacity',side_effect=lambda _: (self.caps,water.time.time())):
            for now,percent in [(1000,90),(1120,90),(1240,90)]:
                water.save(pool,dict(schema='storage-pool-observation/v1',pool_uuid='pool',epoch=now,
                                     data_percent=percent,size_bytes=100*water.GIB))
                with patch.object(water.time,'time',return_value=now):
                    result=water.publish(self.path)
            self.assertEqual(result['mode'],'ADAPTIVE')
            self.assertAlmostEqual(result['stop_percent'],80+2*120/3600,places=5)
            with patch.object(water.time,'time',return_value=1240):
                replay=water.publish(self.path)
            self.assertEqual(replay['evidence']['rate_samples'],2)
            self.assertEqual(replay['evidence']['verified_rounds'],1)
            with patch.object(water.time,'time',return_value=2100):
                self.assertEqual(water.publish(self.path)['mode'],'BASELINE')
                water.save(pool,dict(schema='storage-pool-observation/v1',pool_uuid='pool',epoch=2100,
                                     data_percent=91,size_bytes=100*water.GIB))
                self.assertEqual(water.publish(self.path)['reason'],'AWAITING_RATE_SAMPLES')

    def test_capacity_requires_the_registered_distinct_pair(self):
        import hashlib
        import subprocess
        adapter=self.path.with_name('capacity.py')
        adapter.write_text('pass')
        self.p.update(capacity_cli=str(adapter),capacity_cli_sha256=hashlib.sha256(adapter.read_bytes()).hexdigest(),
                      archive_config='fixture',destination_uuids={'primary':'a','backup':'b'})
        report=dict(schema='hoh/archive-capacity@1',observed_at_epoch=1000,destinations=[
            dict(role='primary',volume_uuid='a',free_bytes=1200,eligible_bytes=1000),
            dict(role='backup',volume_uuid='b',free_bytes=120,eligible_bytes=100)])
        with patch.object(water.time,'time',return_value=1001), patch.object(water.subprocess,'run') as run:
            run.return_value=subprocess.CompletedProcess([],0,json.dumps(report))
            self.assertEqual(water.capacity(self.p),({'primary':1000,'backup':100},1000))
            report['destinations'][1]['volume_uuid']='a'
            run.return_value=subprocess.CompletedProcess([],0,json.dumps(report))
            with self.assertRaises(ValueError):water.capacity(self.p)
            report['observed_at_epoch']=0
            run.return_value=subprocess.CompletedProcess([],0,json.dumps(report))
            with self.assertRaises(ValueError):water.capacity(self.p)

    def test_disabled_publisher_only_reads_the_policy(self):
        water.save(self.path,dict(self.p,enabled=False))
        with patch.object(water,'capacity',side_effect=AssertionError('Disabled publisher queried storage')):
            self.assertEqual(water.publish(self.path)['reason'],'DISABLED')

    def test_policy_must_be_a_direct_owner_file(self):
        alias=self.path.with_name('alias')
        alias.symlink_to(self.path)
        with self.assertRaises(OSError):water.resolve(alias,'pool',1000)
        self.path.chmod(0o666)
        with self.assertRaisesRegex(ValueError,'Unsafe policy state'):water.resolve(self.path,'pool',1000)
