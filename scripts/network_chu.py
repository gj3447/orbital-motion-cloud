#!/usr/bin/env python3
"""Build and query the OMC network CHU using CHU_OS v0.1 content and groups.

The artifact is local, immutable data. Native kernel admission, HSWM writes,
resource leases and placement execution remain with their respective owners.
"""
import argparse
import base64
import copy
import hashlib
import json
import math
from pathlib import Path
import re
import subprocess
import time

try:
    from .placement import Refused, atomic, load, require
except ImportError:
    from placement import Refused, atomic, load, require


SCHEMA = 'omc-network-chu/1'
COLLECTIONS = ('entities', 'registered_relations', 'observations', 'links', 'admission', 'non_additivity')
OPTIONAL_COLLECTIONS = ('transport_profiles', 'semantic_context')
USER_NETWORK_SOURCE = 'records/2026-10-17/network-metahumo-canon/user-verbatim.txt'
SEMANTIC_CONTEXT_NETWORK_UID = 'omc:network:personal'
SEMANTIC_CONTEXT_CLAIMS = {
    'omc:claim:2026-10-17:delltower-metahumo-role': 'USER_DECLARED_ROLE_BINDING',
    'omc:claim:2026-10-17:internal-network-dimension-walker': 'USER_DECLARED_NETWORK_CONTEXT',
}
REFERENCE_FILES = ('scripts/chu_model.py', 'spec/DATA_MODEL.md', 'spec/IDENTITY.md',
                   'spec/OPERATIONS.md', 'spec/PROJECTION.md', 'spec/ontology.ttl', 'spec/shapes.ttl')
BOUNDARIES = {'admission': 'NOT_SUBMITTED', 'runtime': 'NOT_READY',
              'hswm_read_set': 'NOT_CONNECTED', 'hswm_write_back': 'FORBIDDEN',
              'resource_allocation': 'OWNER_LEASE_REQUIRED'}
LIMIT = 2 * 1024**2


def encoded(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'),
                      ensure_ascii=False, allow_nan=False).encode()


def cid(raw):
    return 'urn:sha256:' + hashlib.sha256(raw).hexdigest()


def number(value):
    return type(value) in (int, float) and math.isfinite(value)


def semantic_source(source):
    """Read exactly the repository-owned immutable user source, never an alias."""
    require(isinstance(source, dict) and source.get('authority') == 'USER_PRIMARY' and
            source.get('path') == USER_NETWORK_SOURCE and
            isinstance(source.get('sha256'), str) and re.fullmatch('[a-f0-9]{64}', source['sha256']),
            'Pinned USER_PRIMARY network source required')
    relative = Path(source['path'])
    require(not relative.is_absolute() and '..' not in relative.parts, 'Unsafe network user source path')
    repository = Path(__file__).resolve().parents[1]
    path = repository / relative
    require(not any((repository / Path(*relative.parts[:index])).is_symlink() for index in range(1, len(relative.parts) + 1)) and
            path.is_file() and not path.is_symlink() and path.resolve().is_relative_to(repository.resolve()),
            'Network user source is missing or unsafe')
    raw = path.read_bytes()
    require(hashlib.sha256(raw).hexdigest() == source['sha256'], 'Network user source SHA-256 changed')
    try:
        text = raw.decode('utf-8')
    except UnicodeDecodeError as error:
        raise Refused('Network user source is not UTF-8') from error
    require(text.endswith('\n') and not text.endswith('\n\n') and '\r' not in text,
            'Network user source must use one terminal LF')
    return text[:-1]


def reference_pins(root):
    root = Path(root).resolve()
    files = {}
    for name in REFERENCE_FILES:
        path = root / name
        require(path.is_file() and not path.is_symlink(), 'Missing direct CHU_OS reference source: ' + name)
        files[name] = hashlib.sha256(path.read_bytes()).hexdigest()
    head = subprocess.run(['git', '-C', str(root), 'rev-parse', 'HEAD'],
                          capture_output=True, text=True, timeout=5, check=True).stdout.strip()
    return {'owner': 'CHU_OS', 'head': head, 'files': files}


