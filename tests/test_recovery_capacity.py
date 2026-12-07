import copy
import unittest
from scripts.recovery_capacity import allocate_journals


class CandidateAccountingTests(unittest.TestCase):
    def row(self, free, quota, source=8, size=10):
        return {'status':'INVENTORIED','destination':{'stores':[
            {'volume':'a','free_after_reserve_bytes':free,'quota_remaining_bytes':quota},
            {'volume':'b','free_after_reserve_bytes':100,'quota_remaining_bytes':quota}]},
            'candidates':[{'status':'VERIFIED','copy_bytes':size,'source_allocated_bytes':source}]}

    def test_shared_destination_has_one_budget_across_guests(self):
        rows=[self.row(100,20),self.row(15,20)]
        allocate_journals(rows)
        self.assertEqual([r['ready_source_bytes'] for r in rows],[8,0])
        self.assertEqual(rows[1]['candidates'][0]['status'],'DESTINATION_OR_SOURCE_UNCONFIRMED')

    def test_quota_source_and_both_destinations_must_pass(self):
        rows=[self.row(100,9),self.row(100,20),self.row(100,20),self.row(100,20)]
        rows[1]['status']='SOURCE_UNAVAILABLE'
        rows[2]['candidates'][0]['status']='JOURNAL_INTEGRITY_FAILED'
        rows[3]['destination']['stores'].pop()
        allocate_journals(rows)
        self.assertEqual([r['ready_source_bytes'] for r in rows],[0,0,0,0])
