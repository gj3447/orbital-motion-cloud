import unittest
import importlib.util
import os
from datetime import datetime,timezone
from unittest.mock import Mock,patch
if os.environ.get('OMC_MEMORY_OBSERVER_TEST_SOURCE'):
    spec=importlib.util.spec_from_file_location('scripts.ops_memory_observation_candidate',os.environ['OMC_MEMORY_OBSERVER_TEST_SOURCE'])
    monitor=importlib.util.module_from_spec(spec);spec.loader.exec_module(monitor)
else:
    from scripts import ops_memory_observation as monitor


class ObservationTests(unittest.TestCase):
    def test_static_registration_change_invalidates_candidate_without_disclosing_contents(self):
        first=monitor.pins()
        key='owner:.cache/resource-broker/native-endpoints.json'
        self.assertIn(key,first);self.assertEqual(len(first[key]),64)
        changed=first|{key:'0'*64}
        config={'memory_work':{'enabled':True}}
        with patch.object(monitor,'pins',return_value=first):a=monitor.current(config)
        with patch.object(monitor,'pins',return_value=changed):b=monitor.current(config)
        self.assertNotEqual(a['digest'],b['digest']);self.assertFalse(b['loaded'])

    def reader(self,status='PENDING',now=100):
        def result(since):
            iso=lambda value:datetime.fromtimestamp(value,timezone.utc).isoformat()
            hosts=['host:dev-01','host:pve','host:dgx'];first=max(since,now-25*3600)
            return {'schema':'resource-candidate-health/1','status':status,'requested_since':iso(since),'observed_at':iso(now),
                    'required_hosts':hosts,'first_at':iso(first),'last_at':iso(now),'measured_span_seconds':now-first,
                    'max_gap_seconds':30,'sample_count':int((now-first)/30)+1,'reasons':[],
                    'os_visible_oom_deltas':{uid:0 for uid in hosts},'ct307_oom_deltas':{'oom':0,'oom_kill':0},
                    'namespace_identities':{uid:['boot','namespace','OS_VISIBLE_NOT_VERIFIED_MACHINE'] for uid in hosts}}
        return Mock(side_effect=result)

    def test_old_owner_history_cannot_substitute_for_new_candidate_time(self):
        reader=self.reader('OBSERVATION_WINDOW_ACCEPTED')
        r=monitor.observe({},None,now=100,reader=reader,identity={'digest':'a','loaded':True})
        self.assertEqual(r['status'],'OBSERVATION_UNAVAILABLE');reader.assert_called_once_with(100)

    def test_same_version_continuity_and_owner_proof_are_both_required(self):
        old={'candidate_digest':'a','started_epoch':100,'last_tick_epoch':86470,'samples':2880,'max_tick_gap_seconds':30}
        r=monitor.observe({},old,now=86500,reader=self.reader('OBSERVATION_WINDOW_ACCEPTED',86500),identity={'digest':'a','loaded':True})
        self.assertEqual(r['status'],'ACCEPTED')
        r=monitor.observe({},old,now=86500,reader=self.reader('UNKNOWN',86500),identity={'digest':'a','loaded':True})
        self.assertEqual(r['status'],'OBSERVING')

    def test_gap_or_source_change_starts_new_window_and_retains_reason(self):
        old={'candidate_digest':'a','started_epoch':100,'last_tick_epoch':200,'samples':4,'max_tick_gap_seconds':30}
        for now,digest,reason in ((300,'a','SUPERVISOR_GAP'),(230,'b','CANDIDATE_CHANGED')):
            r=monitor.observe({},old,now=now,reader=self.reader(now=now),identity={'digest':digest,'loaded':True})
            self.assertEqual(r['started_epoch'],now);self.assertEqual(r['previous_window']['reason'],reason)

    def test_loaded_source_drift_does_not_query_or_qualify_new_code(self):
        reader=self.reader('OBSERVATION_WINDOW_ACCEPTED',86500)
        r=monitor.observe({},None,now=100,reader=reader,identity={'digest':'a','loaded':False})
        self.assertEqual(r['status'],'IMPLEMENTATION_DRIFT');reader.assert_not_called()

    def test_unloaded_candidate_time_is_never_inherited_after_activation(self):
        old={'candidate_digest':'a','started_epoch':100,'last_tick_epoch':86470,'samples':2880,
             'max_tick_gap_seconds':30,'status':'IMPLEMENTATION_DRIFT'}
        reader=self.reader(now=86500)
        result=monitor.observe({},old,now=86500,reader=reader,identity={'digest':'a','loaded':True})
        self.assertEqual(result['started_epoch'],86500);self.assertEqual(result['status'],'OBSERVING')
        self.assertEqual(result['previous_window']['reason'],'CANDIDATE_ACTIVATED')
        reader.assert_called_once_with(86500)

    def test_native_admission_version_is_part_of_the_candidate(self):
        first=monitor.pins();self.assertIn('native-admission:policy',first);self.assertIn('native-admission:launcher',first)
        self.assertIn('native-admission-system:/usr/local/lib/orca-setting/storage_guard.py',first)
        changed={**first,'native-admission:launcher':'0'*64};config={'memory_work':{'enabled':True}}
        with patch.object(monitor,'pins',return_value=first):before=monitor.current(config)
        with patch.object(monitor,'pins',return_value=changed):after=monitor.current(config)
        self.assertNotEqual(before['digest'],after['digest']);self.assertFalse(after['loaded'])

    def test_green_label_cannot_replace_complete_bound_owner_evidence(self):
        import copy
        old={'candidate_digest':'a','started_epoch':100,'last_tick_epoch':86470,'samples':2880,'max_tick_gap_seconds':30}
        valid=self.reader('OBSERVATION_WINDOW_ACCEPTED',86500)(100)
        cases=[{'requested_since':'1970-01-01T00:00:00+00:00'}, {'measured_span_seconds':float('nan')},
               {'sample_count':1},{'max_gap_seconds':91},{'reasons':['OOM_OBSERVED']},
               {'ct307_oom_deltas':{'oom':1,'oom_kill':1}},{'namespace_identities':{}},
               {'observed_at':'1970-01-01T00:00:00+00:00'}]
        for change in cases:
            with self.subTest(change=change):
                report=copy.deepcopy(valid);report.update(change)
                result=monitor.observe({},old,now=86500,reader=Mock(return_value=report),identity={'digest':'a','loaded':True})
                self.assertEqual(result['status'],'OBSERVATION_UNAVAILABLE')
                self.assertEqual(result['owner_window'],report)

if __name__=='__main__':unittest.main()