def checked_input(data):
    require(data.get('schema') == 'omc-chu-network-input/1', 'Unknown network observation input')
    require(len(encoded(data)) <= LIMIT, 'Network observation input exceeds bound')
    for key in COLLECTIONS + tuple(k for k in OPTIONAL_COLLECTIONS if k in data):
        require(isinstance(data.get(key), dict if key == 'admission' else list), 'Missing network collection: ' + key)
        require(len(data[key]) <= 128, 'Network collection exceeds bound')
    entities = data['entities']
    require(all(isinstance(e, dict) and isinstance(e.get('uid'), str) and e['uid'] for e in entities), 'Entity UID required')
    by_uid = {e['uid']: e for e in entities}
    require(len(by_uid) == len(entities), 'Duplicate network entity UID')
    hosts = {uid for uid, e in by_uid.items() if e.get('kind') == 'Host'}
    require(0 < len(hosts) <= 16, 'Bounded registered host scope required')
    for e in entities:
        if 'host_uid' in e:
            require(e['host_uid'] in hosts, 'Device host is absent')
    relations = set()
    for row in data['registered_relations']:
        require(isinstance(row, dict) and isinstance(row.get('uid'), str) and row['uid'] and row['uid'] not in relations,
                'Registered relation UID missing/duplicated')
        relations.add(row['uid'])
        require(row.get('source_uid') in by_uid and row.get('target_uid') in by_uid,
                'Registered relation endpoint outside selected personal network')
    observed_hosts = set()
    for obs in data['observations']:
        require(isinstance(obs, dict), 'Invalid observation')
        if 'host_uid' in obs:
            require(obs['host_uid'] in hosts and obs['host_uid'] not in observed_hosts, 'Missing/duplicate observed host')
            observed_hosts.add(obs['host_uid'])
        else:
            require(obs.get('owner_host_uid') in hosts and obs.get('target_host_uid') in hosts, 'Unknown observation endpoints')
    require(set(data['admission']) == hosts, 'Explicit admission observation required for every registered host')
    for row in data['non_additivity']:
        require(isinstance(row, dict) and row.get('owner_host_uid') in hosts and row.get('target_host_uid') in hosts,
                'Unknown shared physical resource endpoints')
    for entry in data['admission'].values():
        require(isinstance(entry, dict) and all(entry.get(k) == 'UNKNOWN' for k in ('cpu', 'memory', 'gpu')),
                'CHU observation cannot grant owner allocation')
    for obs in data['observations']:
        if 'host_uid' in obs and 'admission' in obs:
            require(obs['admission'] == data['admission'][obs['host_uid']], 'Conflicting host admission observations')
    seen_links = set()
    for link in data['links']:
        require(isinstance(link, dict) and isinstance(link.get('uid'), str) and link['uid'] not in seen_links,
                'Unique directed link UID required')
        seen_links.add(link['uid'])
        require(link.get('from_host_uid') in hosts and link.get('to_host_uid') in hosts, 'Missing directed link endpoint')
        for key in ('bandwidth_bytes_per_second', 'latency_us'):
            value = link.get(key)
            require(value == 'UNKNOWN' or (number(value) and value >= (1 if key.startswith('bandwidth') else 0)),
                    'Unknown/invalid directed network metric: ' + key)
        if any(link[k] != 'UNKNOWN' for k in ('bandwidth_bytes_per_second', 'latency_us')):
            require(link.get('source') == 'REGISTERED_MEASUREMENT', 'Network performance needs a registered measurement')
    if 'transport_profiles' in data:
        try:
            from .network_transfer import validate_profile
        except ImportError:
            from network_transfer import validate_profile
        seen_profiles = set()
        for profile in data['transport_profiles']:
            validate_profile(profile)
            require(profile['uid'] not in seen_profiles, 'Duplicate transport profile UID')
            seen_profiles.add(profile['uid'])
            require(all(profile.get(key) in hosts for key in ('from_host_uid', 'to_host_uid', 'observer_host_uid')),
                    'Transport profile endpoint outside registered hosts')
    if 'semantic_context' in data:
        contexts = data['semantic_context']
        require(len(contexts) == 1, 'Exactly one semantic context is supported')
        context = contexts[0]
        require(isinstance(context, dict) and context.get('schema') == 'omc-network-semantic-context/1' and
                context.get('authority') == 'SECONDARY_AI',
                'Unknown network semantic context')
        source = context.get('user_source')
        user_excerpt = semantic_source(source)
        claims = context.get('claims')
        require(isinstance(claims, list) and len(claims) == len(SEMANTIC_CONTEXT_CLAIMS),
                'Semantic context claims required')
        claim_uids = set()
        claim_kinds = set()
        for claim in claims:
            require(isinstance(claim, dict) and isinstance(claim.get('uid'), str) and claim['uid'] and
                    claim['uid'] not in claim_uids and claim.get('authority') == 'SECONDARY_AI' and
                    claim.get('source_authority') == 'USER_PRIMARY' and claim.get('evidence') == source and
                    claim.get('user_excerpt') == user_excerpt and
                    SEMANTIC_CONTEXT_CLAIMS.get(claim['uid']) == claim.get('kind'),
                    'Attributed semantic claim required')
            claim_uids.add(claim['uid'])
            claim_kinds.add(claim['kind'])
            require(claim.get('measurement_status') == 'NOT_MEASURED',
                    'Semantic context cannot assert a network measurement')
            if claim.get('kind') == 'USER_DECLARED_ROLE_BINDING':
                require(claim.get('subject_alias') == 'delltower 10G 컴퓨터' and
                        claim.get('candidate_subject_uids') == ['host:delltower-precision-7960'] and
                        claim.get('identity_resolution') == 'LEGACY_ALIAS_MATCH_NOT_HARDWARE_IDENTITY_CONFIRMED' and
                        claim.get('asserted_value') == 'METAHUMO_ENABLED',
                        'Unsafe delltower identity/role binding')
            elif claim.get('kind') == 'USER_DECLARED_NETWORK_CONTEXT':
                require(claim.get('subject_uid') == 'omc:network:personal' and
                        claim.get('asserted_value') == 'DIMENSION_WALKER' and
                        claim.get('identity_resolution') == 'CONTEXT_LABEL_NOT_ENTITY_BINDING',
                        'Unsafe Dimension Walker network context binding')
            else:
                raise Refused('Unknown semantic context claim kind')
        require(claim_uids == set(SEMANTIC_CONTEXT_CLAIMS) and
                claim_kinds == set(SEMANTIC_CONTEXT_CLAIMS.values()), 'Incomplete/duplicate semantic context claims')
    return by_uid


