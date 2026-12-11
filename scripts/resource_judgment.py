"""OMC domain decisions (비행기맨 성자). Evaluators consume facts; they do not reserve or act."""
from decimal import Decimal, ROUND_CEILING
from functools import lru_cache
import hashlib
import itertools
import json
import math
from pathlib import Path

if __package__:
    from .placement import require
else:
    from placement import require

PROGRAM = Path(__file__).resolve().parents[1] / 'programs/resource-verdicts.json'
INPUTS = {
    'disk': ('metadata_room', 'growth_room', 'claim_slot'),
    'memory': ('memory_shortfall', 'other_blocker'),
    'routing': ('capacity', 'enabled'),
    'corpus_route': ('confirmation', 'both_gain', 'any_regression'),
    'launch': ('job_fits', 'reserve_fits', 'batch_fits'),
    'recovery': ('above_target', 'same_capacity'),
    'recovery_flow': ('backup_active','guest_observed','interpreter_changed', 'pending', 'observed', 'shortfall', 'stalled'),
    'placement': ('has_moves', 'gain_or_repair'),
    'nodes': ('discovery_only', 'same_owner'),
    'agents': ('observer', 'fresh'),
    'hswm': ('duration_matches', 'memory_matches'),
    'p2p': ('length_matches', 'hash_matches'),
    'private': ('identity_matches', 'job_matches'),
    'hoh': ('fresh', 'unexpired'),
    'rollout': ('start_confirmed_absent', 'original_matches', 'input_matches', 'candidate_matches'),
    'import': ('size_matches', 'digest_matches'),
    'market': ('same_offer', 'matching_profile', 'measured_success'),
    'knowledge': ('source_document', 'user_record', 'interpretation'),
    'tools': ('after_observation', 'within_ttl'),
}
OUTCOMES = {
    'disk': {'READY', 'POOL_METADATA_PRESSURE', 'POOL_DISK_HEADROOM', 'POOL_ACCOUNTING_FULL'},
    'memory': {'CHECK_REGISTERED_CACHE', 'ADMISSION_MEMORY_HEALTHY', 'OTHER_RESOURCE_PRESSURE'},
    'routing': {'READY', 'OBSERVE_ONLY', 'HOLD_SATURATED'},
    'corpus_route': {'BASELINE_RETAINED', 'CHALLENGER_PENDING_CONFIRMATION', 'CHALLENGER_CONFIRMED',
                     'BASELINE_RESTORED_AFTER_REGRESSION', 'BASELINE_RETAINED_AFTER_UNCONFIRMED'},
    'launch': {'OWNER_JOB_CAP', 'MEMORY_RESERVE', 'OWNER_BATCH_HEADROOM', 'READY'},
    'recovery': {'TARGET_REACHED', 'CAPACITY_CHANGED', 'CHECK_PROGRESS'},
    'recovery_flow': {'WAIT_FOR_BACKUP','HOLD_GUEST_UNAVAILABLE','VERIFY_SIGNED_RUNTIME', 'RECONCILE_SAME_OPERATION', 'HOLD_UNOBSERVED', 'TARGET_SATISFIED', 'HOLD_NO_PROGRESS', 'EVALUATE_OWNER_STEP'},
    'placement': {'NO_MOVES', 'INSUFFICIENT_GAIN', 'READY'},
    'nodes': {'EXECUTOR_ALREADY_ENROLLED', 'IDENTITY_CHANGED', 'ENROLL'},
    'agents': {'WRONG_SOURCE', 'STALE', 'REVIEW'},
    'hswm': {'DURATION_HISTORY_CHANGED', 'MEMORY_HISTORY_CHANGED', 'RECORD_OUTCOME'},
    'p2p': {'LENGTH_MISMATCH', 'DIGEST_MISMATCH', 'VERIFIED'},
    'private': {'KEY_MISMATCH', 'JOB_MISMATCH', 'CHECK_SIGNATURE'},
    'hoh': {'STALE', 'EXPIRED', 'INCLUDE_SESSION'},
    'rollout': {'RECONCILE_SAME_ID_REQUIRED', 'VERIFY_ORIGINAL_BINDING', 'RECOVER_ORIGINAL_INPUT', 'PRESERVE_ORIGINAL_ROUTE_OR_OBTAIN_OWNER_REPLAN', 'RECHECK_ORIGINAL_ADMISSION'},
    'import': {'SIZE_MISMATCH', 'DIGEST_MISMATCH', 'ACCEPT_ARCHIVE'},
    'market': {'OTHER_OFFER', 'OTHER_PROFILE', 'NO_TIMING', 'REUSE_RESIDUAL'},
    'knowledge': {'SOURCE_DOCUMENT', 'USER_PRIMARY', 'SECONDARY_AI', 'UNKNOWN'},
    'tools': {'START_BEFORE_SAMPLE', 'SAMPLE_EXPIRED', 'VERIFIED'},
}


