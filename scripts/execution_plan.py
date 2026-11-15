#!/usr/bin/env python3
"""Compare bounded K01 placements without executing, reserving or moving work."""
import argparse
import copy
from decimal import Decimal
import hashlib
import json
import math
import os
from pathlib import Path
import re
import stat
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from research.k01_workload_contract import workload as w
from scripts import execution_variants as v
from scripts.execution_contract import COST_COMPONENTS, MAX_INTEGER, Refused, require, canonical, digest

JSON_LIMIT = 1024 * 1024


def fields(value, expected, label):
    require(type(value) is dict and set(value) == set(expected.split()), label + ' fields')


def token(value):
    require(type(value) is str and w.TOKEN.fullmatch(value), 'invalid UID')


def sha(value):
    require(type(value) is str and re.fullmatch('[a-f0-9]{64}', value), 'invalid SHA-256')


def integer(value, label, minimum=0, maximum=MAX_INTEGER):
    require(type(value) is int and minimum <= value <= maximum, label + ' integer bounds')


def version(value):
    require(type(value) is list and len(value) == 3, 'three-part runtime version required')
    for part in value:
        integer(part, 'runtime version', maximum=99999)


def strings(value, label, *, nonempty=False):
    require(type(value) is list and len(value) <= 1024, label + ' list')
    require(not nonempty or value, label + ' must not be empty')
    require(all(type(x) is str and 0 < len(x) <= 128 for x in value), label + ' strings')
    require(len(value) == len(set(value)), label + ' duplicates')


def index(rows, key, label):
    require(type(rows) is list and 1 <= len(rows) <= 64, label + ' count must be 1..64')
    result = {}
    for row in rows:
        require(type(row) is dict, label + ' object required')
        uid = row.get(key)
        token(uid)
        require(uid not in result, label + ' duplicate UID')
        result[uid] = row
    return result


def settings(variant_uid, value):
    if variant_uid == 'scalar-exact-v1' or variant_uid in v.NATIVE_VARIANTS:
        fields(value, '', 'scalar settings')
    else:
        fields(value, 'chunk_size', 'chunked settings')
        integer(value['chunk_size'], 'chunk size', 1, w.MAX_ITEMS)