def project(data, reference, network_uid='omc:network:personal'):
    """Create a deterministic native projection; payloads remain lossless bytes."""
    entities = checked_input(data)
    require(isinstance(network_uid, str) and 0 < len(network_uid) <= 256, 'Network logical UID required')
    require('semantic_context' not in data or network_uid == SEMANTIC_CONTEXT_NETWORK_UID,
            'Network semantic context belongs only to omc:network:personal')
    require(reference.get('owner') == 'CHU_OS' and set(reference.get('files', {})) == set(REFERENCE_FILES),
            'Explicit CHU_OS source pins required')
    require(all(isinstance(value, str) and re.fullmatch('[a-f0-9]{64}', value) for value in reference['files'].values()),
            'Invalid CHU_OS source SHA-256 pin')
    objects, edges = {}, {}

    def node(value):
        raw = encoded(value)
        name = cid(raw)
        objects[name] = {'cid': name, 'bytes_base64': base64.b64encode(raw).decode(), 'byte_length': str(len(raw))}
        return name

    def group(parent, members):
        if not members:
            return
        record = {'schema': 'chu-edge/v1', 'type': 'group',
                  'participants': [{'role': 'group', 'node': parent}] +
                                  [{'role': 'member', 'node': member} for member in members]}
        name = cid(encoded(record))
        edges[name] = {'cid': name, 'record': record}

    def associate(parent, members):
        occurrences = []
        for ordinal, (role, key, payload) in enumerate(members):
            occurrence = node({'schema': 'omc-network-incidence/1', 'parent': parent,
                               'ordinal': str(ordinal), 'semantic_role': role, 'key': key, 'payload': payload})
            group(occurrence, [payload])
            occurrences.append(occurrence)
        group(parent, occurrences)

    contract = node({'schema': 'omc-network-chu-reference/1', 'reference': reference})
    optional = [key for key in OPTIONAL_COLLECTIONS if key in data]
    collections = COLLECTIONS + tuple(optional)
    descriptor = {'schema': 'omc-network-chu-root/1', 'network_uid': network_uid, 'reference_cid': contract,
                  'input_cid': cid(encoded(data)), 'header': {k: v for k, v in data.items() if k not in collections}}
    # Omit the extension marker for old inputs: their native bytes/CIDs remain identical.
    if optional:
        descriptor['optional_collections'] = optional
    root = node(descriptor)
    handle = node({'schema': 'omc-network-handle/1', 'network_uid': network_uid})
    members = [('network_handle', network_uid, handle), ('reference_contract', 'CHU_OS:v0.1', contract)]
    refs = {}
    for key in collections:
        values = sorted(data[key].items()) if key == 'admission' else enumerate(data[key])
        for position, value in values:
            payload = node(value)
            refs[key, str(position)] = payload
            members.append((key, str(position), payload))
    associate(root, members)
    entity_refs = {row['uid']: refs['entities', str(i)] for i, row in enumerate(data['entities'])}
    for i, row in enumerate(data['entities']):
        if 'host_uid' in row:
            associate(refs['entities', str(i)], [('resident_host', row['host_uid'], entity_refs[row['host_uid']])])
    for i, row in enumerate(data['observations']):
        roles = [('observed_host', row['host_uid'])] if 'host_uid' in row else [
            ('physical_host', row['owner_host_uid']), ('contained_host', row['target_host_uid'])]
        associate(refs['observations', str(i)], [(role, uid, entity_refs[uid]) for role, uid in roles])
    for i, row in enumerate(data['registered_relations']):
        associate(refs['registered_relations', str(i)], [(role, row[key], entity_refs[row[key]]) for role, key in
                  (('registered_source', 'source_uid'), ('registered_target', 'target_uid'))])
    for i, row in enumerate(data['links']):
        associate(refs['links', str(i)], [(role, row[key], entity_refs[row[key]]) for role, key in
                                        (('source', 'from_host_uid'), ('target', 'to_host_uid'))])
    for i, row in enumerate(data.get('transport_profiles', [])):
        associate(refs['transport_profiles', str(i)], [(role, row[key], entity_refs[row[key]]) for role, key in
                  (('transfer_source', 'from_host_uid'), ('transfer_target', 'to_host_uid'),
                   ('transfer_observer', 'observer_host_uid'))])
    for uid in data['admission']:
        # Several hosts can share identical UNKNOWN admission bytes. Keep each
        # host occurrence distinct instead of collapsing its semantic role.
        associate(entity_refs[uid], [('admission', uid, refs['admission', uid])])
    for i, row in enumerate(data['non_additivity']):
        associate(refs['non_additivity', str(i)], [(role, row[key], entity_refs[row[key]]) for role, key in
                  (('physical_host', 'owner_host_uid'), ('contained_host', 'target_host_uid'))])
    state = {'schema': 'chu-state/v1', 'nodes': sorted(objects), 'edges': sorted(edges)}
    bundle = {'schema': SCHEMA, 'identity': {'network_uid': network_uid, 'root_cid': root,
                                           'snapshot_cid': cid(encoded(state))},
              'reference': copy.deepcopy(reference), 'boundaries': dict(BOUNDARIES),
              'objects': [objects[k] for k in sorted(objects)],
              'edges': [edges[k] for k in sorted(edges)], 'state': state}
    require(len(encoded(bundle)) <= LIMIT, 'Native network CHU exceeds bound')
    return bundle