def compile_decisions(program):
    """Compile the supported HSWM conjunction/negation subset once, outside the per-sample calculations."""
    require(isinstance(program, dict) and program.get('schema') == 'hswm-controller-program/v1' and
            program.get('default') == 'unregistered' and isinstance(program.get('rules'), list),
            'Unknown resource judgment program')
    clauses = {key: {} for key in INPUTS}
    for rule in program['rules']:
        require(isinstance(rule, dict) and isinstance(rule.get('controller'), str) and
                isinstance(rule.get('expression'), str), 'Malformed resource controller')
        domain, outcome = rule['controller'].split('.', 1)
        require(domain in INPUTS and outcome in OUTCOMES[domain] and outcome not in clauses[domain],
                'Unknown or duplicate resource controller')
        terms = []
        for term in rule['expression'].split(' AND '):
            variable = term.removeprefix('NOT ')
            require(variable in INPUTS[domain], 'Unsupported resource predicate: ' + variable)
            terms.append((INPUTS[domain].index(variable), term == variable))
        clauses[domain][outcome] = terms
    tables = {}
    for domain, rules in clauses.items():
        require(rules.keys() == OUTCOMES[domain], 'Missing resource controller')
        tables[domain] = {}
        for values in itertools.product((False, True), repeat=len(INPUTS[domain])):
            matches = [outcome for outcome, terms in rules.items() if all(values[i] == bit for i, bit in terms)]
            require(len(matches) == 1, 'Resource program has overlapping or incomplete decisions')
            tables[domain][values] = matches[0]
    return tables


@lru_cache(maxsize=1)
def compiled_program():
    raw = PROGRAM.read_bytes()
    sha = hashlib.sha256(raw).hexdigest()
    contract = json.loads((PROGRAM.parents[1]/'graph/omc-trinity.jsonld').read_bytes())
    pins = [node.get('sha256') for node in contract['@graph'] if node.get('id') == 'omc:program:resource-verdicts']
    require(pins == [sha], 'Resource program differs from registered revision')
    return sha, compile_decisions(json.loads(raw))


def verdict(domain, facts):
    require(domain in INPUTS and facts.keys() == set(INPUTS[domain]) and
            all(type(value) is bool for value in facts.values()), 'Missing or invalid resource facts')
    _, tables = compiled_program()
    return tables[domain][tuple(facts[name] for name in INPUTS[domain])]


def recovery_decision(shortfall, *, pending=False, stalled=False, interpreter_changed=False, guest_state='CLEAR'):
    """Select the next recovery step. Only native owners can authorize an effect."""
    require(shortfall is None or type(shortfall) is bool, 'Invalid recovery observation')
    require(guest_state in ('CLEAR','WAIT_FOR_BACKUP','GUEST_UNAVAILABLE'),'Unknown guest guard status')
    return verdict('recovery_flow', {'backup_active':guest_state=='WAIT_FOR_BACKUP','guest_observed':guest_state=='CLEAR',
                                     'interpreter_changed':interpreter_changed, 'pending':pending,
                                     'observed':shortfall is not None,
                                     'shortfall':shortfall is True, 'stalled':stalled})


def retained_shortfall(sample, requested):
    if not isinstance(sample, dict) or type(requested) is not int or requested < 0:
        return None
    if any(type(sample.get(k)) is not int or sample[k] < 0 for k in ('limit','retained')):
        return None
    return sample['retained'] + requested > sample['limit']


def pool_data_shortfall(sample):
    if sample.get('status')=='OBSERVED' and sample.get('reason') is None:
        return False
    if sample.get('status')=='PRESSURE' and sample.get('reason')=='POOL_DISK_HEADROOM':
        return True
    return None


