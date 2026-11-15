import base64
import copy
import tempfile
from pathlib import Path
import unittest

from scripts import network_chu as n
from scripts import network_chu_collect as collector
from scripts import rebalance_observation as observation
from scripts.placement import Refused, atomic
from tests.test_network_transfer import profile_fixture


def fixture():
    hosts = ('host:dev', 'host:pve', 'host:dgx')
    unknown = {'cpu': 'UNKNOWN', 'memory': 'UNKNOWN', 'gpu': 'UNKNOWN'}
    return {'schema': 'omc-chu-network-input/1', 'authority': 'OBSERVED_AND_DOCUMENTED',
            'owner_runtime': {'raw_owner_status_sha256': 'a'*64, 'foreign_exception': ['원문 그대로', 'order matters']},
            'entities': [{'uid': uid, 'kind': 'Host'} for uid in hosts] + [
                {'uid': 'device:GPU-a', 'kind': 'GPU', 'host_uid': 'host:dgx', 'memory_kind': 'UMA_SHARED'}],
            'registered_relations': [],
            'observations': [{'host_uid': uid, 'boot_id': uid + ':boot', 'observed_at_epoch': 100.25,
                              'ttl_seconds': 90, 'cpu': {'logical_count': 20},
                              'memory': {'total_bytes': 1024, 'available_bytes': 400},
                              'gpu': {'dedicated_memory_bytes': 'UNKNOWN'}, 'admission': dict(unknown)} for uid in hosts] + [
                {'owner_host_uid': 'host:pve', 'target_host_uid': 'host:dev', 'target_id': '307',
                 'observed_at_epoch': 100.25, 'ttl_seconds': 90, 'constraint': {'memory_max_bytes': 512}}],
            'links': [{'uid': 'link:dev:dgx', 'from_host_uid': 'host:dev', 'to_host_uid': 'host:dgx',
                       'bandwidth_bytes_per_second': 'UNKNOWN', 'latency_us': 'UNKNOWN'},
                      {'uid': 'link:dgx:dev', 'from_host_uid': 'host:dgx', 'to_host_uid': 'host:dev',
                       'bandwidth_bytes_per_second': 'UNKNOWN', 'latency_us': 'UNKNOWN'}],
            'admission': {uid: dict(unknown) for uid in hosts},
            'non_additivity': [{'owner_host_uid': 'host:pve', 'target_host_uid': 'host:dev', 'rule': 'NEVER_SUM'}]}


def reference():
    return {'owner': 'CHU_OS', 'head': 'f'*40, 'files': {name: 'a'*64 for name in n.REFERENCE_FILES}}


def values(bundle):
    import json
    return {obj['cid']: json.loads(base64.b64decode(obj['bytes_base64'])) for obj in bundle['objects']}


