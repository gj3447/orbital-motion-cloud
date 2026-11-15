"""Bounded, evidence-bound network contention admission for OMC placements.

This module has no probes, owner writes, reservations, or learned throughput
prediction.  It consumes only registered, fresh directed measurements.
"""
import copy
import math
import time

try:
    from .placement import Refused, require
except ImportError:
    from placement import Refused, require


SCHEMA = 'omc-network-contention-model/1'
TOTAL = 'TOTAL_EFFECTIVE_CAPACITY'
AVAILABLE = 'AVAILABLE_AFTER_BACKGROUND'
SEMANTICS = {TOTAL, AVAILABLE}


def number(value, name, minimum=0, maximum=10**18):
    require(type(value) in (int, float) and math.isfinite(value) and minimum <= value <= maximum,
            'Unknown/invalid ' + name)
    return value


def identifiers(rows, field, name):
    require(isinstance(rows, list) and len(rows) <= 64, name + ' bound')
    result = {}
    for row in rows:
        require(isinstance(row, dict) and isinstance(row.get(field), str) and row[field], name + ' ID required')
        require(row[field] not in result, 'Duplicate ' + name + ' ID')
        result[row[field]] = row
    return result


def _fresh(row, observations, now, label):
    source, target = row.get('from_host_uid'), row.get('to_host_uid')
    require(isinstance(source, str) and isinstance(target, str), label + ' endpoints')
    if source == target:
        require(isinstance(row.get('from_device_uuid'), str) and isinstance(row.get('to_device_uuid'), str) and
                row['from_device_uuid'] != row['to_device_uuid'], label + ' same-host device endpoints')
    require(source in observations and target in observations, label + ' observation endpoint absent')
    # Keep endpoint position, rather than selecting the key from its UID: a
    # same-host GPU path has two boot bindings which must both remain current.
    for uid, boot_key in ((source, 'source_boot_id'), (target, 'target_boot_id')):
        observed = observations[uid]
        require(isinstance(observed, dict) and observed.get('boot_id') == row.get(boot_key) and
                isinstance(observed.get('boot_id'), str) and observed['boot_id'], label + ' boot identity')
        age = now - number(observed.get('observed_at_epoch'), label + ' endpoint time')
        require(0 <= age <= number(observed.get('ttl_seconds'), label + ' endpoint TTL', 1, 300), label + ' endpoint stale/future')
    age = now - number(row.get('observed_at_epoch'), label + ' timestamp')
    require(0 <= age <= number(row.get('ttl_seconds'), label + ' TTL', 1, 300), label + ' stale/future')


def _capacity_value(row, label):
    capacity = number(row.get('effective_bandwidth_bytes_per_second'), label + ' effective bandwidth', 1)
    if 'bandwidth_bytes_per_second' in row:
        require(type(row['bandwidth_bytes_per_second']) in (int, float) and
                not isinstance(row['bandwidth_bytes_per_second'], bool) and
                math.isfinite(row['bandwidth_bytes_per_second']) and
                row['bandwidth_bytes_per_second'] == capacity,
                label + ' conflicting bandwidth fields')
    semantics = row.get('capacity_semantics')
    require(semantics in SEMANTICS, label + ' capacity semantics')
    background = row.get('background_bytes_per_second', 'UNKNOWN')
    if semantics == TOTAL:
        background = number(background, label + ' background', 0)
        require(background <= capacity, label + ' background exceeds capacity')
        return capacity - background, background
    require(background == 'UNKNOWN' or (type(background) in (int, float) and not isinstance(background, bool) and
                                        math.isfinite(background) and background == 0),
            label + ' available capacity cannot subtract background again')
    return capacity, 0


def _capacity(row, observations, now, label):
    require(row.get('source') == 'REGISTERED_MEASUREMENT', label + ' is unmeasured')
    _fresh(row, observations, now, label)
    number(row.get('latency_us'), label + ' latency', 0)
    return _capacity_value(row, label)


