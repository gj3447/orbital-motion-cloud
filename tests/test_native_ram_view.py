import copy
import json
import time
import unittest
from unittest.mock import patch
from scripts import program_launch as launch

G=1024**3


class NativeRamViewTests(unittest.TestCase):
    def fixture(self):
        n={'uid':'host:dev-01','adapter':'scratch','runner':'/fixture/runner','reserve_bytes':8*G,'max_job_bytes':8*G}
        s={'available':2,'observed_epoch':time.time(),
           'resource_headroom':{'available_memory_bytes':24*G,'limits':{'min_available_memory_bytes':12*G,'max_load1':12},'blockers':[]},
           'submission':{'can_attempt_admission':True,'blockers':[]},
           'ram_admission':{'schema':'storage-ram-admission/v1','method':'FULL_DECLARED_CAPS','available_memory_bytes':24*G,
               'reserve_bytes':12*G,'committed_bytes':8*G,'unknown_lease_ids':[],'maximum_request_bytes':4*G,'blockers':[]}}
        return n,s

    def test_native_request_bound_is_consumed_without_second_memory_policy(self):
        n,s=self.fixture()
        with patch.object(launch,'query',return_value=json.dumps(s).encode()),patch.object(launch,'observe',return_value={'memory_available_bytes':G,'boot_id':'boot'}):
            o=launch.observation(n)
        self.assertEqual(o['available_bytes'],24*G);self.assertEqual(o['owner_room_bytes'],4*G)
        self.assertIsNone(launch.eligibility(n,{},o,4*G,time.time()))
        self.assertEqual(launch.eligibility(n,{},o,5*G,time.time()),'OWNER_BATCH_HEADROOM')

    def test_unknown_forged_and_non_integer_ram_views_fail_closed(self):
        n,s=self.fixture()
        for changed in [{'maximum_request_bytes':True},{'maximum_request_bytes':8*G},{'committed_bytes':-1},
                        {'unknown_lease_ids':['a'*32]},{'reserve_bytes':0},{'method':'RSS_CREDIT'}]:
            bad=copy.deepcopy(s);bad['ram_admission'].update(changed)
            with patch.object(launch,'query',return_value=json.dumps(bad).encode()),patch.object(launch,'observe',return_value={'memory_available_bytes':32*G,'boot_id':'boot'}):
                with self.assertRaises(ValueError):launch.observation(n)

    def test_legacy_owner_retains_its_existing_observation_path(self):
        n,s=self.fixture();s.pop('ram_admission')
        with patch.object(launch,'query',return_value=json.dumps(s).encode()),patch.object(launch,'observe',return_value={'memory_available_bytes':20*G,'boot_id':'boot'}):
            o=launch.observation(n)
        self.assertEqual(o['available_bytes'],20*G);self.assertEqual(o['ram_admission_protocol'],0)


if __name__=='__main__':unittest.main()
