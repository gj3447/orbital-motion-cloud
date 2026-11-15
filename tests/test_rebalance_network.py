import copy
import unittest

from scripts import rebalance_network as network


NOW = 1_000.0


def observations():
    return {uid: {'boot_id': 'boot-' + uid[-1], 'observed_at_epoch': NOW, 'ttl_seconds': 60}
            for uid in ('host:a', 'host:b')}


def link(uid, source, target):
    return {'uid': uid, 'from_host_uid': source, 'to_host_uid': target,
            'from_device_uuid': 'GPU-' + source[-1].upper(), 'to_device_uuid': 'GPU-' + target[-1].upper(),
            'source': 'REGISTERED_MEASUREMENT', 'source_boot_id': 'boot-' + source[-1],
            'target_boot_id': 'boot-' + target[-1], 'observed_at_epoch': NOW, 'ttl_seconds': 60,
            'effective_bandwidth_bytes_per_second': 100, 'bandwidth_bytes_per_second': 100,
            'latency_us': 25, 'capacity_semantics': 'TOTAL_EFFECTIVE_CAPACITY', 'background_bytes_per_second': 20}


def model(shared=False):
    forward, reverse = link('link:a-b', 'host:a', 'host:b'), link('link:b-a', 'host:b', 'host:a')
    value = {'schema': 'omc-network-contention-model/1', 'links': [forward, reverse], 'bottleneck_domains': [],
             'independent_link_uids': [] if shared else ['link:a-b', 'link:b-a']}
    if shared:
        domain = copy.deepcopy(forward)
        domain.update(uid='domain:half-duplex', measurement_uid='measurement:half-duplex',
                      member_link_uids=['link:a-b', 'link:b-a'], observed_by_host_uid='host:a', observer_boot_id='boot-a')
        value['bottleneck_domains'] = [domain]
    return value