def _domain_capacity(domain, observations, now):
    require(domain.get('source') == 'REGISTERED_MEASUREMENT', 'bottleneck domain is unmeasured')
    observer = domain.get('observed_by_host_uid')
    require(isinstance(observer, str) and observer in observations and
            domain.get('observer_boot_id') == observations[observer].get('boot_id') and domain.get('observer_boot_id'),
            'bottleneck domain observer boot identity')
    observed = observations[observer]
    age = now - number(observed.get('observed_at_epoch'), 'bottleneck observer time')
    require(0 <= age <= number(observed.get('ttl_seconds'), 'bottleneck observer TTL', 1, 300),
            'bottleneck observer stale/future')
    age = now - number(domain.get('observed_at_epoch'), 'bottleneck domain timestamp')
    require(0 <= age <= number(domain.get('ttl_seconds'), 'bottleneck domain TTL', 1, 300),
            'bottleneck domain stale/future')
    return _capacity_value(domain, 'bottleneck domain')


def validate_model(model, observations, now=None):
    """Return a normalized immutable view; reject unknown/stale model evidence."""
    now = time.time() if now is None else now
    number(now, 'current time')
    require(isinstance(model, dict) and model.get('schema') == SCHEMA, 'Network contention model schema')
    require(isinstance(observations, dict), 'Network observations required')
    links = identifiers(model.get('links'), 'uid', 'directed link')
    require(links, 'At least one directed link required')
    for uid, link in links.items():
        require(link.get('uid') == uid, 'Directed link identity changed')
        _capacity(link, observations, now, 'directed link')
    domains = identifiers(model.get('bottleneck_domains', []), 'uid', 'bottleneck domain')
    independent = model.get('independent_link_uids')
    require(isinstance(independent, list) and len(independent) <= len(links) and len(set(independent)) == len(independent) and
            set(independent) <= set(links), 'Invalid independent link registration')
    normalized = {}
    for uid, domain in domains.items():
        members = domain.get('member_link_uids')
        require(isinstance(members, list) and members and len(members) <= 32 and len(set(members)) == len(members) and
                set(members) <= set(links), 'Invalid bottleneck domain members')
        available, background = _domain_capacity(domain, observations, now)
        key = 'shared:' + uid
        require(key not in normalized, 'Bottleneck domain namespace collision')
        normalized[key] = {'uid': key, 'member_link_uids': list(members), 'available_bytes_per_second': available,
                           'background_bytes_per_second': background,
                           'latency_by_link_us': {link_uid: links[link_uid]['latency_us'] for link_uid in members},
                           'measurement_uid': domain.get('measurement_uid', uid)}
    for uid, link in links.items():
        in_shared = any(uid in domain['member_link_uids'] for domain in normalized.values())
        require(in_shared or uid in independent, 'Unknown shared-topology registration for directed link')
        available, background = _capacity(link, observations, now, 'directed link')
        key = 'per-link:' + uid
        normalized[key] = {'uid': key, 'member_link_uids': [uid],
                           'available_bytes_per_second': available, 'background_bytes_per_second': background,
                           'latency_by_link_us': {uid: link['latency_us']}, 'measurement_uid': uid}
    return {'schema': SCHEMA, 'links': copy.deepcopy(links), 'domains': normalized,
            'evidence_pins': copy.deepcopy(model.get('evidence_pins', [])),
            'learned_prediction': 'UNSUPPORTED'}