def validate(bundle):
    """Read graph occurrences, reconstruct input, reject altered/missing meaning."""
    require(bundle.get('schema') == SCHEMA and bundle.get('boundaries') == BOUNDARIES, 'Network CHU boundary/schema changed')
    require(len(encoded(bundle)) <= LIMIT, 'Native network CHU exceeds bound')
    objects = {}
    for obj in bundle['objects']:
        raw = base64.b64decode(obj['bytes_base64'], validate=True)
        require(obj['cid'] == cid(raw) and obj['byte_length'] == str(len(raw)) and obj['cid'] not in objects,
                'Changed/duplicate CHU content bytes')
        objects[obj['cid']] = json.loads(raw)
    root_id = bundle['identity']['root_cid']
    root = objects[root_id]
    require(root.get('schema') == 'omc-network-chu-root/1', 'Wrong CHU root content')
    optional = root.get('optional_collections', [])
    require(isinstance(optional, list) and optional == [k for k in OPTIONAL_COLLECTIONS if k in optional],
            'Unknown/duplicate optional network collection')
    collections = COLLECTIONS + tuple(optional)
    groups = [e['record'] for e in bundle['edges'] if e['record']['participants'][0]['node'] == root_id]
    require(len(groups) == 1, 'Missing/ambiguous network root group')
    data = copy.deepcopy(root['header'])
    data.update({k: {} if k == 'admission' else [] for k in collections})
    occurrences = groups[0]['participants'][1:]
    for ordinal, part in enumerate(occurrences):
        entry = objects[part['node']]
        require(entry['schema'] == 'omc-network-incidence/1' and entry['parent'] == root_id and
                entry['ordinal'] == str(ordinal), 'Root occurrence order/context changed')
        role, key, payload = entry['semantic_role'], entry['key'], objects[entry['payload']]
        if ordinal == 0:
            require(role == 'network_handle' and payload == {'schema': 'omc-network-handle/1', 'network_uid': root['network_uid']},
                    'Network logical handle changed')
        elif ordinal == 1:
            require(role == 'reference_contract' and entry['payload'] == root['reference_cid'] and
                    payload == {'schema': 'omc-network-chu-reference/1', 'reference': bundle['reference']},
                    'CHU contract source binding changed')
        else:
            require(role in collections, 'Unknown network occurrence role')
            if role == 'admission':
                require(key not in data[role], 'Duplicate admission occurrence')
                data[role][key] = payload
            else:
                require(key == str(len(data[role])), 'Collection order changed')
                data[role].append(payload)
    require(cid(encoded(data)) == root['input_cid'], 'Projected network input changed')
    expected = project(data, bundle['reference'], root['network_uid'])
    require(expected == bundle, 'Native snapshot/roles/links differ from lossless network projection')
    return data


