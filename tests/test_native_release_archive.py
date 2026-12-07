import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from deploy import native_release_archive as releases


class NativeReleaseFallbackTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(releases.guest_backup,'probe',return_value={'status':'CLEAR'}))
        self.d=Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.p={'checkout':str(self.d),'omc':'omc','pool_uuid':'p','scratch':'scratch','source_sha256':'a'}
        self.path=self.d/'state.json'
        self.enterContext(patch.object(releases,'source_pin',return_value='a'))

    def test_unconfirmed_effect_cannot_start_another_native_run(self):
        self.path.write_text(json.dumps({'phase':'INTENT','label':'original','selected':[]}))
        with patch.object(releases,'completed',return_value=False),patch.object(releases.subprocess,'run') as execute:
            self.assertEqual(releases.cycle(self.p,self.path,apply=True)['status'],'RECONCILE_EXISTING_NATIVE_OPERATION')
            execute.assert_not_called()

    def test_no_inventory_does_not_take_a_reservation(self):
        pool=json.dumps({'pools':{'p':{'reason':'POOL_DISK_HEADROOM','reclaim_to_ceiling_bytes':1024}}}).encode()
        with patch.object(releases.subprocess,'check_output',return_value=pool) as query,patch.object(releases,'select',return_value=[]):
            self.assertEqual(releases.cycle(self.p,self.path,apply=True)['status'],'NO_INACTIVE_RELEASES')
            self.assertEqual(query.call_count,1)
        self.assertFalse(self.path.exists())

    def test_unavailable_admission_does_not_record_a_submission_intent(self):
        answers=[b'{"pools":{"p":{"reason":"POOL_DISK_HEADROOM","reclaim_to_ceiling_bytes":10}}}',b'{"available":0}']
        with patch.object(releases.subprocess,'check_output',side_effect=answers),patch.object(releases,'select',return_value=[['file']]):
            self.assertEqual(releases.cycle(self.p,self.path,apply=True)['status'],'WAIT_NATIVE_ADMISSION')
        self.assertFalse(self.path.exists())