def resolve_link(model, observed_link):
    """Bind one measured rebalancer path to exactly one pinned model link."""
    require(isinstance(model, dict) and model.get('schema') == SCHEMA and isinstance(observed_link, dict),
            'Network contention model/observed link required')
    keys = ('from_host_uid', 'to_host_uid', 'from_device_uuid', 'to_device_uuid', 'source', 'source_boot_id', 'target_boot_id',
            'observed_at_epoch', 'ttl_seconds', 'bandwidth_bytes_per_second', 'latency_us')
    matches = []
    for row in model.get('links', []):
        expected = dict(row)
        expected['bandwidth_bytes_per_second'] = expected.get('effective_bandwidth_bytes_per_second')
        if all(expected.get(key) == observed_link.get(key) for key in keys):
            matches.append(row)
    require(len(matches) == 1, 'Unknown/ambiguous or contradictory contention-model link')
    link = matches[0]
    capacity = number(link['effective_bandwidth_bytes_per_second'], 'model effective bandwidth', 1)
    semantics = link.get('capacity_semantics')
    require(semantics in SEMANTICS, 'Model link capacity semantics')
    background = link.get('background_bytes_per_second', 'UNKNOWN')
    if semantics == TOTAL:
        background = number(background, 'model link background', 0)
        require(background <= capacity, 'Model link background exceeds capacity')
        available = capacity - background
    else:
        require(background in ('UNKNOWN', 0), 'Available model link cannot subtract background again')
        available = capacity
    return {'link_uid': link['uid'], 'effective_available_bytes_per_second': available,
            'latency_us': observed_link['latency_us'], 'capacity_semantics': semantics,
            'background_bytes_per_second': background}


def admit(model, observations, demands, window_seconds, max_fraction, now=None, *, allow_overcommit=False):
    """Aggregate registered traffic within explicit bottleneck domains.

    Each demand carries sustained traffic plus a migration byte budget converted
    to a window-average rate.  Latency is reported per directed link; it is not
    inferred for an opposite direction.
    """
    checked = validate_model(model, observations, now)
    window_seconds = number(window_seconds, 'network window seconds', 1)
    max_fraction = number(max_fraction, 'network headroom fraction', 0.01)
    require(max_fraction <= 1, 'Network headroom fraction')
    require(type(allow_overcommit) is bool, 'Network overcommit flag')
    require(isinstance(demands, list) and len(demands) <= 128, 'Network demand bound')
    domains_for_link = {uid: [] for uid in checked['links']}
    for domain in checked['domains'].values():
        for member in domain['member_link_uids']:
            domains_for_link[member].append(domain)
    loads = {uid: 0.0 for uid in checked['domains']}
    rows = []
    for demand in demands:
        require(isinstance(demand, dict) and isinstance(demand.get('link_uid'), str), 'Network demand link required')
        link_uid = demand['link_uid']
        require(link_uid in checked['links'], 'Unknown network demand link')
        sustained = number(demand.get('sustained_bytes_per_second', 0), 'sustained network demand', 0)
        migration = number(demand.get('migration_bytes', 0), 'migration network demand', 0)
        rate = sustained + migration / window_seconds
        domains = domains_for_link[link_uid]
        require(domains, 'Network demand has no bottleneck domain')
        for domain in domains:
            loads[domain['uid']] += rate
        rows.append({'link_uid': link_uid, 'domain_uids': [domain['uid'] for domain in domains], 'sustained_bytes_per_second': sustained,
                     'migration_bytes': migration, 'reserved_bytes_per_second': rate,
                     'latency_us': checked['links'][link_uid]['latency_us']})
    domain_rows = []
    violations = []
    for uid, domain in sorted(checked['domains'].items()):
        allowed = domain['available_bytes_per_second'] * max_fraction
        load = loads[uid]
        if load > allowed:
            if not allow_overcommit:
                raise Refused('Network bottleneck capacity exhausted: ' + uid)
            violations.append({'reason': 'Network bottleneck capacity exhausted', 'domain_uid': uid,
                               'reserved_bytes_per_second': load, 'allowed_bytes_per_second': allowed})
        domain_rows.append({'domain_uid': uid, 'member_link_uids': domain['member_link_uids'],
                            'available_bytes_per_second': domain['available_bytes_per_second'],
                            'background_bytes_per_second': domain['background_bytes_per_second'],
                            'allowed_bytes_per_second': allowed, 'reserved_bytes_per_second': load,
                            'remaining_bytes_per_second': allowed - load})
    return {'schema': 'omc-network-contention-admission/1', 'status': 'OVER_CAPACITY' if violations else 'ADMITTED', 'demands': rows,
            'domains': domain_rows, 'violations': violations, 'learned_prediction': 'UNSUPPORTED'}
