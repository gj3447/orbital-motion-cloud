#!/usr/bin/env python3
"""OMC resource-vector rebalancer: constrained placement and learned duration ranking.

Owner registrations describe movable workloads, not commands from an AI. This
module never changes canonical USL/HSWM state or starts/stops a service. Its
plans are consumed by rebalance_runtime, which must obtain real owner leases.
"""
import argparse
import copy
import hashlib
import itertools
import json
import math
from pathlib import Path
import time

try:
    from .resource_judgment import verdict
    from .placement import Refused, require, digest, load, atomic
    from . import rebalance_learning as learning
    from . import network_transfer
    from . import rebalance_memory as memory_learning
    from . import rebalance_network as network_model
    from . import rebalance_hswm as hswm_binding
    from . import rebalance_canonical as canonical_readset
    from . import rebalance_finalize as feedback_state
except ImportError:
    from resource_judgment import verdict
    from placement import Refused, require, digest, load, atomic
    import rebalance_learning as learning
    import network_transfer
    import rebalance_memory as memory_learning
    import rebalance_network as network_model
    import rebalance_hswm as hswm_binding
    import rebalance_canonical as canonical_readset
    import rebalance_finalize as feedback_state

MAX_ASSIGNMENTS = 4096
SLOT_FIELDS = {'host_uid', 'gpu_uuid', 'profile_uid'}


def implementation_digest():
    """Pin planner, prediction and shared invariant implementation bytes."""
    directory = Path(__file__).resolve().parent
    return digest({name: hashlib.sha256((directory / name).read_bytes()).hexdigest()
                   for name in ('rebalance.py', 'rebalance_learning.py', 'placement.py', 'network_transfer.py',
                                'rebalance_memory.py', 'rebalance_network.py', 'rebalance_hswm.py',
                                'rebalance_canonical.py', 'resource_judgment.py', '../programs/resource-verdicts.json')})


def number(value, name, minimum=0, maximum=10**18):
    require(type(value) in (int, float) and math.isfinite(value) and minimum <= value <= maximum,
            'Unknown/invalid ' + name)
    return value


def integer(value, name, minimum=0, maximum=2**63-1):
    require(type(value) is int and minimum <= value <= maximum, 'Unknown/invalid ' + name)
    return value


def unique(rows, field, name):
    require(isinstance(rows, list), name + ' must be a list')
    require(all(isinstance(r, dict) and isinstance(r.get(field), str) and r[field] for r in rows), name + ' ID required')
    result = {r[field]: r for r in rows}
    require(len(result) == len(rows), 'Duplicate ' + name)
    return result


def slot(profile):
    return {key: profile.get(key) for key in sorted(SLOT_FIELDS)}