def freshness(row, now):
    stamp, ttl = row.get('observed_at_epoch'), row.get('ttl_seconds')
    if not number(stamp) or not number(ttl) or not 0 < ttl <= 300:
        return 'UNKNOWN_TIME'
    return 'FRESH' if 0 <= now - stamp <= ttl else 'STALE_OR_FUTURE'


def measured_links(data, now):
    hosts = {o['host_uid']: o for o in data['observations'] if 'host_uid' in o}
    links = []
    for row in data['links']:
        source, target = hosts.get(row['from_host_uid'], {}), hosts.get(row['to_host_uid'], {})
        if (row.get('source') != 'REGISTERED_MEASUREMENT' or freshness(row, now) != 'FRESH' or
                freshness(source, now) != 'FRESH' or freshness(target, now) != 'FRESH' or
                not source.get('boot_id') or source.get('boot_id') == 'UNKNOWN' or
                not target.get('boot_id') or target.get('boot_id') == 'UNKNOWN' or
                row.get('source_boot_id') != source['boot_id'] or row.get('target_boot_id') != target['boot_id'] or
                not number(row['bandwidth_bytes_per_second']) or not number(row['latency_us'])):
            continue
        links.append({key: row[key] for key in ('from_host_uid', 'to_host_uid', 'source_boot_id', 'target_boot_id',
                     'bandwidth_bytes_per_second', 'latency_us', 'observed_at_epoch', 'ttl_seconds', 'source')})
    return links


def transfer_profiles(data, now, host_uid=None, eligible_only=False):
    """SSH application evidence remains separate from physical network links."""
    try:
        from .network_transfer import profile_state
    except ImportError:
        from network_transfer import profile_state
    observations = {o['host_uid']: o for o in data['observations'] if 'host_uid' in o}
    boots = {uid: o['boot_id'] for uid, o in observations.items()
             if freshness(o, now) == 'FRESH' and o.get('boot_id') not in (None, '', 'UNKNOWN')}
    result = []
    for profile in data.get('transport_profiles', []):
        if host_uid is not None and profile['from_host_uid'] != host_uid:
            continue
        state = profile_state(profile, boots, now)
        if eligible_only:
            if state.get('status') == 'VERIFIED':
                result.append(copy.deepcopy(profile))
        else:
            result.append({'profile': copy.deepcopy(profile), 'state': state})
    return result


def rebalance_transfer_profiles(bundle, host_uid=None, now=None):
    data = validate(bundle)
    require(host_uid is None or any(e['uid'] == host_uid and e.get('kind') == 'Host' for e in data['entities']),
            'Unknown selected host')
    return transfer_profiles(data, time.time() if now is None else now, host_uid, eligible_only=True)