def registration(registry):
    fields(registry, 'schema hosts variants estimates minimum_improvement_fraction minimum_improvement_ms', 'registry')
    require(registry['schema'] == 'omc-fit-registry/1', 'registry schema')
    fraction = registry['minimum_improvement_fraction']
    require(type(fraction) in (int, float) and 0 <= fraction <= 1 and math.isfinite(fraction),
            'improvement fraction must be finite and within 0..1')
    integer(registry['minimum_improvement_ms'], 'minimum improvement')
    hosts = index(registry['hosts'], 'host_uid', 'hosts')
    variants = index(registry['variants'], 'variant_uid', 'variants')
    estimates = index(registry['estimates'], 'estimate_uid', 'estimates')
    for host in hosts.values():
        fields(host, 'host_uid boot_id capabilities_sha256 memory_reserve_bytes disk_reserve_bytes memory_limit_bytes disk_limit_bytes', 'host')
        token(host['boot_id'])
        sha(host['capabilities_sha256'])
        for key in ('memory_reserve_bytes', 'disk_reserve_bytes', 'memory_limit_bytes', 'disk_limit_bytes'):
            integer(host[key], key)
    artifact_info = {}
    for variant in variants.values():
        fields(variant, 'variant_uid artifact_sha256 definition_sha256 contract_uid contract_revision requirements memory_required_bytes disk_required_bytes', 'variant')
        uid = variant['variant_uid']
        require(uid in v.SUPPORTED_VARIANTS, 'unregistered K01 variant')
        try:
            artifact_info[uid] = v.describe(uid)
        except (OSError, ValueError) as error:
            raise Refused('variant artifact unavailable: ' + str(error)) from error
        require(variant['artifact_sha256'] == artifact_info[uid]['artifact_sha256'], 'K01 artifact changed')
        require(variant['definition_sha256'] == w.DEFINITION_SHA256 and
                variant['contract_uid'] == w.CONTRACT_UID and
                type(variant['contract_revision']) is int and variant['contract_revision'] == 1,
                'K01 definition/revision mismatch')
        integer(variant['memory_required_bytes'], 'required memory', 1)
        integer(variant['disk_required_bytes'], 'required disk')
        req = variant['requirements']
        fields(req, 'architectures system python_implementation python_min_version cpu_features', 'requirements')
        strings(req['architectures'], 'architectures', nonempty=True)
        strings(req['cpu_features'], 'CPU features')
        for key in ('system', 'python_implementation'):
            token(req[key])
        version(req['python_min_version'])
        require(tuple(req['python_min_version']) >= (3, 10, 0), 'planner requires Python 3.10 or later')
    for estimate in estimates.values():
        fields(estimate, 'estimate_uid semantic_sha256 host_uid variant_uid capabilities_sha256 settings cost_ms basis', 'estimate')
        token(estimate['host_uid'])
        token(estimate['variant_uid'])
        require(estimate['host_uid'] in hosts and estimate['variant_uid'] in variants, 'estimate endpoint missing')
        sha(estimate['semantic_sha256'])
        sha(estimate['capabilities_sha256'])
        require(estimate['capabilities_sha256'] == hosts[estimate['host_uid']]['capabilities_sha256'],
                'estimate hardware profile mismatch')
        if estimate['variant_uid'] in v.NATIVE_VARIANTS:
            require(estimate['capabilities_sha256'] == artifact_info[estimate['variant_uid']]['capabilities_sha256'],
                    'native build hardware profile mismatch')
        settings(estimate['variant_uid'], estimate['settings'])
        fields(estimate['cost_ms'], ' '.join(COST_COMPONENTS), 'duration estimate')
        for value in estimate['cost_ms'].values():
            integer(value, 'estimated milliseconds', maximum=604800000)
        require(type(estimate['basis']) is str and 0 < len(estimate['basis'].strip()) <= 1000,
                'estimate basis required (at most 1000 characters)')
    return hosts, variants, estimates


def observation_reasons(observation, host, requirements, variant, now):
    if observation is None:
        return ['MISSING_OBSERVATION']
    reasons = []
    try:
        fields(observation, 'schema host_uid boot_id observed_at_epoch ttl_seconds status errors capabilities capabilities_sha256 memory_available_bytes memory_basis outside_namespace_constraints disk_available_bytes disk_scope', 'observation')
        require(observation.get('schema') == 'omc-execution-observation/1', 'observation schema')
        require(observation['host_uid'] == host['host_uid'], 'observation host mismatch')
        require(observation.get('status') == 'OK' and observation.get('errors') == [], 'partial observation')
        epoch, ttl = observation.get('observed_at_epoch'), observation.get('ttl_seconds')
        require(type(epoch) in (int, float) and 0 <= epoch <= MAX_INTEGER and math.isfinite(epoch), 'observation timestamp')
        integer(ttl, 'observation TTL', 1, 90)
        if not 0 <= now - epoch <= ttl:
            reasons.append('STALE_OR_FUTURE_OBSERVATION')
        if observation.get('boot_id') != host['boot_id']:
            reasons.append('BOOT_CHANGED')
        caps = observation.get('capabilities')
        fields(caps, 'architecture system python_implementation python_version cpu_features execution_scope', 'capabilities')
        require(caps['execution_scope'] == 'OS_VISIBLE_ONLY', 'observation visibility scope')
        for key in ('architecture', 'system', 'python_implementation'):
            token(caps[key])
        version(caps['python_version'])
        if caps['cpu_features'] is not None:
            strings(caps['cpu_features'], 'observed CPU features')
        profile = digest(caps)
        if profile != observation.get('capabilities_sha256') or profile != host['capabilities_sha256']:
            reasons.append('CAPABILITIES_CHANGED')
        if caps['architecture'] not in requirements['architectures']:
            reasons.append('UNSUPPORTED_ARCHITECTURE')
        if (caps['system'] != requirements['system'] or
                caps['python_implementation'] != requirements['python_implementation'] or
                tuple(caps['python_version']) < tuple(requirements['python_min_version'])):
            reasons.append('UNSUPPORTED_RUNTIME')
        required_features = set(requirements['cpu_features'])
        if required_features and (caps['cpu_features'] is None or not required_features <= set(caps['cpu_features'])):
            reasons.append('MISSING_CPU_FEATURES')
        require(observation.get('memory_basis') == 'OS_VISIBLE_AND_VISIBLE_LIMITS_ONLY' and
                observation.get('outside_namespace_constraints') == 'UNKNOWN' and
                observation.get('disk_scope') == '/', 'resource observation scope')
        for resource in ('memory', 'disk'):
            available = observation.get(resource + '_available_bytes')
            needed = variant[resource + '_required_bytes']
            if available is None:
                reasons.append('MISSING_' + resource.upper() + '_CAPACITY')
                continue
            integer(available, resource + ' capacity')
            if needed > host[resource + '_limit_bytes']:
                reasons.append(resource.upper() + '_OWNER_LIMIT')
            if available < needed + host[resource + '_reserve_bytes']:
                reasons.append('INSUFFICIENT_' + resource.upper())
    except Refused:
        reasons.append('INVALID_OR_PARTIAL_OBSERVATION')
    return reasons