def checked(registry, state, observations, now):
    require(type(registry) is dict, 'Registry must be an object')
    require(type(state) is dict, 'State must be an object')
    require(type(observations) is dict, 'Observations must be an object')
    require(registry.get('schema') == 'omc-rebalance-registry/1', 'Registry schema')
    require(state.get('schema') == 'omc-rebalance-state/1', 'State schema')
    integer(state['generation'], 'state generation')
    context = state['semantic_context']
    require(digest(context) == registry['semantic_context_digest'], 'USL/HSWM binding context changed')
    # This is an owner-validated export. We preserve all of it, including order,
    # exceptions, revisions and locators; no RDF projection becomes a writer.
    graph = context['usl_graph']
    require(graph.get('schema') == 'usl-resource-graph/v1', 'Native USL resource graph required')
    resources = unique(graph['resources'], 'id', 'graph resource')
    require('hswm_read_set' in context, 'Explicit HSWM read-set required (may be owner-empty)')
    try:
        memory_learning.validate_history(registry.get('memory_history', memory_learning.empty_history()))
    except memory_learning.Refused as error:
        raise Refused(str(error)) from error
    if 'network_contention' in registry:
        network_model.validate_model(registry['network_contention'], observations, now)
    if 'hswm_binding' in registry or 'hswm_checkout' in registry:
        require('hswm_binding' in registry and 'hswm_checkout' in registry, 'Incomplete HSWM binding registration')
        hswm_binding.validate_binding(registry['hswm_binding'], context, registry['hswm_checkout'])
    hosts = unique(registry['hosts'], 'uid', 'host')
    works = unique(registry['workloads'], 'uid', 'workload')
    require(0 < len(hosts) <= 16 and 0 < len(works) <= 8, 'Bounded cluster/workload scope exceeded')
    require(set(state['placements']) == set(works), 'Incomplete current placement')
    if any('placement_authority' in host for host in hosts.values()):
        require(all(isinstance(host.get('placement_authority'), str) and host['placement_authority']
                    for host in hosts.values()), 'Placement authority must cover every host')
    for host_id, host in hosts.items():
        require(host_id in observations, 'Missing host observation ' + host_id)
        obs = observations[host_id]
        require(obs.get('schema') == 'omc-rebalance-observation/1' and obs['host_uid'] == host_id,
                'Wrong observation host/schema')
        require(obs.get('status') in ('OBSERVED', 'OK', 'PARTIAL'), 'Unknown observation status')
        require(obs['boot_id'] == host['boot_id'] and bool(obs['boot_id']), 'Host boot identity changed')
        age = now - number(obs['observed_at_epoch'], 'host observation time')
        ttl = number(obs['ttl_seconds'], 'host TTL', 1, 300)
        require(0 <= age <= ttl, 'Stale/future host observation')
        for key in ('cpu_reserve_millicores', 'memory_reserve_bytes', 'gpu_reserve_bytes'):
            integer(host[key], key)
        require(host['memory_topology'] in ('DISCRETE', 'UMA'), 'Unregistered memory topology')
        unique(host.get('gpus', []), 'uuid', 'registered GPU')
    disk_pools = registry.get('disk_pools', {})
    require(isinstance(disk_pools, dict) and len(disk_pools) <= 64 and
            all(isinstance(uid, str) and uid and isinstance(owner, str) and owner in hosts
                for uid, owner in disk_pools.items()), 'Invalid disk pool observer registration')
    for uid, work in works.items():
        require(isinstance(work['revision'], str) and bool(work['revision']), 'Workload revision required')
        require(isinstance(work['resource_ids'], list) and bool(work['resource_ids']) and
                set(work['resource_ids']) <= set(resources), 'Workload lost graph resource identity')
        for key in ('cpu_millicores', 'memory_bytes', 'gpu_memory_bytes', 'transfer_bytes'):
            integer(work[key], key)
        disk_growth = integer(work.get('disk_growth_bytes', 0), 'disk growth bytes')
        require(not registry['policy'].get('require_disk_growth') or 'disk_growth_bytes' in work,
                'Explicit disk growth bound required')
        integer(work['calls_per_window'], 'calls per window', 1, 10**6)
        profiles = unique(work['profiles'], 'profile_uid', 'profile')
        require(0 < len(profiles) <= 8, 'Profile limit')
        for profile in profiles.values():
            require(profile['host_uid'] in hosts, 'Unregistered profile host')
            if disk_growth or 'disk_pool_uid' in profile:
                require(isinstance(profile.get('disk_pool_uid'), str) and
                        profile['disk_pool_uid'] in disk_pools, 'Unregistered profile disk pool')
            require(isinstance(profile.get('gpu_uuid'), (str, type(None))), 'GPU UUID required, not index')
            if profile.get('gpu_uuid'):
                registered = next((g for g in hosts[profile['host_uid']].get('gpus', []) if g['uuid'] == profile['gpu_uuid']), None)
                require(registered is not None, 'Unregistered profile GPU UUID')
                require(set(work.get('gpu_features', [])) <= set(registered.get('features', [])), 'GPU backend incompatible')
            number(profile['service_time_ms'], 'profile service time', 0.001, 10**9)
            number(profile['queue_ms'], 'profile queue time', 0, 10**9)
            number(profile['warmup_ms'], 'profile warmup time', 0, 10**9)
            require(isinstance(profile.get('features', []), list), 'Profile features must be a list')
        require(any(slot(p) == state['placements'][uid] for p in profiles.values()), 'Current profile unregistered')
    policy = registry['policy']
    for key in ('require_memory_learning', 'require_network_contention', 'require_hswm_binding', 'require_canonical_readset', 'require_disk_growth'):
        require(type(policy.get(key, False)) is bool, 'Invalid policy ' + key)
    require(not policy.get('require_hswm_binding') or 'hswm_binding' in registry, 'HSWM owner workspace binding required')
    canonical_keys = {'canonical_readset_registration', 'canonical_readset_binding'}
    present_canonical = canonical_keys & set(registry)
    require(not present_canonical or present_canonical == canonical_keys, 'Incomplete canonical read-set registration')
    require(not policy.get('require_canonical_readset') or present_canonical == canonical_keys,
            'Canonical owner read-set required')
    if policy.get('require_canonical_readset'):
        canonical_readset.require_pinned_registration(registry['canonical_readset_registration'])
    if present_canonical:
        canonical_readset.validate_binding(registry['canonical_readset_binding'],
                                           registry['canonical_readset_registration'], context)
    number(policy['window_seconds'], 'decision window', 1, 86400)
    number(policy['min_gain_ms'], 'minimum gain', 0)
    number(policy['min_gain_fraction'], 'minimum relative gain', 0, 1)
    number(policy['cooldown_seconds'], 'cooldown', 0, 86400)
    number(policy['max_network_fraction'], 'network headroom fraction', 0.01, 1)
    integer(policy['max_moves'], 'max moves', 1, 8)
    integer(policy['max_transfer_bytes'], 'transfer budget', 0, 64*1024**3)
    require(len(registry.get('communications', [])) <= 32, 'Communication edge budget')
    for edge in registry.get('communications', []):
        require(edge['source'] in works and edge['target'] in works, 'Missing communication endpoint')
        integer(edge['bytes_per_call'], 'communication bytes')
        integer(edge['messages_per_call'], 'communication messages')
        integer(edge['calls_per_window'], 'communication calls', 1, 10**6)
        number(edge['max_latency_us'], 'communication latency limit', 0)
    return hosts, works


