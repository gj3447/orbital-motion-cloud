import copy
import unittest

from scripts import rebalance
from tests.test_rebalance import NOW, cluster


class DiskPlacementTests(unittest.TestCase):
    def setUp(self):
        self.registry, self.state, self.obs = cluster()
        self.registry['policy'].update(require_disk_growth=True, allow_slo_repair=True)
        self.registry['disk_pools'] = {'root': 'host:a', 'bulk': 'host:b'}
        for host in self.registry['hosts']:
            host['placement_authority'] = 'DW'
        for work in self.registry['workloads']:
            work['disk_growth_bytes'] = 100
            for profile in work['profiles']:
                profile['disk_pool_uid'] = 'root' if profile['host_uid'] == 'host:a' else 'bulk'
        for pool, owner in self.registry['disk_pools'].items():
            self.obs[owner]['disk_pools'] = {pool: {
                'pool_uid': pool, 'available_growth_bytes': 110, 'allocation_state': 'OWNER_SCHEDULABLE',
                'observed_at_epoch': NOW - 8, 'ttl_seconds': 10}}

    def plan(self):
        return rebalance.make_plan(self.registry, self.state, self.obs, now=NOW)

    def test_joint_decision_and_shared_pool_alias(self):
        result = self.plan()
        self.assertEqual(result['status'], 'READY')
        self.assertEqual(len(result['moves']), 1)
        self.assertEqual(result['expires_at_epoch'], NOW+2)
        for pool in result['metrics']['disk']['pools'].values():
            self.assertEqual(pool['remaining_bytes'], 10)
        self.assertEqual(result['baseline_policy_violations'][0]['requested_bytes'], 200)
        for work in self.registry['workloads']:
            work['profiles'][1]['disk_pool_uid'] = 'root'
        self.assertEqual(self.plan()['status'], 'BLOCKED')

    def test_disk_capacity_cannot_override_ram_or_authority(self):
        self.obs['host:b']['memory']['available_bytes'] = 1
        self.assertEqual(self.plan()['status'], 'BLOCKED')
        self.obs['host:b']['memory']['available_bytes'] = 1000
        self.registry['hosts'][1]['placement_authority'] = 'METAHUMO'
        plan = self.plan()
        self.assertEqual(plan['status'], 'BLOCKED')
        self.assertIn('Placement authority boundary', plan['rejected_candidates'])

    def test_stale_target_and_missing_declaration(self):
        self.obs['host:b']['disk_pools']['bulk']['observed_at_epoch'] = NOW-11
        self.assertEqual(self.plan()['status'], 'BLOCKED')
        del self.registry['workloads'][0]['disk_growth_bytes']
        with self.assertRaisesRegex(ValueError, 'Explicit disk growth'):
            self.plan()

    def test_owner_identity_and_malformed_observations(self):
        original = self.obs['host:a']['disk_pools']
        for sample in (None, [], {'root': {**original['root'], 'pool_uid': 'other'}},
                       {'root': {**original['root'], 'allocation_state': 'OBSERVED'}}):
            with self.subTest(sample=sample):
                self.obs['host:a']['disk_pools'] = copy.deepcopy(sample)
                with self.assertRaisesRegex(ValueError, 'Owner disk budget unavailable'):
                    self.plan()