def plan(registry, request, observations, payload, *, now=None):
    """Pure comparison. Registrations are owner declarations, not authentication."""
    hosts, variants, estimates = registration(registry)
    fields(request, 'schema spec baseline_candidate_uid candidates', 'request')
    require(request['schema'] == 'omc-fit-request/1', 'request schema')
    try:
        w.validate_spec(request['spec'], payload)
    except w.ContractError as error:
        raise Refused(str(error)) from error
    semantic_sha256 = w.semantic_digest(request['spec'])
    proposed = index(request['candidates'], 'candidate_uid', 'candidates')
    token(request['baseline_candidate_uid'])
    require(request['baseline_candidate_uid'] in proposed, 'baseline must be a candidate')
    require(type(observations) is list and len(observations) <= 64, 'observation count')
    by_host = index(observations, 'host_uid', 'observations') if observations else {}
    require(set(by_host) <= set(hosts), 'observation for unregistered host')
    now = time.time() if now is None else now
    require(type(now) in (int, float) and 0 <= now <= MAX_INTEGER and math.isfinite(now), 'finite comparison time')
    # Pin even invalid observations; non-finite JSON must never enter a proposal.
    observation_pins = {key: digest(value) for key, value in sorted(by_host.items())}
    rows = []
    for uid, candidate in sorted(proposed.items()):
        fields(candidate, 'candidate_uid estimate_uid', 'candidate')
        require(type(candidate['estimate_uid']) is str and candidate['estimate_uid'] in estimates,
                'candidate estimate is not registered')
        estimate = estimates[candidate['estimate_uid']]
        host = hosts[estimate['host_uid']]
        variant = variants[estimate['variant_uid']]
        reasons = observation_reasons(by_host.get(host['host_uid']), host, variant['requirements'], variant, now)
        if estimate['semantic_sha256'] != semantic_sha256:
            reasons.append('WORKLOAD_MISMATCH')
        rows.append({'candidate_uid': uid, 'estimate_uid': candidate['estimate_uid'],
                     'host_uid': host['host_uid'], 'variant_uid': variant['variant_uid'],
                     'artifact_sha256': variant['artifact_sha256'], 'settings': copy.deepcopy(estimate['settings']),
                     'eligible': not reasons, 'rejection_reasons': reasons,
                     'cost_basis': 'OWNER_DECLARED_ESTIMATE', 'estimate_basis': estimate['basis'],
                     'estimated_cost_ms': dict(estimate['cost_ms']),
                     'estimated_total_ms': sum(estimate['cost_ms'].values())})
    baseline = next(row for row in rows if row['candidate_uid'] == request['baseline_candidate_uid'])
    selected, reason = None, 'BASELINE_INELIGIBLE'
    if baseline['eligible']:
        selected, reason = baseline, 'BASELINE_RETAINED'
        fraction = Decimal(str(registry['minimum_improvement_fraction']))
        alternatives = []
        for row in rows:
            gain = baseline['estimated_total_ms'] - row['estimated_total_ms']
            if (row['eligible'] and gain > 0 and gain >= registry['minimum_improvement_ms'] and
                    Decimal(gain) >= Decimal(baseline['estimated_total_ms']) * fraction):
                alternatives.append(row)
        if alternatives:
            selected = min(alternatives, key=lambda row: (row['estimated_total_ms'], row['candidate_uid']))
            reason = 'ESTIMATED_IMPROVEMENT'
    return {'schema': 'omc-fit-comparison-proposal/1', 'status': 'PROPOSED' if selected else 'BLOCKED',
            'execution_permitted': False, 'reservation_created': False, 'observed_performance': False,
            'visibility_scope': 'OS_VISIBLE_ONLY', 'outside_namespace_constraints': 'UNKNOWN',
            'compared_at_epoch': now, 'registry_sha256': digest(registry), 'request_sha256': digest(request),
            'observation_sha256': observation_pins,
            'planner_sha256': hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
            'workload_spec': copy.deepcopy(request['spec']), 'semantic_sha256': semantic_sha256,
            'input_sha256': request['spec']['input_sha256'], 'definition_sha256': w.DEFINITION_SHA256,
            'baseline_candidate_uid': baseline['candidate_uid'],
            'selected_candidate_uid': selected['candidate_uid'] if selected else None,
            'selection_reason': reason, 'candidates': rows}


