import unittest

from scripts import owner_rebalance as owner


class OwnerStorageTests(unittest.TestCase):
    def setUp(self):
        self.config = {'owner_rebalancers': [{'id': 'lab', 'namespace': 'company', 'node': 'delltower',
                       'host_uid': 'host:dell', 'ssh_alias': 'registered-dell', 'ttl_seconds': 30}]}
        self.raw = {'schema': 'memory-manager.resource-rebalance/v1', 'owner': 'MEMORY_MANAGER',
                    'node': 'delltower', 'at': 1000, 'fresh': True, 'config_matches': True,
                    'record_status': 'STOPPED_NO_PROGRESS', 'completed_bytes': 100,
                    'rounds': 3, 'no_progress': 3, 'graph_sha256': 'a' * 64,
                    'volumes': [{'path': '/', 'free_bytes': 1, 'total_bytes': 100,
                                 'trigger_bytes': 10, 'target_bytes': 20}]}

    def inspect(self):
        return owner.observe_storage(self.config, reader=lambda _: self.raw, clock=lambda: 1001)[0]

    def test_fresh_observation_preserves_stopped_disk_outcome(self):
        row = self.inspect()
        self.assertTrue(row['fresh'])
        self.assertTrue(row['pressure_active'])
        self.assertEqual(row['execution_status'], 'STOPPED_NO_PROGRESS')
        self.assertFalse(row['allocation_authority'])
        self.assertEqual(row['health_scope'], 'REGISTERED_FILESYSTEMS_ONLY')
        self.assertEqual(row['controlled_filesystems'], ['/'])

    def test_stale_policy_cannot_be_presented_as_healthy(self):
        self.raw['config_matches'] = False
        self.assertEqual(self.inspect()['status'], 'STALE')
        self.assertEqual(self.inspect()['execution_status'], 'STOPPED_NO_PROGRESS')

    def test_wrong_owner_future_clock_and_invalid_counter_fail_closed(self):
        for key, value in [('node', 'another-host'), ('owner', 'someone-else'), ('at', 2000)]:
            old = self.raw[key]; self.raw[key] = value
            self.assertEqual(self.inspect()['status'], 'UNAVAILABLE')
            self.raw[key] = old
        self.raw['volumes'][0]['free_bytes'] = float('nan')
        self.assertEqual(self.inspect()['status'], 'UNAVAILABLE')

    def test_unregistered_owner_is_not_contacted(self):
        self.assertEqual(owner.observe_storage({}, reader=lambda _: self.fail('unexpected transport')), [])

    def test_healthy_disk_does_not_hide_blocked_catalog_refresh(self):
        self.raw.update(record_status='HEALTHY', catalog_refresh={
            'status': 'BLOCKED', 'fresh': False, 'reason': 'unclassified native owner',
            'private_internal_path': '/not/for/projection'})
        row = self.inspect()
        self.assertEqual(row['execution_status'], 'HEALTHY')
        self.assertEqual(row['catalog_refresh']['status'], 'BLOCKED')
        self.assertFalse(row['catalog_refresh']['fresh'])
        self.assertNotIn('private_internal_path', row['catalog_refresh'])


if __name__ == '__main__': unittest.main()