def measured_link(observations, source, target, now):
    # Only the source host supplies a directed measurement. Never infer reverse
    # performance, revive a static measurement, or equate NVLink topology to B/s.
    topology = observations[source['host_uid']].get('topology', {})
    require(topology.get('coverage') == 'REGISTERED_DIRECTED_LINKS_ONLY', 'Unregistered topology coverage')
    links = topology.get('links', [])
    device_path = source['host_uid'] == target['host_uid']
    matches = [link for link in links if link['from_host_uid'] == source['host_uid'] and
               link['to_host_uid'] == target['host_uid'] and
               (not device_path or (link.get('from_device_uuid') == source['gpu_uuid'] and
                                    link.get('to_device_uuid') == target['gpu_uuid']))]
    require(len(matches) == 1, 'Unknown/ambiguous directed network/device path')
    link = matches[0]
    require(link['source'] == 'REGISTERED_MEASUREMENT', 'Unmeasured link')
    require(link['source_boot_id'] == observations[source['host_uid']]['boot_id'] and
            link['target_boot_id'] == observations[target['host_uid']]['boot_id'], 'Stale link boot identity')
    require(0 <= now - number(link['observed_at_epoch'], 'link timestamp') <=
            number(link['ttl_seconds'], 'link TTL', 1, 300), 'Stale/future network measurement')
    number(link['bandwidth_bytes_per_second'], 'effective bandwidth', 1)
    number(link['latency_us'], 'round-trip latency', 0)
    return link


def profile_key(registry, work, profile):
    return digest({'workload': work['uid'], 'revision': work['revision'], 'profile': profile,
                   'host': next(h for h in registry['hosts'] if h['uid'] == profile['host_uid'])})


def prediction(registry, work, profile, observation, history):
    cpu = observation['cpu']
    require(cpu.get('status', 'OBSERVED') not in ('UNKNOWN', 'UNKNOWN_CAPACITY', 'UNAVAILABLE'), 'Unknown CPU observation status')
    require(observation['memory'].get('status', 'OBSERVED') not in ('UNKNOWN', 'UNKNOWN_AVAILABLE', 'UNAVAILABLE'),
            'Unknown memory observation status')
    capacity = number(cpu['capacity_millicores'], 'CPU capacity', 1)
    available = number(cpu['available_millicores'], 'available CPU', 0, capacity)
    mem = number(observation['memory']['available_bytes'], 'available memory', 0)
    gpu_fraction = 0.0
    if profile['gpu_uuid']:
        gpu = next((g for g in observation['gpus'] if g['uuid'] == profile['gpu_uuid']), None)
        require(gpu is not None, 'GPU UUID not observed')
        gpu_capacity = number(gpu['capacity_bytes'], 'GPU capacity', 1)
        gpu_fraction = min(1.0, work['gpu_memory_bytes'] / gpu_capacity)
    features = [1.0, float(1-available/capacity), float(min(1, work['memory_bytes']/max(1, mem))), float(gpu_fraction)]
    key = profile_key(registry, work, profile)
    try:
        value = learning.predict(key, profile['service_time_ms'], features, history)
    except learning.Refused as error:
        raise Refused(str(error)) from error
    return {**value, 'features': features, 'profile_key': key, 'base_ms': profile['service_time_ms']}


def memory_requirement(registry, work, profile):
    """Raise owner minima only using peaks for this exact runtime and pool.

    A shared-memory peak already measures the combined physical pool. It is
    debited once from host memory and checked against the owner's GPU limit as
    a separate constraint; these two limits are never added as capacities.
    """
    host = next(h for h in registry['hosts'] if h['uid'] == profile['host_uid'])
    shared = host['memory_topology'] == 'UMA'
    host_min = work['memory_bytes'] + (work['gpu_memory_bytes'] if shared else 0)
    result = {'host_memory_bytes': host_min, 'gpu_memory_bytes': work['gpu_memory_bytes'],
              'status': 'OWNER_PRIOR_UNCONFIGURED', 'domains': []}
    configured = ('runtime_identity' in profile, 'memory_source_pins' in profile)
    require(all(configured) or not any(configured), 'Incomplete memory runtime/source registration')
    if not all(configured):
        return result, []
    pins = profile['memory_source_pins']
    require(isinstance(pins, dict) and 1 <= len(pins) <= 14 and
            not {'omc.profile', 'omc.workload'} & set(pins), 'Invalid memory source pins/reserved keys')
    pins = {**copy.deepcopy(pins), 'omc.profile': digest(profile),
            'omc.workload': digest({key: value for key, value in work.items() if key != 'profiles'})}
    identity = {'workload_uid': work['uid'], 'workload_revision': work['revision'],
                'profile_uid': profile['profile_uid'], 'runtime_identity': profile['runtime_identity'],
                'hardware_identity': digest(host), 'semantic_context_digest': registry['semantic_context_digest'],
                'source_pins': pins}
    specifications = [(host['uid'] + (':shared-memory' if shared else ':ram'),
                       'UMA_SHARED' if shared else 'RAM', host_min)]
    if profile['gpu_uuid'] and not shared:
        specifications.append((host['uid'] + ':' + profile['gpu_uuid'] + ':vram', 'VRAM', work['gpu_memory_bytes']))
    estimates = []
    for uid, kind, minimum in specifications:
        domain = {'uid': uid, 'kind': kind}
        try:
            estimate = memory_learning.estimate(registry.get('memory_history', memory_learning.empty_history()),
                                                identity, domain, minimum)
        except memory_learning.Refused as error:
            raise Refused(str(error)) from error
        result['domains'].append({'identity': copy.deepcopy(identity), 'domain': domain, 'owner_minimum_bytes': minimum})
        estimates.append({'domain': domain, **estimate})
        if kind in ('RAM', 'UMA_SHARED'):
            result['host_memory_bytes'] = estimate['required_bytes']
        if kind == 'VRAM' or (kind == 'UMA_SHARED' and profile['gpu_uuid']):
            result['gpu_memory_bytes'] = estimate['required_bytes']
    result['status'] = 'CONFIGURED'
    return result, estimates


