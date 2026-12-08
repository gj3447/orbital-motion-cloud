import unittest
from pathlib import Path
from unittest.mock import patch

from scripts import d04_settlement as mhc


class SettlementTests(unittest.TestCase):
    def setUp(self):
        self.contract = {"schema":"mhc-hoh-feedback-contract/1", "asset":"TEST_CREDIT", "run_id":mhc.RUN,
                         "provider_host":mhc.HOST, "revision":"rev", "archive_sha256":"archive",
                         "candidate_digest":"candidate", "price":10, "cap":10, "provider":"p", "requester":"r"}
        terms = mhc.digest(self.contract)
        self.proof = {"revision":"rev", "archive_sha256":"archive", "candidate_digest":"candidate", "settlement_binding":{
            "schema":"mhc-hoh-test-credit-binding/1", "job_id":mhc.RUN, "terms_digest":terms}}
        self.job = {"job_id":mhc.RUN,"terms_digest":terms,"task_digest":"archive","price":10,"cap":10,
                    "provider":"p","requester":"r","status":"RUNNING"}
        self.wallet = (Path("owner-state"), self.contract, self.job)

    def test_unreserved_or_different_contract_cannot_pay(self):
        with patch.object(mhc,"owner_call") as call:
            with patch.object(mhc,"reserved_job",return_value=None):
                self.assertEqual(mhc.finish(self.proof,Path("run"),Path("artifacts")), "D04_AWAITING_MHC_CONTRACT")
            with patch.object(mhc,"reserved_job",return_value=self.wallet):
                self.contract["cap"] = 11
                with self.assertRaises(ValueError):
                    mhc.finish(self.proof,Path("run"),Path("artifacts"))
            call.assert_not_called()

    def test_requires_owner_verification_and_identical_payment_readback(self):
        proof_hash = mhc.digest(self.proof)
        paid = {"status":"SETTLED", "unit":"TEST_CREDIT","reserved_amount":0,"evidence_digest":proof_hash,
                "receipt_id":"hoh-feedback:" + mhc.RUN + ":" + mhc.digest(self.contract)[:24]}
        with patch.object(mhc,"reserved_job",return_value=self.wallet), \
                patch.object(mhc,"balances",return_value=[("p",10,0),("r",0,0)]), \
                patch.object(mhc,"owner_call",side_effect=[{"status":"VERIFIED","evidence_digest":proof_hash},
                                                           paid, paid, paid]) as call:
            self.assertEqual(mhc.finish(self.proof,Path("run"),Path("artifacts")), "D04_SETTLED")
            self.assertEqual([c.args[1] for c in call.call_args_list], ["verify","settle","settle","show"])
        with patch.object(mhc,"reserved_job",return_value=self.wallet), \
                patch.object(mhc,"owner_call",return_value={"status":"REFUNDED","evidence_digest":None}) as call:
            with self.assertRaises(ValueError):
                mhc.finish(self.proof,Path("run"),Path("artifacts"))
            self.assertEqual(call.call_count, 1)
