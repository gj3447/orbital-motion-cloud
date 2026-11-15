import copy
import unittest

from scripts import resource_selection as s

OFFERS = {
    "near": {"host": "host:near", "provider": "provider-a", "price": 10},
    "far": {"host": "host:far", "provider": "provider-b", "price": 6},
}


def policy(offers=OFFERS, now=100):
    return {
        "schema": "omc-resource-policy/1", "uid": "omc:policy:test", "revision": 1,
        "objective": "fastest", "allow_unknown": True, "min_samples": 1,
        "min_success_lower_bound": 0.1, "history_ttl_seconds": 600,
        "history_limit": 32, "max_total_ms": 100000,
        "profiles": [{"offer": name, "host": offer["host"],
            "task": offer.get("program", "research-corpus-audit/v1"), "observed_at_epoch": now,
            "ttl_seconds": 300, "available": True,
            "costs_ms": {"build": 0, "queue": 0, "execute": 1000 if i else 10000, "verify": 1, "rebind": 0, "recovery": 0},
            "transfer": {"input_local": i == 0, "input_bytes_per_second": 100,
                         "output_bytes": 0, "output_bytes_per_second": None, "setup_ms": 0},
            "source": {"authority": "OWNER_DECLARED_ESTIMATE", "uri": "fixture:profile",
                       "revision": "1", "basis": "Synthetic test estimates; not measured"}}
            for i, (name, offer) in enumerate(offers.items())]}


def contexts(offers=OFFERS):
    return {name: {"task": "research-corpus-audit/v1", "input_bytes": 2000,
                   "input_sha256": "a"*64, "data_policy_digest": "b"*64, "execution_binding": "c"*64}
            for name in offers}


def sample(p, name="near", outcome="VERIFIED_SUCCESS", elapsed=1000, time=101):
    profile = next(row for row in p["profiles"] if row["offer"] == name)
    row = {"id": "run:one", "host": profile["host"], "offer": name,
            "outcome": outcome, "context_digest": s.digest(contexts()[name]),
            "profile_digest": s.digest(profile), "baseline_total_ms": 10001,
            "elapsed_ms": elapsed, "observed_at_epoch": time}
    return s.bind_timing_sample(row,profile)