def pool_headroom(binding, sample, requested, reserved, claim_count, claim_limit, background=0):
    size = sample['size_bytes']
    def bytes_at(percent):
        return Decimal(size) * Decimal(str(percent)) / 100
    # Native gauges report to two decimal places. Preserve one reporting unit.
    used = int((bytes_at(sample['data_percent']) + bytes_at('0.01')).to_integral_value(rounding=ROUND_CEILING))
    ceiling = int(bytes_at(binding['data_ceiling_percent']))
    facts = {'metadata_room': Decimal(str(sample['metadata_percent'])) + Decimal('0.01') < Decimal(str(binding['metadata_ceiling_percent'])),
             'growth_room': used + reserved + background + requested <= ceiling, 'claim_slot': claim_count < claim_limit}
    outcome = verdict('disk', facts)
    return {'used_bytes_estimate':used, 'available_growth_bytes':max(0, ceiling-used-reserved-background),
            'reclaim_to_ceiling_bytes':max(0, used-ceiling), 'reason':None if outcome == 'READY' else outcome}, facts


def replica_score(mode, capacity, pressure, queue):
    require(mode in ('model', 'resource') and type(queue) in (int, float) and math.isfinite(queue) and queue >= 0,
            'Invalid routing mode or queue')
    require(pressure and all(type(fraction) in (int, float) and 0 <= fraction <= 1 for fraction in pressure.values()),
            'Resource pressure fraction must be 0..1')
    require(type(capacity) in (int, float) and math.isfinite(capacity) and 0 < capacity <= 1000, 'Capacity weight bound')
    room = 1 - max(pressure.values())
    return capacity * (room if mode == 'resource' else max(0.01, room)) / (1 + queue)


def route_weights(candidates, delta, enabled):
    """Return the proposed weights and status without modifying the observations."""
    peak = max(r['score'] for r in candidates)
    status = verdict('routing', {'capacity': peak > 0, 'enabled': enabled})
    servers = []
    for row in candidates:
        target = max(1, min(100, round(100*row['score']/peak))) if peak else row['before']
        weight = max(1, min(100, max(row['before']-delta, min(row['before']+delta, target))))
        servers.append({**row, 'weight':weight})
    return servers, status


def choose_memory(policy, guard, targets, observations, at):
    head=guard['resource_headroom'];deficit=head['limits']['min_available_memory_bytes']-head['available_memory_bytes']
    blockers = head.get('blockers', [])
    outcome = verdict('memory', {'memory_shortfall': 'memory-reserve' in blockers and deficit > 0,
                                 'other_blocker': any(x != 'memory-reserve' for x in blockers)})
    if outcome != 'CHECK_REGISTERED_CACHE':
        return {'action':'HOLD', 'reason':outcome}
    candidates=[]
    for name,target in targets.items():
        o=observations[name]
        require(type(o.get('observed_at_epoch')) in (int,float) and 0<=at-o['observed_at_epoch']<=30,'Stale target observation')
        if target.get('allow_reclaim') is not True or not o['writable']:continue
        if o['memory_psi']['some']['avg10']>policy['max_memory_psi_percent'] or o['io_psi']['some']['avg10']>policy['max_io_psi_percent']:continue
        cold=o['clean_cold_estimate_bytes']
        floor=max(target['protected_bytes'],o['current_bytes']-cold)
        pressure=max(o['memory_psi']['some']['avg10']/max(policy['max_memory_psi_percent'],0.000001),
                     o['io_psi']['some']['avg10']/max(policy['max_io_psi_percent'],0.000001))
        amount=int(min(target['max_reclaim_bytes'],256*1024**2,deficit,max(0,o['current_bytes']-floor))*max(0,1-pressure))
        priority=target.get('reclaim_priority',0)
        require(type(priority) is int and -100<=priority<=100,'Invalid reclaim priority')
        if amount>=policy['min_effect_bytes']:candidates.append((priority,cold,name,amount,floor))
    if not candidates:return {'action':'HOLD','reason':'NO_ELIGIBLE_REGISTERED_CACHE'}
    _,_,name,amount,floor=max(candidates)
    return {'action':'RECLAIM','workload':name,'bytes':amount,'protected_bytes':floor,'reason':'NATIVE_MEMORY_ADMISSION_BLOCKED'}
