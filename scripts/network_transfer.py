"""Exact SSH operation observations, never physical link capacity or admission."""
import json
import math
import re
import time

try:
    from .placement import digest
except ImportError:
    from placement import digest

PAYLOAD_BYTES = 1048576
SCOPE = 'DIAGNOSTIC_NOT_PLACEMENT_COST'


def require(ok, message):
    if not ok:
        raise ValueError(message)


def number(value):
    return type(value) in (int, float) and math.isfinite(value)


def text(value):
    return isinstance(value, str) and 0 < len(value) <= 512 and value != 'UNKNOWN'


def hash_value(value, prefixed=False):
    return isinstance(value, str) and re.fullmatch(('sha256:' if prefixed else '') + '[a-f0-9]{64}', value)


def validate_profile(profile):
    """Validate historical evidence without making any current freshness claim."""
    require(isinstance(profile, dict) and profile.get('schema') == 'omc-ssh-transfer-profile/1', 'profile schema')
    require(len(json.dumps(profile, allow_nan=False).encode()) <= 65536, 'profile size bound')
    require(profile.get('status') in ('VERIFIED', 'FAILED'), 'profile status')
    for key in ('uid', 'from_host_uid', 'to_host_uid', 'observer_host_uid'):
        require(text(profile.get(key)), 'profile identity: ' + key)
    require(profile['from_host_uid'] != profile['to_host_uid'], 'profile direction')
    require(profile.get('physical_link_bandwidth') == 'UNKNOWN' and profile.get('network_rtt_us') == 'UNKNOWN',
            'physical metric masquerade')
    require(not any(k in profile for k in ('bandwidth_bytes_per_second', 'latency_us', 'bandwidth_Bps')),
            'application evidence cannot declare physical network metrics')
    if profile['status'] == 'FAILED':
        require(text(profile.get('reason')), 'failed profile reason required')
        return profile
    definition = profile.get('definition')
    require(isinstance(definition, dict) and definition.get('protocol') in {'SSH_NEW_CONNECTION_GENERATED_BYTES_V1', 'DW_SIGN_SSH_JSON_HEX_GENERATED_BYTES_V2'}, 'method')
    require(definition.get('diagnostic_scope') == 'DIAGNOSTIC_NOT_RESOURCE_LEASE', 'diagnostic scope')
    require(definition.get('connection_mode') == 'NEW_NO_MULTIPLEX' and definition.get('compression') == 'DISABLED',
            'connection method')
    require(text(definition.get('route_uid')) and hash_value(definition.get('route_digest'), True), 'route definition')
    require(all(hash_value(definition.get(k)) for k in ('worker_sha256', 'client_sha256')), 'code definition')
    require(definition.get('payload_bytes') == PAYLOAD_BYTES and profile.get('payload_bytes') == PAYLOAD_BYTES,
            'exact payload bytes')
    require(profile.get('definition_digest') == digest(definition), 'definition digest')
    require(all(text(profile.get(k)) for k in ('source_boot_id', 'target_boot_id')), 'boot identity')
    require(number(profile.get('observed_at_epoch')) and profile['observed_at_epoch'] > 0, 'observation time')
    require(type(profile.get('ttl_seconds')) is int and 1 <= profile['ttl_seconds'] <= 90, 'ttl bound')
    for key, count in (('warmups', 1), ('samples', 3)):
        rows = profile.get(key)
        require(isinstance(rows, list) and len(rows) == count, 'sample count: ' + key)
        for sample in rows:
            require(isinstance(sample, dict) and sample.get('verified') is True and
                    sample.get('payload_bytes') == PAYLOAD_BYTES and hash_value(sample.get('payload_sha256')),
                    'sample byte verification')
            require(number(sample.get('elapsed_ms')) and 0 < sample['elapsed_ms'] <= 60000, 'sample duration')
            require(sample.get('source_boot_id') == profile['source_boot_id'] and
                    sample.get('target_boot_id') == profile['target_boot_id'], 'sample boot mismatch')
    require(len({s['payload_sha256'] for s in profile['warmups'] + profile['samples']}) == 1, 'sample payload changed')
    unsigned = dict(profile)
    claimed = unsigned.pop('profile_digest', None)
    require(claimed == digest(unsigned), 'profile digest')
    return profile


def unknown(reason):
    return {'status': 'UNKNOWN', 'reason': reason, 'scope': SCOPE, 'execution_authority': False}


def profile_state(profile, boots, now=None):
    try:
        validate_profile(profile)
        if profile['status'] != 'VERIFIED':
            return unknown('profile failed')
        now = time.time() if now is None else now
        require(number(now), 'unknown current time')
        age = now - profile['observed_at_epoch']
        require(age >= 0, 'future profile')
        require(age <= profile['ttl_seconds'], 'stale profile')
        require(isinstance(boots, dict) and all(text(boots.get(profile[k])) for k in ('from_host_uid', 'to_host_uid')),
                'unbound endpoint boot')
        require(boots[profile['from_host_uid']] == profile['source_boot_id'] and
                boots[profile['to_host_uid']] == profile['target_boot_id'], 'boot mismatch')
        return {'status': 'VERIFIED', 'scope': SCOPE, 'execution_authority': False}
    except (ValueError, KeyError, TypeError, OverflowError) as error:
        return unknown(str(error))


def estimate(profile, payload_bytes, profile_ref, boots, now=None):
    state = profile_state(profile, boots, now)
    if state['status'] != 'VERIFIED':
        return state
    try:
        require(isinstance(profile_ref, dict) and profile_ref.get('uid') == profile['uid'] and
                profile_ref.get('definition_digest') == profile['definition_digest'], 'reference mismatch')
        for key in ('from_host_uid', 'to_host_uid'):
            require(key not in profile_ref or profile_ref[key] == profile[key], 'reference direction mismatch')
        require(type(payload_bytes) is int and payload_bytes == profile['payload_bytes'], 'no extrapolation')
        values = sorted(sample['elapsed_ms'] for sample in profile['samples'])
        return {**state, 'profile_uid': profile['uid'], 'profile_digest': profile['profile_digest'],
                'definition_digest': profile['definition_digest'], 'payload_bytes': payload_bytes,
                'max_observed_operation_ms': values[-1], 'median_observed_operation_ms': values[1],
                'measurement_scope': ('DW_SIGN_SSH_JSON_HEX_GENERATE_TRANSFER_HASH_EXIT' if profile['definition']['protocol'] == 'DW_SIGN_SSH_JSON_HEX_GENERATED_BYTES_V2' else 'SSH_CONNECT_GENERATE_TRANSFER_HASH_EXIT'),
                'statistical_bound': 'NOT_ESTABLISHED', 'physical_link_bandwidth': 'UNKNOWN', 'network_rtt_us': 'UNKNOWN'}
    except (ValueError, KeyError, TypeError) as error:
        return unknown(str(error))