def rebalance_topology(bundle, now=None, host_uid=None):
    """Only fresh measured paths cross into existing rebalancer constraints."""
    data = validate(bundle)
    if host_uid is not None:
        require(any(e['uid'] == host_uid and e.get('kind') == 'Host' for e in data['entities']), 'Unknown selected host')
    now = time.time() if now is None else now
    links = measured_links(data, now)
    result = {'schema': 'omc-rebalance-topology/1',
            'network_chu': copy.deepcopy(bundle['identity']),
            'links': [row for row in links if host_uid is None or row['from_host_uid'] == host_uid]}
    if 'transport_profiles' in data:
        result['transfer_profiles'] = transfer_profiles(data, now, host_uid, eligible_only=True)
    return result


def query(bundle, now=None, host_uid=None):
    data = validate(bundle)
    now = time.time() if now is None else now
    hosts = {e['uid']: e for e in data['entities'] if e.get('kind') == 'Host'}
    require(host_uid is None or host_uid in hosts, 'Unknown selected host')
    observations = {o['host_uid']: o for o in data['observations'] if 'host_uid' in o}
    rows = []
    for uid in sorted(hosts):
        if host_uid is not None and uid != host_uid:
            continue
        obs = observations.get(uid, {})
        rows.append({'host_uid': uid, 'entity': hosts[uid], 'observation_state': freshness(obs, now) if obs else 'UNOBSERVED',
                     'observation': obs, 'admission': data['admission'].get(uid, {'cpu': 'UNKNOWN', 'memory': 'UNKNOWN', 'gpu': 'UNKNOWN'})})
    result = {'schema': 'omc-network-chu-query/1', 'identity': bundle['identity'], 'hosts': rows,
            'devices': [e for e in data['entities'] if e.get('kind') in ('GPU', 'Router', 'Interface') and
                        (host_uid is None or e.get('host_uid') == host_uid)],
            'access_routes': [e for e in data['entities'] if e.get('kind') == 'AccessRoute' and (host_uid is None or any(
                row['source_uid'] == e['uid'] and row['target_uid'] == host_uid for row in data['registered_relations']))],
            'links': [row for row in data['links'] if host_uid is None or host_uid in (row['from_host_uid'], row['to_host_uid'])],
            'registered_relations': [row for row in data['registered_relations'] if host_uid is None or
                                     host_uid in (row['source_uid'], row['target_uid'])],
            'eligible_measured_links': [row for row in measured_links(data, now) if host_uid is None or
                                        host_uid in (row['from_host_uid'], row['to_host_uid'])],
            'non_additivity': data['non_additivity'],
            'capacity_aggregation': 'FORBIDDEN_WITHOUT_OWNER_DISJOINT_RESOURCE_POOLS',
            'boundaries': dict(BOUNDARIES)}
    if 'transport_profiles' in data:
        result['transport_profiles'] = transfer_profiles(data, now, host_uid)
    if 'semantic_context' in data:
        result['semantic_context'] = copy.deepcopy(data['semantic_context'])
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    build = commands.add_parser('build', help='project a registered owner collection into immutable CHU bytes')
    for key in ('input', 'chu-root', 'out'):
        build.add_argument('--' + key, required=True)
    build.add_argument('--network-uid', default='omc:network:personal')
    for name in ('check', 'query', 'topology'):
        cmd = commands.add_parser(name)
        cmd.add_argument('--bundle', required=True)
        if name != 'check':
            cmd.add_argument('--host')
    args = parser.parse_args(argv)
    try:
        if args.command == 'build':
            bundle = project(load(args.input), reference_pins(args.chu_root), args.network_uid)
            validate(bundle)
            atomic(args.out, bundle)
            result = {'status': 'BUILT', **bundle['identity'], 'objects': len(bundle['objects']),
                      'edges': len(bundle['edges']), 'boundaries': BOUNDARIES}
        else:
            bundle = load(args.bundle)
            if args.command == 'check':
                data = validate(bundle)
                result = {'status': 'VALID', **bundle['identity'], 'entities': len(data['entities']),
                          'links': len(data['links']), 'boundaries': BOUNDARIES}
            elif args.command == 'query':
                result = query(bundle, host_uid=args.host)
            else:
                result = rebalance_topology(bundle, host_uid=args.host)
        print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    except (Refused, KeyError, TypeError, ValueError, OSError, IndexError, AttributeError) as error:
        parser.exit(2, 'network-chu: ' + str(error) + '\n')


if __name__ == '__main__':
    main()