class NetworkChuTests(unittest.TestCase):
    def test_optional_transport_profiles_roundtrip_without_becoming_network_capacity(self):
        original = fixture()
        old = n.project(original, reference())
        data = copy.deepcopy(original)
        data['transport_profiles'] = [profile_fixture()]
        bundle = n.project(data, reference())
        self.assertEqual(n.validate(bundle), data)
        self.assertEqual(n.validate(old), original)
        self.assertEqual(n.project(original, reference()), old)
        self.assertNotIn('optional_collections', values(old)[old['identity']['root_cid']])
        roles = {v.get('semantic_role') for v in values(bundle).values()}
        self.assertTrue({'transfer_source', 'transfer_target', 'transfer_observer'} <= roles)
        topology = n.rebalance_topology(bundle, now=110, host_uid='host:dev')
        self.assertEqual(topology['links'], [])
        self.assertEqual(topology['transfer_profiles'], data['transport_profiles'])
        self.assertEqual(n.rebalance_transfer_profiles(bundle, 'host:dgx', now=110), [])
        self.assertEqual(n.rebalance_transfer_profiles(bundle, 'host:dev', now=201), [])
        self.assertEqual(n.query(bundle, now=201)['transport_profiles'][0]['state']['status'], 'UNKNOWN')
        data['observations'][0]['boot_id'] = 'rebooted'
        self.assertEqual(n.rebalance_transfer_profiles(n.project(data, reference()), 'host:dev', now=110), [])
        data['transport_profiles'] *= 2
        with self.assertRaisesRegex(Refused, 'Duplicate transport'):
            n.project(data, reference())

    def test_attributed_user_semantic_context_preserves_old_bytes_and_refuses_identity_or_measurement_claims(self):
        original = fixture()
        old = n.project(original, reference())
        data = copy.deepcopy(original)
        data['semantic_context'] = collector.semantic_context()
        bundle = n.project(data, reference())
        self.assertEqual(n.validate(bundle), data)
        self.assertEqual(n.query(bundle, now=110)['semantic_context'], data['semantic_context'])
        self.assertNotEqual(bundle['identity']['snapshot_cid'], old['identity']['snapshot_cid'])
        role_claim = data['semantic_context'][0]['claims'][0]
        self.assertEqual(role_claim['authority'], 'SECONDARY_AI')
        self.assertEqual(role_claim['source_authority'], 'USER_PRIMARY')
        self.assertEqual(role_claim['identity_resolution'], 'LEGACY_ALIAS_MATCH_NOT_HARDWARE_IDENTITY_CONFIRMED')
        self.assertEqual(role_claim['measurement_status'], 'NOT_MEASURED')
        for change in (lambda d: d['semantic_context'][0]['claims'][0].update(identity_resolution='HARDWARE_IDENTITY_CONFIRMED'),
                       lambda d: d['semantic_context'][0]['claims'][0].update(measurement_status='MEASURED'),
                       lambda d: d['semantic_context'][0].update(authority='USER_PRIMARY'),
                       lambda d: d['semantic_context'][0]['user_source'].update(sha256='0' * 64),
                       lambda d: d['semantic_context'][0]['claims'][0].update(user_excerpt='forged'),
                       lambda d: d['semantic_context'][0]['user_source'].update(path='../user-verbatim.txt'),
                       lambda d: d['semantic_context'][0]['claims'][1].update(kind='USER_DECLARED_ROLE_BINDING')):
            changed = copy.deepcopy(data)
            change(changed)
            with self.subTest(change=change), self.assertRaises(Refused):
                n.project(changed, reference())
        with self.assertRaisesRegex(Refused, 'belongs only'):
            n.project(data, reference(), network_uid='omc:network:other')

    def test_lossless_native_roundtrip_retains_foreign_metadata_and_roles(self):
        data = fixture()
        bundle = n.project(data, reference())
        self.assertEqual(n.validate(bundle), data)
        decoded = values(bundle)
        roles = {v.get('semantic_role') for v in decoded.values()}
        self.assertTrue({'source', 'target', 'physical_host', 'contained_host', 'resident_host'} <= roles)
        for link in data['links']:
            parent = n.cid(n.encoded(link))
            edge = next(e['record'] for e in bundle['edges'] if e['record']['participants'][0]['node'] == parent)
            parts = [decoded[p['node']] for p in edge['participants'][1:]]
            self.assertEqual([p['semantic_role'] for p in parts], ['source', 'target'])
            self.assertEqual([decoded[p['payload']]['uid'] for p in parts], [link['from_host_uid'], link['to_host_uid']])

    def test_identical_unknown_admission_shares_bytes_but_keeps_host_occurrences(self):
        bundle = n.project(fixture(), reference())
        decoded = values(bundle)
        occurrences = [v for v in decoded.values() if v.get('semantic_role') == 'admission' and
                       v['parent'] != bundle['identity']['root_cid']]
        self.assertEqual(len(occurrences), 3)
        self.assertEqual(len({v['payload'] for v in occurrences}), 1)
        self.assertEqual(len({v['parent'] for v in occurrences}), 3)

    def test_uma_and_shared_parent_do_not_become_aggregate_allocatable_capacity(self):
        report = n.query(n.project(fixture(), reference()), now=110)
        self.assertEqual(len(report['hosts']), 3)
        self.assertEqual(report['non_additivity'][0]['rule'], 'NEVER_SUM')
        self.assertEqual(report['devices'][0]['memory_kind'], 'UMA_SHARED')
        self.assertEqual(report['capacity_aggregation'], 'FORBIDDEN_WITHOUT_OWNER_DISJOINT_RESOURCE_POOLS')
        self.assertTrue(all(row['admission']['memory'] == 'UNKNOWN' for row in report['hosts']))
        self.assertEqual(report['eligible_measured_links'], [])
        with self.assertRaisesRegex(Refused, 'Unknown selected host'):
            n.query(n.project(fixture(), reference()), host_uid='host:unregistered')

    def test_unknown_links_never_enter_rebalancer_and_ttl_is_checked_at_read(self):
        bundle = n.project(fixture(), reference())
        self.assertEqual(n.rebalance_topology(bundle, now=110)['links'], [])
        self.assertTrue(all(r['observation_state'] == 'FRESH' for r in n.query(bundle, now=110)['hosts']))
        self.assertTrue(all(r['observation_state'] == 'STALE_OR_FUTURE' for r in n.query(bundle, now=201)['hosts']))
        self.assertTrue(all(r['observation_state'] == 'STALE_OR_FUTURE' for r in n.query(bundle, now=99)['hosts']))

    def test_only_fresh_measured_direction_with_matching_boots_crosses_reader(self):
        data = fixture()
        data['links'][0].update(source='REGISTERED_MEASUREMENT', source_boot_id='host:dev:boot',
                                target_boot_id='host:dgx:boot', bandwidth_bytes_per_second=1000,
                                latency_us=12.5, observed_at_epoch=101.25, ttl_seconds=30)
        bundle = n.project(data, reference())
        topology = n.rebalance_topology(bundle, now=110, host_uid='host:dev')
        self.assertEqual(len(topology['links']), 1)
        self.assertEqual(observation.normalize_topology(topology)['links'][0]['latency_us'], 12.5)
        self.assertEqual(n.rebalance_topology(bundle, now=132)['links'], [])
        self.assertEqual(n.rebalance_topology(bundle, now=110, host_uid='host:dgx')['links'], [])
        data['observations'][0]['boot_id'] = 'new-boot'
        self.assertEqual(n.rebalance_topology(n.project(data, reference()), now=110)['links'], [])
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'network.json'
            atomic(path, bundle)
            self.assertEqual(observation.network_chu_topology(path, 'host:dev', now=110), topology)

    def test_native_valid_role_swap_still_rejected_by_domain_binding(self):
        bundle = n.project(fixture(), reference())
        root = bundle['identity']['root_cid']
        chosen = next(edge for edge in bundle['edges'] if len(edge['record']['participants']) == 3 and edge['record']['participants'][0]['node'] != root)
        old = chosen['cid']
        chosen['record']['participants'][1:] = reversed(chosen['record']['participants'][1:])
        chosen['cid'] = n.cid(n.encoded(chosen['record']))
        bundle['edges'].sort(key=lambda e: e['cid'])
        bundle['state']['edges'] = sorted(chosen['cid'] if name == old else name for name in bundle['state']['edges'])
        bundle['identity']['snapshot_cid'] = n.cid(n.encoded(bundle['state']))
        with self.assertRaisesRegex(Refused, 'snapshot/roles/links'):
            n.validate(bundle)

    def test_new_observation_changes_content_state_but_preserves_stable_handle_and_old_bundle(self):
        old_data = fixture()
        old = n.project(old_data, reference())
        changed = copy.deepcopy(old_data)
        changed['observations'][0]['memory']['available_bytes'] = 100
        new = n.project(changed, reference())
        self.assertEqual(old['identity']['network_uid'], new['identity']['network_uid'])
        self.assertNotEqual(old['identity']['snapshot_cid'], new['identity']['snapshot_cid'])
        self.assertEqual(n.validate(old), old_data)
        old_handles = {k for k, v in values(old).items() if v.get('schema') == 'omc-network-handle/1'}
        new_handles = {k for k, v in values(new).items() if v.get('schema') == 'omc-network-handle/1'}
        self.assertEqual(old_handles, new_handles)
        changed_reference = reference()
        changed_reference['files']['spec/IDENTITY.md'] = 'b'*64
        new_contract = n.project(old_data, changed_reference)
        self.assertNotEqual(old['identity']['snapshot_cid'], new_contract['identity']['snapshot_cid'])

    def test_fake_admission_unregistered_endpoint_and_fabricated_link_rejected(self):
        changes = [lambda d: d['admission']['host:dev'].update(cpu='OWNER_SCHEDULABLE'),
                   lambda d: d['links'][0].update(to_host_uid='host:foreign'),
                   lambda d: d['links'][0].update(bandwidth_bytes_per_second=10),
                   lambda d: d['observations'][0]['admission'].update(cpu='OWNER_SCHEDULABLE')]
        for change in changes:
            data = fixture()
            change(data)
            with self.subTest(change=change):
                with self.assertRaises(Refused):
                    n.project(data, reference())

    def test_registered_unobserved_hosts_and_routers_do_not_gain_live_capacity(self):
        data = fixture()
        data['entities'] += [{'uid': 'host:offline', 'kind': 'Host', 'observation_status': 'UNOBSERVED_IN_CURRENT_OWNER_LEDGER'},
                             {'uid': 'router:inner', 'kind': 'Router'}, {'uid': 'access:offline', 'kind': 'AccessRoute'}]
        data['admission']['host:offline'] = {'cpu': 'UNKNOWN', 'memory': 'UNKNOWN', 'gpu': 'UNKNOWN'}
        data['registered_relations'] = [{'uid': 'registry:router:offline', 'source_uid': 'router:inner',
                                        'target_uid': 'host:offline', 'predicate': 'owner-original-predicate',
                                        'authority': 'SOURCE_DOCUMENT', 'evidence': 'REGISTERED_NOT_LIVE_VERIFIED'},
                                       {'uid': 'registry:access:offline', 'source_uid': 'access:offline',
                                        'target_uid': 'host:offline', 'predicate': 'TARGETS',
                                        'evidence': 'REGISTERED_NOT_LIVE_VERIFIED'}]
        bundle = n.project(data, reference())
        report = n.query(bundle, now=110, host_uid='host:offline')
        self.assertEqual(report['hosts'][0]['observation_state'], 'UNOBSERVED')
        self.assertEqual(report['hosts'][0]['observation'], {})
        self.assertEqual(report['hosts'][0]['admission']['memory'], 'UNKNOWN')
        self.assertEqual(report['registered_relations'], data['registered_relations'])
        self.assertEqual(report['eligible_measured_links'], [])
        self.assertEqual(report['access_routes'][0]['uid'], 'access:offline')
        self.assertEqual(report['devices'], [])
        self.assertEqual(n.validate(bundle), data)
        data['registered_relations'][0]['target_uid'] = 'host:outside-private-scope'
        with self.assertRaisesRegex(Refused, 'outside selected personal network'):
            n.project(data, reference())


if __name__ == '__main__':
    unittest.main()