def disk_admission(registry, works, profiles, observations, now, baseline):
    """Charge future writes once per physical pool, including writers staying in place."""
    demand, requirements = {}, {}
    for uid, work in works.items():
        growth = work.get('disk_growth_bytes', 0)
        if growth:
            pool = profiles[uid]['disk_pool_uid']
            requirements[uid] = {'pool_uid': pool, 'growth_bytes': growth}
            demand[pool] = demand.get(pool, 0) + growth
    pools, violations, expiries = {}, [], []
    for pool, growth in demand.items():
        owner = registry['disk_pools'][pool]
        samples = observations[owner].get('disk_pools', {})
        sample = samples.get(pool) if isinstance(samples, dict) else None
        require(isinstance(sample, dict) and sample.get('pool_uid') == pool and
                sample.get('allocation_state') == 'OWNER_SCHEDULABLE', 'Owner disk budget unavailable')
        at = number(sample.get('observed_at_epoch'), 'disk observation time')
        ttl = number(sample.get('ttl_seconds'), 'disk TTL', 1, 300)
        require(0 <= now - at < ttl, 'Disk pool observation expired')
        room = integer(sample.get('available_growth_bytes'), 'available disk growth bytes')
        expiries.append(at + ttl)
        pools[pool] = {'requested_bytes': growth, 'available_growth_bytes': room,
                       'remaining_bytes': room - growth}
        if growth > room:
            reason = 'Disk pool growth exceeds owner headroom'
            require(baseline, reason)
            violations.append({'reason': reason, 'pool_uid': pool, 'requested_bytes': growth})
    return {'requirements': requirements, 'pools': pools,
            'expires_at_epoch': min(expiries, default=None), 'violations': violations}


