"""One bounded storage-owner operation, followed by an independent physical pool sample."""
import fcntl
import hashlib
import json
import math
from pathlib import Path
import re
import subprocess
import time
import uuid
from decimal import Decimal

from . import cluster_owner, launch_pool
from .resource_judgment import verdict
from .placement import atomic, require

PINS = ('host_uid', 'policy_sha256', 'runner_sha256', 'python_sha256')
STATES = {'INTENT', 'AWAITING_SAMPLE', 'DEFERRED', 'NO_PROGRESS', 'NO_CANDIDATE',
          'BUDGET_REACHED', 'CAPACITY_CHANGED', 'TARGET_REACHED', 'NEW_CANDIDATE'}
ERRORS = (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError)


def policies(config):
    rows = config.get('pool_recoveries', {})
    require(isinstance(rows, dict) and len(rows) <= 16, 'Invalid pool recovery list')
    for uid, p in rows.items():
        require(isinstance(uid,str) and uid and isinstance(p,dict) and
                set(p) in ({'node','target_percent','max_rounds'},
                           {'node','target_percent','max_rounds','max_memory_full_avg10'}),
                'Invalid pool recovery registration')
        require(isinstance(p['node'],str) and p['node'] and
                type(p['target_percent']) in (int,float) and 0 < p['target_percent'] < 100 and
                type(p['max_rounds']) is int and 1 <= p['max_rounds'] <= 32, 'Invalid recovery target or budget')
        if 'max_memory_full_avg10' in p:
            require(type(p['max_memory_full_avg10']) in (int,float) and
                    0 <= p['max_memory_full_avg10'] <= 100, 'Invalid memory stall threshold')
    return rows


def validate_episode(old):
    if old is None:
        return
    require(isinstance(old,dict) and old.get('phase') in STATES and
            re.fullmatch('[0-9a-f]{32}',old['operation']) and
            re.fullmatch('[0-9a-f]{64}',old['policy']) and
            type(old['rounds']) is int and 1 <= old['rounds'] <= 32 and
            type(old['size_bytes']) is int and old['size_bytes'] > 0 and
            type(old['before_bytes']) is int and old['before_bytes'] >= 0 and
            type(old['before_epoch']) in (int,float) and math.isfinite(old['before_epoch']) and
            type(old['target_percent']) in (int,float) and 0 < old['target_percent'] < 100,
            'Invalid physical pool recovery episode')
    if old['phase'] in {'AWAITING_SAMPLE','DEFERRED'}:
        require(type(old['finished_epoch']) in (float,int) and math.isfinite(old['finished_epoch']),
                'Invalid recovery completion timestamp')


def decision(old, view, target, policy, pin):
    """Return the next decision without changing the supplied ledger."""
    if old and old['phase'] == 'INTENT':
        return 'READ_OWNER_RESULT' if old['policy'] == pin else 'OWNER_REVIEW'
    if view['reason'] == 'POOL_METADATA_PRESSURE':
        return 'INSPECT_METADATA'
    if old and old['phase'] in {'AWAITING_SAMPLE','DEFERRED'}:
        if view['observed_at'] <= max(old['finished_epoch'],old['before_epoch']):
            return old['phase']
    if old and old['phase'] != 'TARGET_REACHED':
        if old['policy'] != pin:
            return 'OWNER_REVIEW'
        progress = verdict('recovery', {
            'above_target': view['used_bytes_estimate'] > target,
            'same_capacity': old['size_bytes'] == view['capacity_bytes'],
        })
        if progress != 'CHECK_PROGRESS':
            return progress
        if old['phase'] == 'AWAITING_SAMPLE' and view['used_bytes_estimate'] >= old['before_bytes']:
            return 'NO_PROGRESS'
        if (old['phase']=='NO_CANDIDATE' and old['rounds'] < policy['max_rounds'] and
                view['observed_at'] >= old.get('checked_epoch', old['finished_epoch']) + 300):
            return 'CHECK_CANDIDATES'
        if old['phase'] in {'NO_PROGRESS','NO_CANDIDATE','CAPACITY_CHANGED','BUDGET_REACHED'}:
            return old['phase']
        if old['rounds'] >= policy['max_rounds']:
            return 'BUDGET_REACHED'
    elif not view['reclaim_to_ceiling_bytes']:
        return 'NORMAL'
    return 'REQUEST_RECOVERY'


