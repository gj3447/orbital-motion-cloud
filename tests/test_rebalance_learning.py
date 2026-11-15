import copy
import math
import unittest

from scripts import rebalance_learning as learning


def add_samples(history, profile, *, multiplier, start=0):
    for index in range(6):
        features = [1.0, .1 * index, .2, .3]
        base = 100.0
        duration = base * (multiplier + .2 * features[1] + .1 * features[2])
        history = learning.record(history, profile, base, features, duration, "outcome-" + str(start + index))
    return history


class RebalanceLearningTests(unittest.TestCase):
    def test_training_changes_prediction_after_minimum_verified_profile_samples(self):
        history = learning.empty_history()
        before = learning.predict("root:one", 100.0, [1.0, .2, .2, .3], history)
        self.assertEqual(before, {"estimate_ms": 100.0, "conservative_ms": 100.0,
                                  "method": "OWNER_PRIOR", "samples": 0})
        history = add_samples(history, "root:one", multiplier=1.8)
        after = learning.predict("root:one", 100.0, [1.0, .2, .2, .3], history)
        self.assertEqual(after["method"], "RIDGE_RESIDUAL_MULTIPLIER")
        self.assertEqual(after["samples"], 6)
        self.assertGreater(after["estimate_ms"], 100.0)
        self.assertGreaterEqual(after["conservative_ms"], after["estimate_ms"])

    def test_profiles_are_strictly_isolated(self):
        history = add_samples(learning.empty_history(), "root:one", multiplier=2.0)
        other = learning.predict("root:two", 100.0, [1.0, .2, .2, .3], history)
        self.assertEqual(other["method"], "OWNER_PRIOR")
        self.assertEqual(other["samples"], 0)

    def test_malformed_nan_and_unverified_rows_are_refused(self):
        with self.assertRaises(learning.Refused):
            learning.record(learning.empty_history(), "root:one", 100.0,
                            [1.0, math.nan, .2, .3], 101.0, "bad")
        history = learning.empty_history()
        malformed = copy.deepcopy(history)
        malformed["rows"].append({"profile_key": "root:one", "features": [1.0, .1, .2, .3],
                                  "base_ms": 100.0, "duration_ms": 101.0, "outcome": "FAILED",
                                  "verified": False, "outcome_id": "failed"})
        with self.assertRaises(learning.Refused):
            learning.predict("root:one", 100.0, [1.0, .1, .2, .3], malformed)
        with self.assertRaises(learning.Refused):
            learning.record(learning.empty_history(), "root:one", 1e-300,
                            [1.0, .1, .2, .3], 1.0, "ratio-overflow")

    def test_duplicate_outcomes_are_idempotent_only_when_identical(self):
        history = learning.record(learning.empty_history(), "root:one", 100.0,
                                  [1.0, .1, .2, .3], 110.0, "repeat")
        again = learning.record(history, "root:one", 100.0, [1.0, .1, .2, .3], 110.0, "repeat")
        self.assertEqual(again, history)
        with self.assertRaises(learning.Refused):
            learning.record(history, "root:one", 100.0, [1.0, .1, .2, .3], 111.0, "repeat")


if __name__ == "__main__":
    unittest.main()