class SelectionTests(unittest.TestCase):
    def run_plan(self, p=None, history=None, now=102, cap=100):
        return s.select(p or policy(), OFFERS, contexts(), history or [],
                        requester="requester", cap=cap, now=now)

    def test_transfer_cost_changes_winner_and_is_reproducible(self):
        decision = self.run_plan()
        self.assertEqual(decision["selected"], "near")
        self.assertEqual(decision["candidates"][1]["cost_ms"]["transfer"], 20000)
        self.assertEqual(s.verify_decision(decision, OFFERS)["offer"], "near")
        p = policy(); p["profiles"][1]["transfer"]["input_local"] = True
        self.assertEqual(self.run_plan(p)["selected"], "far")

    def test_unknown_transfer_is_not_zero(self):
        p = policy(); p["profiles"][1]["transfer"]["input_bytes_per_second"] = None
        row = self.run_plan(p)["candidates"][1]
        self.assertFalse(row["eligible"]); self.assertIsNone(row["predicted_total_ms"])
        self.assertIn("UNKNOWN_TRANSFER_RATE", row["reasons"])

    def test_price_cap_and_distinct_account_gate_selection(self):
        self.assertEqual(self.run_plan(cap=6)["selected"], "far")
        p = policy()
        result = s.select(p, OFFERS, contexts(), [], requester="provider-a", cap=100, now=102)
        self.assertEqual(result["selected"], "far")

    def test_no_samples_is_unknown_and_can_fail_closed(self):
        p = policy(); p["allow_unknown"] = False
        self.assertEqual(self.run_plan(p)["status"], "BLOCKED")
        self.assertIsNone(self.run_plan()["candidates"][0]["reliability"]["lower_bound"])

    def test_failed_device_is_not_saved_by_cheaper_price(self):
        p = policy(); p["objective"] = "cheapest"
        failure = sample(p, "far", "OWNER_FAILED")
        decision = self.run_plan(p, [failure])
        self.assertEqual(decision["selected"], "near")
        self.assertIn("RELIABILITY_THRESHOLD", decision["candidates"][1]["reasons"])

    def test_feedback_residual_is_total_not_double_added_execute_time(self):
        p = policy()
        row = self.run_plan(p, [sample(p, elapsed=50000)])["candidates"][0]
        self.assertEqual(row["predicted_total_ms"], 50000)
        self.assertEqual(row["timing_evidence"], ["run:one"])
        self.assertEqual(row["cost_ms"]["execute"], 10000)
        self.assertEqual(self.run_plan(p, [sample(p, elapsed=50000)])["selected"], "far")

    def test_stale_future_other_context_and_profile_do_not_train_timing(self):
        p = policy()
        for mutate in (lambda x: x.update(observed_at_epoch=-1),
                       lambda x: x.update(observed_at_epoch=500),
                       lambda x: x.update(context_digest="f"*64)):
            row = sample(p); mutate(row)
            if row["observed_at_epoch"] < 0:
                with self.assertRaises(ValueError): self.run_plan(p, [row])
            else:
                self.assertFalse(self.run_plan(p, [row])["candidates"][0]["timing_evidence"])
        row = sample(p); row["profile_digest"] = "f"*64
        with self.assertRaisesRegex(ValueError,"supplied original profile"):
            self.run_plan(p,[row])
        row.pop("timing_profile");row.pop("timing_profile_digest")
        self.assertFalse(self.run_plan(p, [row])["candidates"][0]["timing_evidence"])
        self.assertEqual(self.run_plan(p, now=1000)["status"], "BLOCKED")

    def test_duplicate_or_forged_decisions_rejected(self):
        p = policy(); row = sample(p)
        with self.assertRaisesRegex(ValueError, "Duplicate"): self.run_plan(p, [row, row])
        for mutate in (lambda d: d.update(selected="far"),
                       lambda d: d.update(authority="USER_PRIMARY"),
                       lambda d: d["candidates"][0].update(predicted_total_ms=0),
                       lambda d: d["candidates"][0]["reliability"].update(lower_bound=1)):
            d = self.run_plan(); mutate(d)
            with self.assertRaises(ValueError): s.verify_decision(d, OFFERS)

    def test_invalid_quantities_mixed_tasks_and_source_authority(self):
        for value in (-1, float("nan"), float("inf"), True):
            p = policy(); p["profiles"][0]["costs_ms"]["execute"] = value
            with self.assertRaises(ValueError): self.run_plan(p)
        p = policy(); p["profiles"][0]["source"]["authority"] = "USER_PRIMARY"
        with self.assertRaises(ValueError): self.run_plan(p)
        c = contexts(); c["far"]["task"] = "different"
        with self.assertRaises(ValueError):
            s.select(policy(), OFFERS, c, [], requester="requester", cap=100, now=102)

    def test_common_host_does_not_turn_two_offers_into_two_samples(self):
        offers = copy.deepcopy(OFFERS); offers["far"]["host"] = "host:near"
        p = policy(offers); row = sample(p)
        result = s.select(p, offers, contexts(offers), [row], requester="requester", cap=100, now=102)
        self.assertEqual([c["reliability"]["samples"] for c in result["candidates"]], [1, 1])

    def test_unknown_clock_does_not_turn_into_fast_execution(self):
        p = policy()
        row = self.run_plan(p, [sample(p, elapsed=None)])["candidates"][0]
        self.assertEqual(row["predicted_total_ms"], 10001)
        self.assertEqual(row["reliability"]["samples"], 1)
        self.assertEqual(row["timing_evidence"], [])

    def test_recovery_budget_and_insufficient_evidence_remain_visible(self):
        p = policy(); p["profiles"][0]["costs_ms"]["recovery"] = 30000
        self.assertEqual(self.run_plan(p)["selected"], "far")
        p = policy(); p["min_samples"] = 2
        row = self.run_plan(p, [sample(p)])["candidates"][0]
        self.assertIn("INSUFFICIENT_RELIABILITY", row["reasons"])
        p["min_samples"] = 100
        with self.assertRaisesRegex(ValueError, "retained history"): self.run_plan(p)


if __name__ == "__main__":
    unittest.main()