def step(catalog, pool_uid, policy, *, apply=False, deadline=None, query=cluster_owner.query):
    policies({'pool_recoveries':{pool_uid:policy}})
    node = catalog['nodes'][policy['node']]
    binding = node.get('physical_pool')
    require(node['adapter'] == 'cluster-job' and binding and binding['pool_uuid'] == pool_uid,
            'Recovery requires the registered POSIX owner on this pool')
    require(policy['target_percent'] < binding['data_ceiling_percent'], 'Recovery target must be below admission ceiling')
    pins = {k:node['uid'] if k == 'host_uid' else node[k] for k in PINS}
    pin = hashlib.sha256(json.dumps([pins,policy],sort_keys=True,allow_nan=False).encode()).hexdigest()

    def inspect(state):
        view = launch_pool.assess(binding, 0, state)
        target = int(Decimal(view['capacity_bytes']) * Decimal(str(policy['target_percent'])) / 100)
        old = state.get('recovery')
        validate_episode(old)
        action = decision(old,view,target,policy,pin)
        return old, view, {'status':action,'pool_uuid':pool_uid,'node':policy['node'],
                           'reclaim_to_target_bytes':max(0,view['used_bytes_estimate']-target),
                           'rounds':old['rounds'] if old else 0}

    old, _, report = inspect(launch_pool.read_claims(binding))
    if not apply or report['status'] == 'NORMAL':
        return report

    def call(kind, **kwargs):
        timeout = 30 if deadline is None else min(30, deadline-time.monotonic())
        require(timeout > 0, 'Recovery controller deadline reached')
        return query(node,kind,timeout=timeout,**kwargs)

    def receipt(operation, reply):
        require(reply.get('operation') == operation and reply.get('pool_uuid') == pool_uid and
                all(reply.get(k)==v for k,v in pins.items()), 'Recovery receipt identity differs')
        result = reply.get('status')
        require(result in {'CLEANED','DEFERRED','NO_CANDIDATE'}, 'No confirmed terminal owner result')
        if result == 'CLEANED':
            require(type(reply.get('logical_bytes')) is int and reply['logical_bytes'] >= 0,'Invalid workspace byte count')
        with launch_pool.locked(binding):
            state = launch_pool.read_claims(binding)
            rec = state['recovery']
            require(rec['operation']==operation and rec['phase']=='INTENT','Recovery operation changed')
            rec.update(phase={'CLEANED':'AWAITING_SAMPLE','DEFERRED':'DEFERRED','NO_CANDIDATE':'NO_CANDIDATE'}[result],
                       finished_epoch=time.time(), owner_result=result, logical_bytes=reply.get('logical_bytes',0))
            atomic(launch_pool.ledger(binding),state)
            return {**report,'status':rec['phase'],'rounds':rec['rounds'],'operation':operation}

    # Independent of the short-lived admission lock; no admission waits for SSH.
    with (launch_pool.ledger(binding).parent/'recovery.lock').open('a') as lock:
        try:
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:
            return {**report,'status':'RECOVERY_BUSY'}
        with launch_pool.locked(binding):
            state = launch_pool.read_claims(binding)
            old, view, report = inspect(state)
            action = report['status']
            if action not in {'REQUEST_RECOVERY','READ_OWNER_RESULT','CHECK_CANDIDATES'}:
                if old and action in STATES and old['phase'] != action:
                    old['phase'] = action
                    if view['capacity_bytes']==old['size_bytes']:
                        old['net_used_decrease_bytes'] = old['before_bytes']-view['used_bytes_estimate']
                    atomic(launch_pool.ledger(binding), state)
                return report
        if action == 'CHECK_CANDIDATES':
            reply = call('storage-recovery-result',key=old['operation'])
            require(all(reply.get(k)==v for k,v in pins.items()) and reply.get('pool_uuid')==pool_uid and
                    reply.get('operation')==old['operation'] and reply.get('status')=='NO_CANDIDATE' and
                    type(reply.get('candidate_set_changed')) is bool, 'Candidate observation differs')
            with launch_pool.locked(binding):
                state = launch_pool.read_claims(binding)
                rec = state['recovery']
                require(rec['phase']=='NO_CANDIDATE' and rec['operation']==old['operation'], 'Recovery episode changed')
                rec['checked_epoch'] = time.time()
                if reply['candidate_set_changed']:
                    rec['phase'] = 'NEW_CANDIDATE'
                atomic(launch_pool.ledger(binding),state)
                return {**report,'status':rec['phase']}
        if action == 'READ_OWNER_RESULT':
            reply = call('storage-recovery-result', key=old['operation'])
            if reply.get('status') in {'UNKNOWN','INTENT'}:
                return {**report,'status':'OWNER_REVIEW','operation':old['operation']}
            return receipt(old['operation'],reply)

        owner = call('status')
        cluster_owner.require_fresh_observation(owner)
        require(all(owner.get(k)==v for k,v in pins.items()) and owner.get('physical_pool_uuid')==pool_uid and
                owner.get('storage_recovery_version') == 1, 'Recovery owner capability or pool changed')
        if owner['active'] or owner['available_bytes'] < owner['limits']['reserve_bytes'] + 128*1024**2:
            return {**report,'status':'WAITING_OWNER'}
        with launch_pool.locked(binding):
            state = launch_pool.read_claims(binding)
            old, view, report = inspect(state)
            if report['status'] != 'REQUEST_RECOVERY':
                return report
            if deadline is not None and deadline-time.monotonic() < 1:
                return {**report,'status':'WAITING_CONTROLLER'}
            operation = uuid.uuid4().hex
            rounds = 1 if not old or old['phase']=='TARGET_REACHED' else old['rounds']+1
            state['recovery'] = {'phase':'INTENT','policy':pin,'target_percent':policy['target_percent'],
                                 'operation':operation,'rounds':rounds,'before_epoch':view['observed_at'],
                                 'before_bytes':view['used_bytes_estimate'],'size_bytes':view['capacity_bytes']}
            if old and old['phase']=='AWAITING_SAMPLE':
                state['recovery']['net_used_decrease_bytes'] = old['before_bytes']-view['used_bytes_estimate']
            atomic(launch_pool.ledger(binding), state)
        guard = {**pins,'pool_uuid':pool_uid,'expires':view['observed_at']+binding['max_age_seconds'],
                 'max_memory_full_avg10':policy.get('max_memory_full_avg10')}
        return receipt(operation,call('recover-storage',key=operation,guard=guard))


def tick(config, previous, *, apply, deadline, memory_feedback_unavailable=False):
    from . import program_launch
    try:
        rows = policies(config)
    except ERRORS as error:
        return {'status':'UNAVAILABLE','reason':str(error)[:240]}
    if not rows:
        return None
    names = sorted(rows)
    last = (previous or {}).get('pool_uuid')
    uid = names[(names.index(last)+1) % len(names)] if last in names else names[0]
    try:
        catalog = program_launch.validate(program_launch.load(Path(config.get('launch_catalog',program_launch.DEFAULT))))
        if memory_feedback_unavailable and 'max_memory_full_avg10' not in rows[uid]:
            preview = step(catalog,uid,rows[uid],apply=False,deadline=deadline)
            if preview['status'] in {'NORMAL', 'TARGET_REACHED'}:
                return preview
            return {**preview, 'owner_decision': preview['status'], 'status': 'HOLD_MEMORY_GUARD_REQUIRED'}
        return step(catalog,uid,rows[uid],apply=apply,deadline=deadline)
    except ERRORS as error:
        return {'status':'UNAVAILABLE','pool_uuid':uid,'reason':str(error)[:240]}