def read_bytes(path, limit):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        before = os.fstat(fd)
        require(stat.S_ISREG(before.st_mode) and before.st_size <= limit, 'bounded regular input file required')
        with os.fdopen(fd, 'rb', closefd=False) as stream:
            raw = stream.read(limit + 1)
        after = os.fstat(fd)
        require(len(raw) <= limit and all(getattr(before, key) == getattr(after, key)
                for key in ('st_size', 'st_mtime_ns', 'st_ctime_ns')), 'input changed or exceeds limit')
        return raw
    finally:
        os.close(fd)


def read_json(path):
    def unique(pairs):
        result = {}
        for key, value in pairs:
            require(key not in result, 'duplicate JSON key')
            result[key] = value
        return result
    def nonfinite(value):
        raise Refused('non-finite JSON constant: ' + value)
    return json.loads(read_bytes(path, JSON_LIMIT), object_pairs_hook=unique, parse_constant=nonfinite)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='command', required=True)
    observe_parser = sub.add_parser('observe', help='read local OS-visible capabilities and capacity')
    observe_parser.add_argument('--host', required=True)
    compare_parser = sub.add_parser('compare', help='emit a proposal using registered duration estimates')
    compare_parser.add_argument('--registry', type=Path, required=True)
    compare_parser.add_argument('--request', type=Path, required=True)
    compare_parser.add_argument('--input', type=Path, required=True)
    compare_parser.add_argument('--observation', type=Path, action='append', default=[])
    args = parser.parse_args(argv)
    if args.command == 'observe':
        from scripts.execution_observation import observe
        result = observe(args.host)
        code = 0 if result['status'] == 'OK' else 2
    else:
        result = plan(read_json(args.registry), read_json(args.request),
                      [read_json(path) for path in args.observation],
                      read_bytes(args.input, 12 + 8 * w.MAX_ITEMS))
        code = 0 if result['status'] == 'PROPOSED' else 2
    print(canonical(result).decode('ascii'))
    return code


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except (ValueError, OSError, RecursionError) as error:
        print(json.dumps({'ok': False, 'error': str(error)}), file=sys.stderr)
        raise SystemExit(1)