def validate_assignment(registry, state, observations, placements, history=None, now=None, _baseline=False, _checked_inputs=None):
    now = time.time() if now is None else now
    history = learning.empty_history() if history is None else history
    # make_plan reuses one checked immutable input snapshot across enumeration.
    # Direct callers (including runtime admission) always check independently.
    hosts, works = checked(registry, state, observations, now) if _checked_inputs is None else _checked_inputs
    require(set(placements) == set(works), 'AI proposal must assign exactly registered workloads')
    debits = {host: {'cpu_millicores': 0, 'memory_bytes': 0, 'gpus': {}, 'numa': {}} for host in hosts}
    profiles, predictions, moves = {}, {}, []
    memory_predictions, memory_estimates = {}, {}
    compute_ms = migration_ms = warmup_ms = communication_ms = 0.0
    transfer_bytes, link_load = 0, {}
    policy_violations = []
    contention = registry.get('network_contention')
    contention_view = network_model.validate_model(contention, observations, now) if contention is not None else None
    demands, link_expiries = [], []

    def charge_link(link, byte_count, migration=False):
        link_expiries.append(link['observed_at_epoch'] + link['ttl_seconds'])
        bandwidth = link['bandwidth_bytes_per_second']
        if contention is not None:
            resolved = network_model.resolve_link(contention, link)
            # A shared upstream link can be narrower than either endpoint NIC.
            # Cost uses the narrowest registered residual path capacity; joint
            # traffic is still charged to every domain by admit() below.
            bandwidth = min(domain['available_bytes_per_second'] for domain in contention_view['domains'].values()
                            if resolved['link_uid'] in domain['member_link_uids'])
            demands.append({'link_uid': resolved['link_uid'],
                            'migration_bytes': byte_count if migration else 0,
                            'sustained_bytes_per_second': 0 if migration else byte_count / registry['policy']['window_seconds']})
        else:
            require(not registry['policy'].get('require_network_contention'), 'Network contention registration required')
        require(not byte_count or bandwidth > 0, 'Network background consumes all available capacity')
        key = (link['from_host_uid'], link['to_host_uid'], link.get('from_device_uuid'), link.get('to_device_uuid'))
        link_load[key] = link_load.get(key, 0) + byte_count
        capacity = bandwidth * registry['policy']['window_seconds'] * registry['policy']['max_network_fraction']
        if link_load[key] > capacity:
            require(_baseline, 'Network window capacity exhausted')
            policy_violations.append({'reason': 'Network window capacity exhausted', 'source': key[0], 'target': key[1]})
        return byte_count / bandwidth * 1000 if byte_count else 0

    for uid, work in works.items():
        selected = placements[uid]
        require(isinstance(selected, dict) and set(selected) == SLOT_FIELDS, 'AI may select only registered slot IDs')
        matches = [p for p in work['profiles'] if slot(p) == selected]
        require(len(matches) == 1, 'Unregistered workload placement')
        profile = profiles[uid] = matches[0]
        require(set(work.get('required_features', [])) <= set(profile.get('features', [])), 'Incompatible CPU/GPU/runtime features')
        require(not work['gpu_memory_bytes'] or bool(selected['gpu_uuid']), 'GPU workload cannot lose GPU binding')
        host, obs = hosts[selected['host_uid']], observations[selected['host_uid']]
        moved = selected != state['placements'][uid]
        memory, estimates = memory_requirement(registry, work, profile)
        memory_predictions[uid], memory_estimates[uid] = memory, estimates
        admissible = all(e['admissible'] for e in estimates)
        learned = bool(estimates) and all(e['method'] == 'EXACT_IDENTITY_VERIFIED_PEAK_MAX' for e in estimates)
        if not admissible or (registry['policy'].get('require_memory_learning') and not learned):
            require(_baseline, 'Memory peak evidence incomplete for ' + uid)
            policy_violations.append({'reason': 'Memory peak evidence incomplete', 'workload_uid': uid})
        if moved:
            source_host = hosts[state['placements'][uid]['host_uid']]
            require(source_host.get('placement_authority') == host.get('placement_authority'),
                    'Placement authority boundary')
            admission = obs.get('admission', {})
            require(admission.get('cpu') == 'OWNER_SCHEDULABLE' and admission.get('memory') == 'OWNER_SCHEDULABLE',
                    'Owner schedulable resource budget unavailable; instantaneous usage is ranking only')
            require(work.get('migration_mode') in ('OWNER_CHECKPOINT', 'REPLICABLE', 'RESTARTABLE'), 'Owner has no safe migration mode')
            require(not work.get('pinned', False), 'Pinned workload')
            require(now - number(state.get('last_moved_at', {}).get(uid, 0), 'last move') >= registry['policy']['cooldown_seconds'],
                    'Workload cooldown')
            if 'numa_node' in work:
                require(profile.get('numa_node') == work['numa_node'], 'NUMA affinity mismatch')
                numa = next((n for n in obs.get('numa', []) if n['node'] == work['numa_node']), None)
                require(numa is not None, 'Unknown NUMA capacity')
                numa_debit = debits[selected['host_uid']]['numa'].setdefault(str(work['numa_node']), {'memory_bytes': 0, 'cpu_millicores': 0})
                numa_debit['memory_bytes'] += memory['host_memory_bytes']
                numa_debit['cpu_millicores'] += work['cpu_millicores']
                if selected['gpu_uuid']:
                    gpu_registration = next((g for g in host.get('gpus', []) if g['uuid'] == selected['gpu_uuid']), {})
                    require(gpu_registration.get('numa_node') == work['numa_node'], 'Unknown/incompatible GPU NUMA association')
                require(number(numa['available_bytes'], 'NUMA memory') >= numa_debit['memory_bytes'] and
                        number(numa['available_millicores'], 'NUMA CPU') >= numa_debit['cpu_millicores'], 'NUMA capacity exhausted')
            debit = debits[selected['host_uid']]
            debit['cpu_millicores'] += work['cpu_millicores']
            # Never credit released source resources before destination is healthy.
            # UMA host and GPU allocations debit the same physical pool once.
            debit['memory_bytes'] += memory['host_memory_bytes']
            if selected['gpu_uuid']:
                registered = next((g for g in host.get('gpus', []) if g['uuid'] == selected['gpu_uuid']), None)
                gpu = next((g for g in obs.get('gpus', []) if g['uuid'] == selected['gpu_uuid']), None)
                require(registered is not None and gpu is not None, 'Unregistered/missing GPU UUID')
                require(gpu.get('allocation_state') == 'OWNER_ALLOCATABLE', 'GPU telemetry does not grant allocation')
                require(set(work.get('gpu_features', [])) <= set(registered.get('features', [])), 'GPU backend incompatible')
                amount = debit['gpus'].get(selected['gpu_uuid'], 0) + memory['gpu_memory_bytes']
                debit['gpus'][selected['gpu_uuid']] = amount
                require(amount + host['gpu_reserve_bytes'] <= number(gpu['available_bytes'], 'GPU free bytes'), 'GPU capacity exhausted')
            require(debit['cpu_millicores'] + host['cpu_reserve_millicores'] <= number(obs['cpu']['available_millicores'], 'available CPU'), 'CPU capacity exhausted')
            require(debit['memory_bytes'] + host['memory_reserve_bytes'] <= number(obs['memory']['available_bytes'], 'available memory'), 'Memory capacity exhausted')
            transfer_bytes += work['transfer_bytes']
            source = state['placements'][uid]
            if work['transfer_bytes'] and (source['host_uid'] != selected['host_uid'] or source['gpu_uuid'] != selected['gpu_uuid']):
                link = measured_link(observations, source, selected, now)
                migration_ms += charge_link(link, work['transfer_bytes'], migration=True) + link['latency_us']/1000
            warmup_ms += profile['warmup_ms']
            moves.append({'workload_uid': uid, 'source': copy.deepcopy(source), 'target': copy.deepcopy(selected)})
        pred = predictions[uid] = prediction(registry, work, profile, obs, history)
        compute_ms += work['calls_per_window'] * (pred['conservative_ms'] + profile['queue_ms'])
    require(len(moves) <= registry['policy']['max_moves'], 'Move disruption budget')
    require(transfer_bytes <= registry['policy']['max_transfer_bytes'], 'Transfer budget')
    projected = {}
    for host_id, host in hosts.items():
        obs = observations[host_id]
        admission = obs.get('admission', {})
        if admission.get('cpu') == 'OWNER_SCHEDULABLE' and admission.get('memory') == 'OWNER_SCHEDULABLE':
            projected[host_id] = {
                'cpu_millicores': number(obs['cpu']['available_millicores'], 'owner CPU budget') - debits[host_id]['cpu_millicores'],
                'memory_bytes': number(obs['memory']['available_bytes'], 'owner memory budget') - debits[host_id]['memory_bytes'],
                'gpus': {g['uuid']: number(g['available_bytes'], 'owner GPU budget') - debits[host_id]['gpus'].get(g['uuid'], 0)
                         for g in obs.get('gpus', []) if g.get('allocation_state') == 'OWNER_ALLOCATABLE'}}
    for move in moves:
        uid, source = move['workload_uid'], move['source']
        allocation = observations[source['host_uid']].get('allocations', {}).get(uid)
        if allocation is None or source['host_uid'] not in projected:
            continue
        work = works[uid]
        require(allocation.get('revision') == work['revision'] and allocation.get('placement') == source,
                'Stale owner allocation revision/placement')
        for key in ('cpu_millicores', 'memory_bytes', 'gpu_memory_bytes'):
            integer(allocation[key], 'releasable ' + key, 0, work[key])
        free = projected[source['host_uid']]
        free['cpu_millicores'] += allocation['cpu_millicores']
        free['memory_bytes'] += allocation['memory_bytes'] + (allocation['gpu_memory_bytes'] if hosts[source['host_uid']]['memory_topology'] == 'UMA' else 0)
        if source['gpu_uuid'] in free['gpus']:
            free['gpus'][source['gpu_uuid']] += allocation['gpu_memory_bytes']
    for host_id, free in projected.items():
        host = hosts[host_id]
        limits = [('CPU reserve pressure', free['cpu_millicores'], host['cpu_reserve_millicores']),
                  ('Memory reserve pressure', free['memory_bytes'], host['memory_reserve_bytes'])]
        limits.extend(('GPU reserve pressure', available, host['gpu_reserve_bytes']) for available in free['gpus'].values())
        for reason, available, reserve in limits:
            if available < reserve:
                require(_baseline, reason)
                policy_violations.append({'reason': reason, 'host_uid': host_id})
    for edge in registry.get('communications', []):
        source, target = placements[edge['source']], placements[edge['target']]
        if source['host_uid'] == target['host_uid'] and source['gpu_uuid'] == target['gpu_uuid'] and edge.get('local_cost_in_profile') is True:
            continue
        link = measured_link(observations, source, target, now)
        if link['latency_us'] > edge['max_latency_us']:
            require(_baseline, 'Communication latency limit')
            policy_violations.append({'reason': 'Communication latency limit', 'source': edge['source'], 'target': edge['target']})
        communication_ms += charge_link(link, edge['bytes_per_call'] * edge['calls_per_window'])
        communication_ms += edge['messages_per_call'] * edge['calls_per_window'] * link['latency_us']/1000
    network_admission = {'status': 'UNMODELED_SHARED_CONTENTION', 'demands': [], 'domains': []}
    if contention is not None:
        network_admission = network_model.admit(contention, observations, demands, registry['policy']['window_seconds'],
                                               registry['policy']['max_network_fraction'], now, allow_overcommit=_baseline)
        policy_violations.extend(network_admission['violations'])
        link_expiries.extend(row['observed_at_epoch'] + row['ttl_seconds']
                             for row in contention['links'] + contention.get('bottleneck_domains', []))
    elif not link_expiries:
        network_admission['status'] = 'NO_NETWORK_DEMAND'
    disk = disk_admission(registry, works, profiles, observations, now, _baseline)
    policy_violations.extend(disk['violations'])
    parts = {'compute_and_queue_ms': compute_ms, 'migration_ms': migration_ms,
             'warmup_ms': warmup_ms, 'communication_ms': communication_ms}
    require(all(math.isfinite(v) for v in parts.values()), 'Nonfinite objective')
    return {'objective_ms': sum(parts.values()), 'components': parts, 'moves': moves,
            **({'disk': disk} if disk['requirements'] else {}),
            'debits': debits, 'transfer_bytes': transfer_bytes, 'predictions': predictions,
            'memory_predictions': memory_predictions, 'memory_estimates': memory_estimates,
            'memory_scope': 'DESTINATION_STAGING_REQUIREMENTS; RESIDENT_ALLOCATIONS_NOT_REESTIMATED',
            'network_admission': network_admission, 'link_expires_at_epoch': min(link_expiries) if link_expiries else None,
            'projected_headroom': projected,
            'policy_violations': policy_violations,
            'objective_basis': 'SUM_OF_REGISTERED_CALL_COSTS_OVER_FIXED_WINDOW; NOT_MAKESPAN_OR_GLOBAL_OPTIMUM'}


