import random
import unittest

from scripts import pool_thresholds as water


class PoolGrowthStressTests(unittest.TestCase):
    def setUp(self):
        self.size = 400 * water.GIB
        self.policy = dict(
            schema='omc-pool-watermark-policy/v1', enabled=True, pool_uuid='pool',
            min_stop_percent=70, max_stop_percent=90, baseline_start_percent=85,
            baseline_stop_percent=80, emergency_percent=98, headroom_floor_bytes=8 * water.GIB,
            forecast_hours=4, growth_quantile=.9, sample_window_seconds=7200,
            max_sample_gap_seconds=300, decision_ttl_seconds=180, wait_per_batch_seconds=300,
            min_rate_samples=2, upward_points_per_hour=100,
        )
        self.capacity = dict(primary=800 * water.GIB, backup=800 * water.GIB)

    def samples(self, percentages):
        return [dict(epoch=120 * index, size_bytes=self.size, data_percent=value)
                for index, value in enumerate(percentages)]

    def rounds(self, candidates=500 * water.GIB):
        return [dict(id='round', retired=2 * water.GIB, duration=240,
                     candidates=candidates, epoch=240)]

    def test_latest_burst_overrides_flat_history(self):
        flat = self.samples([80] * 41)
        burst = self.samples([80] * 40 + [81])
        flat_target = water.optimize(self.policy, flat, self.rounds(), self.capacity)
        burst_target = water.optimize(self.policy, burst, self.rounds(), self.capacity)
        self.assertLess(burst_target['stop_percent'], flat_target['stop_percent'])
        self.assertGreater(burst_target['evidence']['latest_growth_Bps'], 0)
        self.assertGreater(burst_target['evidence']['latest_positive_delta_bytes'], 0)

    def test_one_byte_equivalent_growth_is_not_quantized_away(self):
        one_byte_percent = 1 / self.size * 100
        samples = self.samples([80, 80, 80 + one_byte_percent])
        decision = water.optimize(self.policy, samples, self.rounds(), self.capacity)
        self.assertGreaterEqual(decision['evidence']['latest_positive_delta_bytes'], .5)
        self.assertGreater(decision['evidence']['latest_growth_Bps'], 0)

    def test_reclaim_censoring_requires_fresh_non_reclaim_samples(self):
        masked = water.optimize(self.policy, self.samples([95, 94, 93]), self.rounds(), self.capacity)
        self.assertEqual((masked['reason'], masked['stop_percent']),
                         ('RECLAIM_CENSORED_RATE_SAMPLES', 70))
        recovered = water.optimize(self.policy, self.samples([95, 94, 93, 93, 93, 93]),
                                   self.rounds(), self.capacity)
        self.assertEqual(recovered['reason'], 'MEASURED_HEADROOM')
        self.assertGreater(recovered['stop_percent'], masked['stop_percent'])

    def test_no_remaining_candidates_or_full_route_hold_minimum_target(self):
        exhausted = water.optimize(self.policy, self.samples([90, 90, 90]), self.rounds(0), self.capacity)
        self.assertEqual((exhausted['reason'], exhausted['stop_percent']),
                         ('NO_VERIFIED_RECOVERY_CAPACITY', 70))
        full = water.optimize(self.policy, self.samples([90, 90, 90]), self.rounds(),
                              dict(primary=0, backup=800 * water.GIB))
        self.assertEqual((full['reason'], full['stop_percent']), ('ARCHIVE_ROUTE_FULL', 70))

    def test_optimum_within_the_model_matches_exhaustive_feasibility_search(self):
        # Independent oracle: try each allowed target and simulate the two reserve
        # debits at a constant growth rate (outage horizon, then draining a band).
        size = self.size
        horizon = self.policy['forecast_hours'] * 3600
        band = (self.policy['baseline_start_percent'] - self.policy['baseline_stop_percent'])
        refill = self.rounds()[0]['retired'] / (self.rounds()[0]['duration'] + self.policy['wait_per_batch_seconds'])
        interior = set()
        for step in range(1, 65):
            growth = step * .19 * water.GIB / 3600
            increase = growth * 120 * 100 / size
            decision = water.optimize(self.policy, self.samples([80, 80+increase, 80+2*increase]),
                                      self.rounds(), self.capacity)
            feasible = []
            for hundredths in range(7000, 9001):
                target = hundredths / 100
                room = (self.policy['emergency_percent']-target-band)*size/100
                remaining = room - self.policy['headroom_floor_bytes'] - growth*horizon
                if refill > growth and remaining >= growth * (size*band/100) / (refill-growth):
                    feasible.append(target)
            expected = max(feasible) if feasible else self.policy['min_stop_percent']
            self.assertAlmostEqual(decision['stop_percent'], expected, places=6)
            if 70 < expected < 90:
                interior.add(expected)
        self.assertGreater(len(interior),10)

    def test_seeded_monotonicity_and_physical_bounds(self):
        randomizer = random.Random(20261129)
        for _ in range(200):
            initial = randomizer.uniform(70, 90)
            middle = initial + randomizer.uniform(0, .5)
            latest = middle + randomizer.uniform(0, .5)
            samples = self.samples([initial, middle, latest])
            candidates = randomizer.uniform(1, 500) * water.GIB
            primary = randomizer.uniform(1, 800) * water.GIB
            backup = randomizer.uniform(1, 800) * water.GIB
            decision = water.optimize(self.policy, samples, self.rounds(candidates),
                                      dict(primary=primary, backup=backup))
            self.assertEqual(decision['mode'], 'ADAPTIVE')
            self.assertGreaterEqual(decision['stop_percent'], self.policy['min_stop_percent'])
            self.assertLessEqual(decision['stop_percent'], self.policy['max_stop_percent'])
            self.assertLess(decision['start_percent'], self.policy['emergency_percent'])
            self.assertAlmostEqual(decision['start_percent'] - decision['stop_percent'], 5)

            burst = self.samples([initial, middle, latest + .5])
            burst_decision = water.optimize(self.policy, burst, self.rounds(candidates),
                                             dict(primary=primary, backup=backup))
            self.assertLessEqual(burst_decision['stop_percent'], decision['stop_percent'])

            constrained = water.optimize(self.policy, samples, self.rounds(0),
                                         dict(primary=primary, backup=backup))
            self.assertLessEqual(constrained['stop_percent'], decision['stop_percent'])


if __name__ == '__main__':
    unittest.main()