class RebalanceNetworkTests(unittest.TestCase):
    def test_registered_shared_domain_aggregates_opposite_directions_and_background_once(self):
        admitted = network.admit(model(shared=True), observations(), [
            {'link_uid': 'link:a-b', 'sustained_bytes_per_second': 40, 'migration_bytes': 200},
            {'link_uid': 'link:b-a', 'sustained_bytes_per_second': 20, 'migration_bytes': 0},
        ], window_seconds=10, max_fraction=1, now=NOW)
        domain = next(row for row in admitted['domains'] if row['domain_uid'] == 'shared:domain:half-duplex')
        self.assertEqual(domain['background_bytes_per_second'], 20)
        self.assertEqual(domain['available_bytes_per_second'], 80)
        self.assertEqual(domain['reserved_bytes_per_second'], 80)
        with self.assertRaisesRegex(network.Refused, 'domain:half-duplex'):
            network.admit(model(shared=True), observations(), [
                {'link_uid': 'link:a-b', 'sustained_bytes_per_second': 41, 'migration_bytes': 200},
                {'link_uid': 'link:b-a', 'sustained_bytes_per_second': 20, 'migration_bytes': 0},
            ], 10, 1, now=NOW)

    def test_opposite_directions_are_full_duplex_without_registered_shared_domain(self):
        result = network.admit(model(), observations(), [
            {'link_uid': 'link:a-b', 'sustained_bytes_per_second': 80, 'migration_bytes': 0},
            {'link_uid': 'link:b-a', 'sustained_bytes_per_second': 80, 'migration_bytes': 0},
        ], 10, 1, now=NOW)
        self.assertEqual(len(result['domains']), 2)
        self.assertTrue(all(row['remaining_bytes_per_second'] == 0 for row in result['domains']))

    def test_unknown_or_stale_measurement_and_double_subtracted_background_are_refused(self):
        unknown = model(); unknown['links'][0]['effective_bandwidth_bytes_per_second'] = 'UNKNOWN'
        with self.assertRaisesRegex(network.Refused, 'effective bandwidth'):
            network.validate_model(unknown, observations(), NOW)
        stale = model(); stale['links'][0]['observed_at_epoch'] = NOW - 61
        with self.assertRaisesRegex(network.Refused, 'stale/future'):
            network.validate_model(stale, observations(), NOW)
        available = model(); available['links'][0]['capacity_semantics'] = 'AVAILABLE_AFTER_BACKGROUND'
        with self.assertRaisesRegex(network.Refused, 'cannot subtract'):
            network.validate_model(available, observations(), NOW)
        unknown_background = model(); unknown_background['links'][0]['background_bytes_per_second'] = 'UNKNOWN'
        with self.assertRaisesRegex(network.Refused, 'background'):
            network.validate_model(unknown_background, observations(), NOW)
        false_background = model(); false_background['links'][0]['capacity_semantics'] = 'AVAILABLE_AFTER_BACKGROUND'
        false_background['links'][0]['background_bytes_per_second'] = False
        with self.assertRaisesRegex(network.Refused, 'cannot subtract'):
            network.validate_model(false_background, observations(), NOW)
        conflicting = model(); conflicting['links'][0]['bandwidth_bytes_per_second'] = 99
        with self.assertRaisesRegex(network.Refused, 'conflicting bandwidth'):
            network.validate_model(conflicting, observations(), NOW)

    def test_resolve_requires_exact_observed_measurement(self):
        observed = copy.deepcopy(model()['links'][0])
        observed.pop('uid'); observed.pop('effective_bandwidth_bytes_per_second'); observed.pop('capacity_semantics'); observed.pop('background_bytes_per_second')
        resolved = network.resolve_link(model(), observed)
        self.assertEqual(resolved['link_uid'], 'link:a-b')
        self.assertEqual(resolved['effective_available_bytes_per_second'], 80)
        observed['latency_us'] = 26
        with self.assertRaisesRegex(network.Refused, 'contradictory'):
            network.resolve_link(model(), observed)

    def test_same_host_path_validates_target_boot_binding(self):
        value = model()
        local = link('link:gpu-a0-a1', 'host:a', 'host:a')
        local['from_device_uuid'], local['to_device_uuid'] = 'GPU-A0', 'GPU-A1'
        value['links'] = [local]
        value['independent_link_uids'] = [local['uid']]
        network.validate_model(value, observations(), NOW)
        value['links'][0]['target_boot_id'] = 'old-boot'
        with self.assertRaisesRegex(network.Refused, 'boot identity'):
            network.validate_model(value, observations(), NOW)

    def test_one_link_can_charge_multiple_registered_serial_domains(self):
        value = model()
        for uid in ('domain:wan', 'domain:nic'):
            domain = copy.deepcopy(value['links'][0]); domain.update(uid=uid, member_link_uids=['link:a-b'],
                                                                      observed_by_host_uid='host:a', observer_boot_id='boot-a')
            value['bottleneck_domains'].append(domain)
        result = network.admit(value, observations(), [{'link_uid': 'link:a-b', 'sustained_bytes_per_second': 50, 'migration_bytes': 0}], 10, 1, NOW)
        self.assertEqual({row['domain_uid'] for row in result['domains']}, {'shared:domain:wan', 'shared:domain:nic', 'per-link:link:a-b', 'per-link:link:b-a'})
        self.assertEqual(result['demands'][0]['domain_uids'], ['shared:domain:wan', 'shared:domain:nic', 'per-link:link:a-b'])

    def test_per_link_limit_and_registered_sharing_are_both_enforced(self):
        value = model(shared=True)
        value['links'][0]['effective_bandwidth_bytes_per_second'] = 50
        value['links'][0]['bandwidth_bytes_per_second'] = 50
        value['links'][0]['background_bytes_per_second'] = 0
        value['bottleneck_domains'][0]['effective_bandwidth_bytes_per_second'] = 1_000
        value['bottleneck_domains'][0]['bandwidth_bytes_per_second'] = 1_000
        value['bottleneck_domains'][0]['background_bytes_per_second'] = 0
        with self.assertRaisesRegex(network.Refused, 'per-link:link:a-b'):
            network.admit(value, observations(), [{'link_uid': 'link:a-b', 'sustained_bytes_per_second': 60, 'migration_bytes': 0}], 10, 1, NOW)
        over = network.admit(value, observations(), [{'link_uid': 'link:a-b', 'sustained_bytes_per_second': 60, 'migration_bytes': 0}], 10, 1, NOW,
                            allow_overcommit=True)
        self.assertEqual(over['status'], 'OVER_CAPACITY')
        self.assertEqual(over['violations'][0]['domain_uid'], 'per-link:link:a-b')

    def test_unknown_sharing_and_stale_domain_observer_are_hard_refusals(self):
        unknown = model(); unknown['independent_link_uids'] = ['link:a-b']
        with self.assertRaisesRegex(network.Refused, 'Unknown shared-topology'):
            network.validate_model(unknown, observations(), NOW)
        stale = model(shared=True)
        stale['bottleneck_domains'][0]['observer_boot_id'] = 'old-boot'
        with self.assertRaisesRegex(network.Refused, 'observer boot'):
            network.validate_model(stale, observations(), NOW)


if __name__ == '__main__':
    unittest.main()