def _transport_unknown(work, profile, source, ref, reason):
    """Make an informational row without turning missing evidence into a gate."""
    return {
        'workload_uid': work.get('uid'), 'profile_uid': profile.get('profile_uid'),
        'from_host_uid': source.get('host_uid'), 'to_host_uid': profile.get('host_uid'),
        'payload_bytes': work.get('transfer_bytes'),
        'transfer_profile_ref': copy.deepcopy(ref),
        'status': 'UNKNOWN', 'reason': str(reason),
    }


def transport_evidence(registry, state, observations, now=None):
    """Return exact-operation SSH evidence as planner diagnostics only.

    This deliberately evaluates registered prospective transfers independently
    of placement enumeration.  Its result is neither an admission decision nor
    an objective component: only ``measured_link`` supplies the existing
    capacity and latency hard-gate inputs.
    """
    now = time.time() if now is None else now
    rows = []
    boot_reasons = {}

    def current_boot(host_uid):
        """Use a boot ID only while the endpoint observation itself is fresh."""
        observation = observations.get(host_uid)
        if not isinstance(observation, dict):
            return None
        try:
            boot = observation.get('boot_id')
            require(isinstance(boot, str) and bool(boot), 'Missing endpoint boot identity')
            age = now - number(observation.get('observed_at_epoch'), 'endpoint observation time')
            ttl = number(observation.get('ttl_seconds'), 'endpoint observation TTL', 1, 300)
            require(0 <= age <= ttl, 'Endpoint observation is stale/future')
            return boot
        except Refused:
            boot_reasons[host_uid] = 'Missing or stale endpoint observation'
            return None

    boots = {host_uid: current_boot(host_uid) for host_uid in observations}
    for work in registry.get('workloads', []):
        refs = work.get('transfer_profile_refs', [])
        if not refs:
            continue
        source = state.get('placements', {}).get(work.get('uid'))
        if not isinstance(source, dict) or not isinstance(refs, list):
            for profile in work.get('profiles', []):
                rows.append(_transport_unknown(work, profile, source if isinstance(source, dict) else {}, {},
                                               'Invalid transfer profile registration'))
            continue
        for profile in work.get('profiles', []):
            if profile.get('host_uid') == source.get('host_uid'):
                continue
            matches = [ref for ref in refs if isinstance(ref, dict) and
                       ref.get('from_host_uid') == source.get('host_uid') and
                       ref.get('to_host_uid') == profile.get('host_uid')]
            if len(matches) != 1:
                rows.append(_transport_unknown(work, profile, source, matches[0] if len(matches) == 1 else {},
                                               'Missing or ambiguous transfer profile reference'))
                continue
            ref = matches[0]
            endpoint_ids = (source['host_uid'], profile['host_uid'])
            if any(boots.get(host_uid) is None for host_uid in endpoint_ids):
                reason = next((boot_reasons.get(host_uid) for host_uid in endpoint_ids
                               if boots.get(host_uid) is None), 'Missing endpoint observation')
                rows.append(_transport_unknown(work, profile, source, ref, reason))
                continue
            source_profiles = observations.get(source['host_uid'], {}).get('transfer_profiles', [])
            if not isinstance(source_profiles, list):
                rows.append(_transport_unknown(work, profile, source, ref, 'Invalid source transfer profile list'))
                continue
            profiles = [candidate for candidate in source_profiles if isinstance(candidate, dict) and
                        candidate.get('uid') == ref.get('uid')]
            if len(profiles) != 1:
                rows.append(_transport_unknown(work, profile, source, ref,
                                               'Missing or ambiguous source transfer profile'))
                continue
            transfer_profile = profiles[0]
            if transfer_profile.get('definition_digest') != ref.get('definition_digest'):
                rows.append(_transport_unknown(work, profile, source, ref,
                                               'Transfer profile definition digest mismatch'))
                continue
            try:
                profile_state = network_transfer.profile_state(transfer_profile, boots, now)
            except (KeyError, TypeError, ValueError, OverflowError) as error:
                rows.append(_transport_unknown(work, profile, source, ref, error))
                continue
            if not isinstance(profile_state, dict) or profile_state.get('status') != 'VERIFIED':
                rows.append(_transport_unknown(work, profile, source, ref,
                                               profile_state.get('reason', 'Transfer profile is not verified')
                                               if isinstance(profile_state, dict) else 'Invalid transfer profile state'))
                continue
            try:
                estimate = network_transfer.estimate(transfer_profile, work['transfer_bytes'], ref, boots, now)
            except (KeyError, TypeError, ValueError, OverflowError) as error:
                rows.append(_transport_unknown(work, profile, source, ref, error))
                continue
            if not isinstance(estimate, dict) or estimate.get('status') != 'VERIFIED':
                rows.append(_transport_unknown(work, profile, source, ref,
                                               estimate.get('reason', 'Transfer estimate is not verified')
                                               if isinstance(estimate, dict) else 'Invalid transfer estimate'))
                continue
            value = estimate.get('max_observed_operation_ms')
            if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
                rows.append(_transport_unknown(work, profile, source, ref, 'Invalid observed transfer duration'))
                continue
            rows.append({
                'workload_uid': work['uid'], 'profile_uid': profile['profile_uid'],
                'from_host_uid': source['host_uid'], 'to_host_uid': profile['host_uid'],
                'payload_bytes': work['transfer_bytes'], 'transfer_profile_ref': copy.deepcopy(ref),
                'status': 'VERIFIED', 'max_observed_operation_ms': value,
                'profile_digest': estimate.get('profile_digest', transfer_profile.get('profile_digest')),
                'scope': 'EXACT_SSH_OPERATION_ONLY; NOT_GENERIC_LINK_OR_APPLICATION_NETWORK_PERFORMANCE',
            })
    return {
        'schema': 'omc-transport-evidence/1',
        'scope': 'DIAGNOSTIC_NOT_PLACEMENT_COST', 'execution_authority': False,
        'rows': rows,
    }


