import copy
import unittest
from scripts import network_transfer as n
from scripts import placement


def seal(profile):
    profile.pop('profile_digest', None)
    profile['definition_digest'] = placement.digest(profile['definition'])
    profile['profile_digest'] = placement.digest(profile)
    return profile


def profile_fixture(source='host:dev', target='host:dgx', stamp=100.25):
    definition = {'protocol': 'SSH_NEW_CONNECTION_GENERATED_BYTES_V1',
                  'diagnostic_scope': 'DIAGNOSTIC_NOT_RESOURCE_LEASE', 'payload_bytes': 1048576,
                  'route_uid': 'access:host:dgx', 'route_digest': 'sha256:' + 'a'*64,
                  'worker_sha256': 'b'*64, 'client_sha256': 'c'*64,
                  'connection_mode': 'NEW_NO_MULTIPLEX', 'compression': 'DISABLED'}
    sample = {'elapsed_ms': 1.0, 'payload_bytes': 1048576, 'payload_sha256': 'd'*64, 'verified': True,
              'source_boot_id': source + ':boot', 'target_boot_id': target + ':boot'}
    profile = {'schema': 'omc-ssh-transfer-profile/1', 'uid': 'profile:' + source + ':' + target,
               'status': 'VERIFIED', 'from_host_uid': source, 'to_host_uid': target,
               'observer_host_uid': source, 'source_boot_id': sample['source_boot_id'],
               'target_boot_id': sample['target_boot_id'], 'definition': definition, 'payload_bytes': 1048576,
               'warmups': [copy.deepcopy(sample)], 'samples': [copy.deepcopy(sample) for _ in range(3)],
               'observed_at_epoch': stamp, 'ttl_seconds': 90,
               'physical_link_bandwidth': 'UNKNOWN', 'network_rtt_us': 'UNKNOWN'}
    profile['samples'][1]['elapsed_ms'] = 3.0
    profile['samples'][2]['elapsed_ms'] = 2.0
    return seal(profile)


class NetworkTransferTests(unittest.TestCase):
    def setUp(self):
        self.profile = profile_fixture()
        self.boots = {'host:dev': 'host:dev:boot', 'host:dgx': 'host:dgx:boot'}
        self.ref = {k: self.profile[k] for k in ('uid', 'definition_digest', 'from_host_uid', 'to_host_uid')}

    def test_exact_operation_reports_observed_max_without_granting_admission(self):
        result = n.estimate(self.profile, 1048576, self.ref, self.boots, 110)
        self.assertEqual(result['status'], 'VERIFIED')
        self.assertEqual(result['max_observed_operation_ms'], 3.0)
        self.assertEqual(result['median_observed_operation_ms'], 2.0)
        self.assertFalse(result['execution_authority'])
        self.assertEqual(result['statistical_bound'], 'NOT_ESTABLISHED')
        self.assertEqual(result['physical_link_bandwidth'], 'UNKNOWN')

    def test_no_payload_extrapolation_or_reference_substitution(self):
        for size in (449, 2097152, 1048576.0, True):
            self.assertEqual(n.estimate(self.profile, size, self.ref, self.boots, 110)['status'], 'UNKNOWN')
        for key, value in (('uid', 'other'), ('definition_digest', 'sha256:' + 'e'*64), ('to_host_uid', 'host:other')):
            ref = {**self.ref, key: value}
            self.assertEqual(n.estimate(self.profile, 1048576, ref, self.boots, 110)['status'], 'UNKNOWN')

    def test_expiry_future_missing_boot_and_reboot_never_reuse_profile(self):
        for now, boots in ((201, self.boots), (99, self.boots), (110, {}),
                           (110, {**self.boots, 'host:dgx': 'rebooted'})):
            result = n.profile_state(self.profile, boots, now)
            self.assertEqual(result['status'], 'UNKNOWN')
            self.assertFalse(result['execution_authority'])
        # Historical structural validation is valid even after its TTL expires.
        self.assertEqual(n.validate_profile(self.profile), self.profile)

    def test_integrity_and_method_checks_survive_recomputed_envelope_digest(self):
        changes = [lambda p: p['definition'].update(compression='ENABLED'),
                   lambda p: p['definition'].update(connection_mode='REUSED'),
                   lambda p: p['definition'].update(client_sha256='unknown'),
                   lambda p: p['samples'][0].update(source_boot_id='rebooted'),
                   lambda p: p['samples'][0].update(payload_sha256='e'*64),
                   lambda p: p['samples'][0].update(elapsed_ms=float('nan')),
                   lambda p: p.update(physical_link_bandwidth=1000),
                   lambda p: p.update(latency_us=1), lambda p: p.update(ttl_seconds=301),
                   lambda p: p['samples'].pop()]
        for change in changes:
            profile = copy.deepcopy(self.profile)
            change(profile)
            seal(profile)
            with self.subTest(change=change), self.assertRaises(ValueError):
                n.validate_profile(profile)
        profile = copy.deepcopy(self.profile)
        profile['samples'][0]['elapsed_ms'] = 10
        self.assertEqual(n.profile_state(profile, self.boots, 110)['status'], 'UNKNOWN')

    def test_failed_evidence_is_retained_but_never_estimated(self):
        failed = {k: self.profile[k] for k in ('schema', 'uid', 'from_host_uid', 'to_host_uid', 'observer_host_uid',
                                              'physical_link_bandwidth', 'network_rtt_us')}
        failed.update(status='FAILED', reason='remote timeout')
        self.assertEqual(n.validate_profile(failed), failed)
        self.assertEqual(n.estimate(failed, 1048576, self.ref, self.boots, 110)['status'], 'UNKNOWN')