def make_plan(registry, state, observations, history=None, proposal=None, now=None):
    now = time.time() if now is None else now
    history = learning.empty_history() if history is None else history
    hosts, works = checked(registry, state, observations, now)
    baseline = validate_assignment(registry, state, observations, state['placements'], history, now,
                                   _baseline=True, _checked_inputs=(hosts, works))
    candidates = []
    if proposal is not None:
        require(set(proposal) == {'schema', 'state_digest', 'registry_digest', 'semantic_context_digest', 'placements'}, 'AI proposal fields')
        require(proposal['schema'] == 'omc-rebalance-proposal/1', 'AI proposal schema')
        require(proposal['state_digest'] == digest(state) and proposal['registry_digest'] == digest(registry) and
                proposal['semantic_context_digest'] == digest(state['semantic_context']), 'Stale AI proposal pins')
        candidates.append(proposal['placements'])
    else:
        count = math.prod(len(w['profiles']) for w in works.values())
        require(count <= MAX_ASSIGNMENTS, 'Search bound exceeded; supply a bounded AI proposal')
        for options in itertools.product(*(w['profiles'] for w in works.values())):
            candidates.append(dict(zip(works, map(slot, options))))
    baseline_invalid = bool(baseline['policy_violations'])
    best = None if baseline_invalid else baseline
    assignment = copy.deepcopy(state['placements'])
    rejected = {}
    evaluated = 0
    for candidate in candidates:
        try:
            metrics = validate_assignment(registry, state, observations, candidate, history, now, _checked_inputs=(hosts, works))
            evaluated += 1
            if best is None or metrics['objective_ms'] < best['objective_ms']:
                best, assignment = metrics, copy.deepcopy(candidate)
        except Refused as error:
            rejected[str(error)] = rejected.get(str(error), 0) + 1
    if best is None:
        best = baseline
    gain = baseline['objective_ms'] - best['objective_ms']
    required = max(registry['policy']['min_gain_ms'], baseline['objective_ms'] * registry['policy']['min_gain_fraction'])
    repair = baseline_invalid and registry['policy'].get('allow_slo_repair') is True and not best['policy_violations']
    ready = verdict('placement', {
        'has_moves': bool(best['moves']),
        'gain_or_repair': (gain > 0 and gain >= required) or repair,
    }) == 'READY'
    if not ready:
        best, assignment = baseline, copy.deepcopy(state['placements'])
    expires = min(o['observed_at_epoch'] + o['ttl_seconds'] for uid, o in observations.items() if uid in hosts)
    if best['link_expires_at_epoch'] is not None:
        expires = min(expires, best['link_expires_at_epoch'])
    for metrics in (baseline, best):
        disk_expiry = metrics.get('disk', {}).get('expires_at_epoch')
        if disk_expiry is not None:
            expires = min(expires, disk_expiry)
    result = {'schema': 'omc-rebalance-plan/1', 'status': 'READY' if ready else ('BLOCKED' if baseline_invalid else 'HOLD'),
              'placements': assignment, 'moves': best['moves'], 'metrics': best,
              'baseline_objective_ms': baseline['objective_ms'], 'gain_ms': gain if ready else 0,
              'baseline_policy_violations': baseline['policy_violations'], 'slo_repair': bool(ready and repair),
              'registry_digest': digest(registry), 'state_digest': digest(state),
              'semantic_context_digest': digest(state['semantic_context']),
              'history_digest': digest(history), 'observation_digests': {uid: digest(observations[uid]) for uid in hosts},
              'memory_history_digest': digest(registry.get('memory_history', memory_learning.empty_history())),
              'boot_ids': {uid: observations[uid]['boot_id'] for uid in hosts},
              'implementation_digest': implementation_digest(),
              'created_at_epoch': now, 'expires_at_epoch': expires,
              'ai_role': 'CONTEXTUAL_DURATION_MODEL_AND_OPTIONAL_REGISTERED_SLOT_PROPOSAL',
              'learning_methods': sorted({p['method'] for p in best['predictions'].values()}),
              'memory_learning_methods': sorted({e['method'] for rows in best['memory_estimates'].values() for e in rows}),
              'evaluated_assignments': evaluated, 'rejected_candidates': rejected,
              'reservations_acquired': False, 'execution_authority': 'REGISTERED_OWNER_ADAPTER_ONLY'}
    if any(bool(work.get('transfer_profile_refs')) for work in registry['workloads']):
        result['transport_evidence'] = transport_evidence(registry, state, observations, now)
    if 'hswm_binding' in registry:
        hswm_binding.validate_binding(registry['hswm_binding'], state['semantic_context'], registry['hswm_checkout'])
    if 'canonical_readset_binding' in registry:
        canonical_readset.validate_binding(registry['canonical_readset_binding'],
                                           registry['canonical_readset_registration'], state['semantic_context'])
    result['plan_digest'] = digest(result)
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--registry', required=True)
    parser.add_argument('--state', required=True)
    parser.add_argument('--observations', required=True, help='JSON map host_uid -> observation')
    history_source = parser.add_mutually_exclusive_group()
    history_source.add_argument('--history')
    history_source.add_argument('--feedback', help='Single local duration+memory feedback state')
    parser.add_argument('--proposal', help='Optional bounded AI proposal JSON; never commands')
    parser.add_argument('--out')
    args = parser.parse_args(argv)
    try:
        registry = load(args.registry)
        history = load(args.history) if args.history else None
        if args.feedback:
            history, registry = feedback_state.planner_inputs(registry, feedback_state.load_feedback(args.feedback))
        result = make_plan(registry, load(args.state), load(args.observations), history,
                           load(args.proposal) if args.proposal else None)
        if args.out:
            atomic(args.out, result)
        else:
            print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))
        return 0
    except (Refused, KeyError, TypeError, ValueError) as error:
        print(json.dumps({'status': 'BLOCKED', 'reason': str(error)}, ensure_ascii=False))
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
