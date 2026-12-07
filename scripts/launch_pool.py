"""Admission against one physical storage owner's sample and shared growth commitments."""
import fcntl
import hashlib
import json
import os
from pathlib import Path
import stat
import re
import time
import uuid
from contextlib import contextmanager
from . import resource_judgment

from .memory_tier import read_regular
from .placement import atomic, require

LIMIT = 2**63
MAX_CLAIMS = 4096


def check_binding(binding):
    require(isinstance(binding, dict) and set(binding) == {
        'pool_uuid', 'observation', 'ledger_directory', 'data_ceiling_percent',
        'metadata_ceiling_percent', 'max_age_seconds'}, 'Physical pool registration incomplete')
    uid = binding['pool_uuid']
    require(isinstance(uid, str) and 0 < len(uid) <= 128 and uid.isprintable(), 'Invalid physical pool identity')
    for field in ('observation', 'ledger_directory'):
        path = binding[field]
        require(isinstance(path, str) and Path(path).is_absolute() and '..' not in Path(path).parts,
                'Absolute physical pool path required')
    for field in ('data_ceiling_percent', 'metadata_ceiling_percent'):
        require(type(binding[field]) in (int, float) and 0 < binding[field] <= 100, 'Invalid physical pool ceiling')
    require(type(binding['max_age_seconds']) is int and 1 <= binding['max_age_seconds'] <= 300,
            'Invalid physical pool observation lifetime')


def ledger(binding):
    directory = Path(binding['ledger_directory'])
    st = directory.lstat()
    require(stat.S_ISDIR(st.st_mode) and directory.resolve() == directory and
            st.st_uid == os.geteuid() and not (st.st_mode & 0o077), 'Physical pool ledger requires a private owner directory')
    return directory / 'capacity.json'


def read_claims(binding):
    value = json.loads(read_regular(ledger(binding), 1024**2))
    require(isinstance(value, dict) and value.get('schema') in ('omc-physical-pool-claims/1','omc-physical-pool-claims/2')
            and value.get('pool_uuid') == binding['pool_uuid'], 'Physical pool ledger identity differs')
    if value['schema'] == 'omc-physical-pool-claims/2':
        background_bytes(value.get('background_growth'))
    require(value.get('policy') == binding, 'Physical pool ledger policy differs')
    last = value.get('last_sample')
    require(last is None or isinstance(last, list) and len(last) == 4 and
            all(type(x) in (int,float) and 0 <= x < LIMIT for x in last),
            'Invalid physical pool observation watermark')
    claims = value.get('claims')
    require(isinstance(claims, dict) and len(claims) <= MAX_CLAIMS, 'Physical pool ledger is invalid')
    for key, claim in claims.items():
        require(re.fullmatch(r'[0-9a-f]{32}', key) and isinstance(claim, dict) and type(claim.get('bytes')) is int
                and 0 < claim['bytes'] < LIMIT, 'Invalid physical pool claim')
        stamp = claim.get('finished_at')
        require(stamp is None or type(stamp) in (int, float) and 0 < stamp < LIMIT,
                'Invalid physical pool completion time')
    return value


@contextmanager
def locked(binding):
    directory = ledger(binding).parent
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def initialize(binding):
    check_binding(binding)
    assess(binding, 0, {'claims':{}})
    directory = Path(binding['ledger_directory'])
    require(directory.parent.resolve() == directory.parent, 'Pool owner directory redirected')
    try:
        directory.mkdir(mode=0o700)
    except FileExistsError:
        # An existing directory with a missing or damaged ledger must never reset live commitments.
        read_claims(binding)
    else:
        atomic(ledger(binding), {'schema':'omc-physical-pool-claims/1',
                                 'pool_uuid':binding['pool_uuid'], 'policy':binding, 'claims':{}, 'last_sample':None})
    return {'status':'INITIALIZED', 'pool_uuid':binding['pool_uuid']}


def observe_pool(binding):
    sample = json.loads(read_regular(Path(binding['observation']), 65536))
    require(isinstance(sample, dict) and sample.get('schema') == 'storage-pool-observation/v1'
            and sample.get('pool_uuid') == binding['pool_uuid'], 'Physical pool observation identity differs')
    at = sample.get('epoch')
    now = time.time()
    require(type(at) in (int,float) and now-binding['max_age_seconds'] <= at <= now,
            'Physical pool observation stale')
    size = sample.get('size_bytes')
    require(type(size) is int and 0 < size < LIMIT,
            'Invalid physical pool byte count')
    for field in ('data_percent', 'metadata_percent'):
        require(type(sample.get(field)) in (int,float) and 0 <= sample[field] <= 100, 'Invalid physical pool percentage')
    return sample


def background_bytes(policy):
    require(isinstance(policy,dict) and set(policy)=={'unmanaged_bytes','window_seconds','response_seconds','source'},
            'Invalid unmanaged growth policy')
    require(type(policy['unmanaged_bytes']) is int and 0 <= policy['unmanaged_bytes'] < LIMIT
            and all(type(policy[k]) is int and 1 <= policy[k] <= 86400*7 for k in ('window_seconds','response_seconds'))
            and isinstance(policy['source'],str) and 0 < len(policy['source'].strip()) <= 512,
            'Provide measured unmanaged bytes, observation interval, response time and source')
    n = (policy['unmanaged_bytes']*policy['response_seconds']+policy['window_seconds']-1)//policy['window_seconds']
    require(n < LIMIT,'Unmanaged growth reserve exceeds byte range')
    return n


def set_background(binding, policy, apply):
    with locked(binding):
        state = read_claims(binding)
        assess(binding,0,state)
        older = state.get('background_growth')
        margin = background_bytes(policy)
        require(not state['claims'] or older is None or margin >= background_bytes(older),
                'Cannot reduce background protection with outstanding claims')
        require(state['schema']=='omc-physical-pool-claims/2' or not state['claims'],
                'Settle prior writer claims before upgrading their pool ledger')
        state['schema']='omc-physical-pool-claims/2'
        state['background_growth'] = policy
        view = assess(binding, 0, state)
        if apply:
            atomic(ledger(binding),state)
        return {'status':'APPLIED' if apply else 'PREVIEW','pool_uuid':binding['pool_uuid'],
                'background_reserve_bytes':margin,'available_growth_bytes':view['available_growth_bytes']}


def assess(binding, requested, state, *, explain=False):
    sample = observe_pool(binding)
    require(type(requested) is int and 0 <= requested < LIMIT, 'Invalid physical pool byte count')
    at, size = sample['epoch'], sample['size_bytes']
    identity = [at, size, sample['data_percent'], sample['metadata_percent']]
    last = state.get('last_sample')
    require(last is None or at > last[0] or identity == last, 'Physical pool observation regressed or conflicted')
    state['last_sample'] = identity
    # A completed job can leave durable data. Keep its growth charged until
    # the physical owner has sampled the pool AFTER the completion.
    claims = state['claims']
    for key in list(claims):
        if claims[key].get('finished_at') is not None and claims[key]['finished_at'] < at:
            del claims[key]
    reserved = sum(c['bytes'] for c in claims.values())
    background = background_bytes(state['background_growth']) if 'background_growth' in state else 0
    judgment, facts = resource_judgment.pool_headroom(binding, sample, requested, reserved, len(claims), MAX_CLAIMS, background)
    result = {'pool_uuid':binding['pool_uuid'], 'observed_at':at, 'requested_bytes':requested,
              'capacity_bytes':size, 'committed_bytes':reserved, 'background_reserve_bytes':background, **judgment,
              'active_or_uncertain':sum(c.get('finished_at') is None for c in claims.values()),
              'awaiting_new_sample':sum(c.get('finished_at') is not None for c in claims.values())}
    if explain:
        result['judgment'] = {'program_sha256':resource_judgment.compiled_program()[0], 'facts':facts,
                              'outcome':judgment['reason'] or 'READY'}
    return result


def preview(binding, requested):
    return assess(binding, requested, read_claims(binding))


def admit(binding, requested, publish_intent):
    """Publish both intent and claim before starting any owner; a crash leaves an inspectable run ID."""
    require(type(requested) is int and requested > 0, 'Positive pool reservation required')
    with locked(binding):
        state = read_claims(binding)
        view = assess(binding, requested, state)
        if view['reason']:
            return view
        key = uuid.uuid4().hex
        publish_intent({'pool_uuid':binding['pool_uuid'], 'id':key, 'bytes':requested})
        state['claims'][key] = {'bytes':requested}
        atomic(ledger(binding), state)
    return view


def finish(binding, run):
    claim = run['physical_pool_claim']
    require(binding['pool_uuid'] == claim['pool_uuid'], 'Original physical pool differs')
    no_start = run.get('execution_started') is False and run['status'] in {'WAITING','FAILED'}
    if not no_start and run['status'] not in {'SUCCEEDED','FAILED','CANCELLED'}:
        return
    with locked(binding):
        state = read_claims(binding)
        entry = state['claims'].get(claim['id'])
        if entry is None or entry.get('finished_at') is not None:
            return
        require(entry['bytes'] == claim['bytes'], 'Physical pool reservation differs')
        if no_start:
            del state['claims'][claim['id']]
        else:
            entry['finished_at'] = max(time.time(), state['last_sample'][0])
        atomic(ledger(binding), state)


@contextmanager
def stage_capacity(binding, size, stage_id):
    """Native staging is content-addressed. A retry of the same archive reuses its claim."""
    require(re.fullmatch(r'[0-9a-f]{64}', stage_id) and type(size) is int and 0 < size < LIMIT,
            'Invalid physical pool stage request')
    key = stage_id[:32]
    # Serialize repeated uploads for the same key, without keeping the pool
    # admission lock during transfer. The number of lock files is bounded.
    stripe = ledger(binding).parent / ('stage-' + key[:2] + '.lock')
    with stripe.open('a') as mutex:
        fcntl.flock(mutex, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with locked(binding):
            state = read_claims(binding)
            old = state['claims'].pop(key, None)
            require(old is None or (old.get('stage_id') == stage_id and old['bytes'] == size),
                    'Physical pool stage identity differs')
            view = assess(binding, size, state)
            require(view['reason'] is None, view['reason'])
            state['claims'][key] = {'bytes':size, 'stage_id':stage_id}
            atomic(ledger(binding), state)
        yield
        finish(binding, {'status':'SUCCEEDED', 'physical_pool_claim':{
            'pool_uuid':binding['pool_uuid'], 'bytes':size, 'id':key}})


def policy_digest(policy):
    return hashlib.sha256(json.dumps(policy,sort_keys=True,separators=(',',':')).encode()).hexdigest()


def archive_observation(binding, policy_path):
    path = Path(policy_path)
    require(path.resolve()==path and path.is_absolute(), 'Archive policy redirected')
    policy = json.loads(read_regular(path, 65536))
    require(policy['schema']=='hoh/storage-watch@1' and policy['pool_uuid']==binding['pool_uuid'] and
            policy['pool_observation']==binding['observation'],'Archive observation is for a different pool')
    state = json.loads(read_regular(path.with_name('watch-state.json'), 65536))
    require(state['effective_pool_thresholds']['pool_uuid']==binding['pool_uuid'],'Archive state pool identity differs')
    last = state.get('last_result') or {}
    stamp = state.get('observed_at_epoch')
    require(type(stamp) in (float,int) and 0 <= time.time()-stamp, 'Invalid archive observation time')
    recent = time.time()-stamp <= 1800  # Two scheduled 15-minute observations.
    result = {'status':state['status'] if recent else 'STALE','reported_status':state['status'],
            'observed_at':stamp,'operation':state.get('operation_id'),
            'last_completed_id':last.get('id'),'last_phase':last.get('phase'),
            'last_source_allocated_bytes_retired':last.get('source_allocated_bytes_retired'),
            'dispatcher':'EXISTING_ARCHIVE_OWNER'}
    retry=state.get('next_retry_at_epoch')
    if recent and type(retry) in (int,float) and 0<retry<LIMIT:
        result['retry_at']=retry
        if state['status']=='WAITING_DEPLOYMENT_REVALIDATION':
            # An optional scope proof may be missing on an older registration.
            # Its normal owner can still reconcile the original operation.
            try:
                config=Path(policy['owner_config'])
                require(config.is_absolute() and config.resolve()==config and config.stat().st_uid==os.getuid()
                        and not config.stat().st_mode&0o077,'Expected a private archive owner configuration')
                origin=json.loads(read_regular(config,32768))
                result['deferred_scope']={'watch_policy':str(path),'watch_sha256':policy_digest(policy),
                                          'source_sha256':policy_digest(origin)}
            except (OSError,ValueError,KeyError,TypeError):pass
    if recent and state['status']=='NO_ELIGIBLE_DATA':
        # Preserve the scan's scope: its pre-filter fingerprint can contain more objects
        # than the owner's actionable set and cannot be credited as ready capacity.
        fingerprint=state.get('no_eligible_fingerprint') or {}
        candidate=fingerprint.get('candidate_allocated_bytes')
        if type(candidate) is int and 0<=candidate<LIMIT:
            result['prefilter_allocated_bytes']=candidate
        result['candidate_count']=state.get('candidates')
        result['eligibility_reason']=str(state.get('reason',''))[:180]
    # A later wait or a new running operation can retain the previous receipt.
    # Only a completed cycle pairs its input inventory with that cycle's output.
    if recent and state['status'] == 'COMPLETE' and not result['operation'] and last.get('phase') == 'COMPLETE':
        inventory = state.get('input_fingerprint') or {}
        eligible = inventory.get('candidate_allocated_bytes')
        retired = result['last_source_allocated_bytes_retired']
        started, finished = state.get('started_at_epoch'), state.get('finished_at_epoch')
        if (all(type(x) is int and 0 <= x < LIMIT for x in (eligible, retired))
                and retired <= eligible and isinstance(last.get('id'),str)
                and re.fullmatch('[0-9a-f]{32}',last['id'])
                and all(type(x) in (int,float) for x in (started,finished))
                and 0 < stamp <= started <= finished <= time.time()):
            result['remaining_snapshot_allocated_bytes'] = eligible - retired
            result['finished_at'] = finished
    return result


def journal_owner(binding, policy_path, expected=None):
    path=Path(policy_path)
    require(path.is_absolute() and path.resolve()==path and path.stat().st_uid==os.getuid()
            and not path.stat().st_mode&0o077,'Private journal owner policy required')
    policy=json.loads(read_regular(path,32768))
    digest=policy_digest(policy)
    require(policy.get('schema')=='omc-journal-archive/1' and policy.get('pool_uuid')==binding['pool_uuid']
            and expected in (None,digest),'Journal owner binding changed')
    state_path=path.with_name('state.json')
    if not state_path.exists():return digest,{'status':'AWAITING_FIRST_SAMPLE'}
    state=json.loads(read_regular(state_path,256*1024))
    require(state.get('policy',digest)==digest,'Journal operation belongs to a different policy')
    last=state.get('last') or {}
    effect=state.get('last_effect') or last
    stamp=state_path.stat().st_mtime
    if not 0<=time.time()-stamp<=2700:mode='STALE'
    elif state.get('failure'):mode='BACKOFF'
    elif state.get('intent'):mode='INTENT_PENDING'
    else:mode=last.get('status','WAITING_OWNER')
    view={'status':mode,'state_at':stamp,'last_round_status':last.get('status'),
                   'last_round_source_bytes':last.get('source_allocated_bytes_retired',last.get('confirmed_retired_bytes_this_tick')),
                   'last_round_pool_before':(last.get('before') or {}).get('percent'),
                   'last_round_pool_after':(last.get('after') or {}).get('percent'),
                   'last_effect_source_bytes':effect.get('source_allocated_bytes_retired'),
                   'last_effect_pool_before':(effect.get('before') or {}).get('percent'),
                   'last_effect_pool_after':(effect.get('after') or {}).get('percent'),
                   'accounted_since':state.get('accounted_since'),'confirmed_source_bytes':state.get('confirmed_source_bytes'),
                   'held_files':len(state.get('held_files',{}))}
    if state.get('last_backup_reassessment'):view['last_backup_reassessment']=state['last_backup_reassessment']
    if effect.get('retired_by_kind'):view['last_effect_by_kind']=effect['retired_by_kind']
    if effect.get('selection'):view['last_effect_selection']=effect['selection']
    if 'independently_checked_guests' in last:view['independently_checked_guests']=last['independently_checked_guests']
    if not state.get('intent') and state.get('next_check'):
        view['next_inventory_at']=state['next_check']
    if mode not in ('STALE','BACKOFF'):
        intent=state.get('intent') or {}
        guest=intent.get('guest')
        # Admission rechecked this guest and host pressure. An older completed
        # round remains visible but cannot hold a newly selected operation.
        newer_intent=(intent.get('selected_at') is not None and last.get('finished_at') is not None
                      and intent['selected_at']>last['finished_at'])
        if guest is not None:
            view['pending_guest']=guest
            view['pending_kind']=(intent.get('file') or {}).get('kind','journal')
        if last.get('backup_waits'):
            view['backup_waits']=last['backup_waits']
            view['confirmed_retirements_this_tick']=last.get('confirmed_retirements_this_tick')
            view['confirmed_retired_bytes_this_tick']=last.get('confirmed_retired_bytes_this_tick')
            if not newer_intent and (guest is None or str(guest) in last['backup_waits']) and last.get('status') in (
                    'WAIT_FOR_BACKUP','WAITING_HOST_HEADROOM','COOLDOWN','WAITING_PRIMARY_OWNER'):
                view['status']='WAIT_FOR_BACKUP'
        if (not newer_intent and last.get('status')=='SOURCE_UNAVAILABLE'
                and (guest is None or str(guest) in last.get('unavailable_sources',{}))):
            view['status']='SOURCE_UNAVAILABLE'
        if last.get('status')=='WAITING_HOST_HEADROOM':
            view['last_host_pressure']=last.get('full_avg10')
            if not newer_intent and guest is not None and str(guest) not in last.get('backup_waits',{}):
                view['status']='WAITING_HOST_HEADROOM'
        if last.get('unavailable_sources'):view['unavailable_sources']=last['unavailable_sources']
    alternatives=path.with_name('placement-status.json')
    if alternatives.exists():
        evidence=json.loads(read_regular(alternatives,32768))
        if (evidence.get('schema')=='omc-placement-alternatives/1' and evidence.get('pool_uuid')==binding['pool_uuid']
                and 0<=time.time()-evidence['observed_at']<=1800):
            view['placement_alternatives']=evidence
    return digest,view


def register_journal_owner(binding,path,apply):
    with locked(binding):
        state=read_claims(binding)
        digest,view=journal_owner(binding,path)
        if apply:
            state['journal_owner']={'path':str(path),'sha256':digest}
            atomic(ledger(binding),state)
        return {'status':'REGISTERED' if apply else 'PREVIEW','owner':view,'pool_uuid':binding['pool_uuid']}


def archive_route(pool):
    """Bind the physical observation to one archive owner and its current operation."""
    owners=pool.get('archive_owners',{})
    shortfall=resource_judgment.pool_data_shortfall(pool)
    owner=next(iter(owners.values())) if len(owners)==1 else {}
    phase=owner.get('status')
    operation=owner.get('operation')
    usable=bool(phase) and phase not in ('STALE','UNAVAILABLE') and not pool.get('recovery')
    resumable=phase in ('RUNNING','WAITING_OWNER','WAITING_MEMORY','WAITING_SOURCE','WAITING_DEPLOYMENT_REVALIDATION')
    pending=usable and resumable and isinstance(operation,str) and bool(re.fullmatch('[0-9a-f]{32}',operation))
    if (not usable or shortfall is None or (operation and not pending)):
        decision=resource_judgment.recovery_decision(None)
    else:
        decision=resource_judgment.recovery_decision(shortfall,pending=pending)
    route={'pool_uuid':pool['pool_uuid'],'pool_observed_at':pool.get('observed_at'),
           'owner_observed_at':owner.get('observed_at'),'owner_status':phase,
           'program_sha256':resource_judgment.compiled_program()[0],'decision':decision,
           'owner':None,'operation':operation,'retry_at':owner.get('retry_at')}
    if decision=='RECONCILE_SAME_OPERATION':
        # The watcher owns its lock, retry window, and operation ID. It alone
        # can resume or revalidate this receipt, including after pressure clears.
        route['owner']='primary_archive'
        secondary=pool.get('secondary_journal_owner') or {}
        if (shortfall and phase=='WAITING_DEPLOYMENT_REVALIDATION' and owner.get('deferred_scope')
                and secondary.get('registered_policy_sha256') and owner['retry_at']>time.time()):
            route['independent_review']={**owner['deferred_scope'],
                                         'secondary_policy_sha256':secondary['registered_policy_sha256']}
    elif decision=='EVALUATE_OWNER_STEP' and not operation and (
            phase=='NO_ELIGIBLE_DATA' or owner.get('gap_if_snapshot_fully_reclaimed_bytes',0)>0):
        secondary=pool.get('secondary_journal_owner') or {}
        if secondary and secondary.get('status')!='UNAVAILABLE':
            route['owner']='secondary_archive'
    return route


def status(catalog):
    pools = {}
    for name, node in catalog['nodes'].items():
        binding = node.get('physical_pool') or node.get('observed_pool')
        if binding is None:
            continue
        uid = binding['pool_uuid']
        if uid not in pools:
            try:
                state = read_claims(binding)
                view = assess(binding, 0, state)
                if 'journal_owner' in state:
                    try:
                        reg=state['journal_owner']
                        _,view['secondary_journal_owner']=journal_owner(binding,reg['path'],reg['sha256'])
                        view['secondary_journal_owner']['registered_policy_sha256']=reg['sha256']
                    except (OSError,ValueError,TypeError,KeyError) as error:
                        view['secondary_journal_owner']={'status':'UNAVAILABLE','reason':str(error)[:200]}
                if 'recovery' in state:
                    from .pool_recovery import validate_episode
                    validate_episode(state['recovery'])
                    view['recovery'] = dict(state['recovery'])
                    view['recovery'].pop('policy')
                view['status'] = 'PRESSURE' if view['reason'] else 'OBSERVED'
                if view['reason']:
                    view['next_action'] = ('INSPECT_POOL_METADATA' if view['reason'] == 'POOL_METADATA_PRESSURE'
                                           else 'RECONCILE_POOL_COMMITMENTS' if view['reason'] == 'POOL_ACCOUNTING_FULL'
                                           else 'POOL_OWNER_RECLAIM_OR_ADD_CAPACITY' if view['reclaim_to_ceiling_bytes']
                                           else 'PRESERVE_UNMANAGED_GROWTH_RESERVE' if view['background_reserve_bytes']
                                           else 'RECONCILE_POOL_COMMITMENTS')
                recovery = view.get('recovery')
                if recovery and recovery['phase'] != 'TARGET_REACHED':
                    view['status'] = ('RECOVERY_HELD' if recovery['phase'] in
                                      {'NO_PROGRESS','CAPACITY_CHANGED','BUDGET_REACHED','NO_CANDIDATE'}
                                      else 'RECOVERY_PENDING')
                    view['next_action'] = {
                        'INTENT':'CHECK_SAME_OWNER_OPERATION',
                        'AWAITING_SAMPLE':'WAIT_FOR_FRESH_PHYSICAL_SAMPLE',
                        'NO_CANDIDATE':'CHECK_FOR_NEW_ELIGIBLE_WORK',
                        'DEFERRED':'WAIT_FOR_OWNER_HEADROOM',
                        'NEW_CANDIDATE':'RECHECK_OWNER_ADMISSION',
                        'NO_PROGRESS':'REVIEW_PHYSICAL_RECLAIM',
                        'BUDGET_REACHED':'REVIEW_RECOVERY_BUDGET',
                        'CAPACITY_CHANGED':'REVIEW_POOL_CAPACITY_CHANGE',
                    }[recovery['phase']]
            except (OSError, ValueError, KeyError, TypeError) as error:
                view = {'status':'UNAVAILABLE', 'reason':str(error)[:200]}
            pools[uid] = {**view, 'pool_uuid':uid, 'nodes':[]}
        if 'observed_pool' in node:
            pools[uid].setdefault('observers',[]).append(name)
            if node.get('archive_watch_policy'):
                try:
                    owner = archive_observation(binding,node['archive_watch_policy'])
                    pool = pools[uid]
                    remaining = owner.get('remaining_snapshot_allocated_bytes')
                    if (remaining is not None and pool.get('reason') == 'POOL_DISK_HEADROOM'
                            and pool.get('observed_at',0) > owner['finished_at']):
                        # Source allocation is an optimistic scenario, never an admission credit.
                        gap = max(0, pool['reclaim_to_ceiling_bytes'] - remaining)
                        owner['gap_if_snapshot_fully_reclaimed_bytes'] = gap
                        if gap:
                            owner['capacity_action'] = 'PLACE_NEW_WRITES_ELSEWHERE_AND_FIND_ADDITIONAL_CAPACITY'
                except (OSError,ValueError,KeyError,TypeError) as error:
                    owner = {'status':'UNAVAILABLE','reason':str(error)[:160]}
                pools[uid].setdefault('archive_owners',{})[name] = owner
        else:
            pools[uid]['nodes'].append(name)
    for pool in pools.values():
        owners = list(pool.get('archive_owners', {}).values())
        if (pool['status'] == 'PRESSURE' and pool.get('reason') == 'POOL_DISK_HEADROOM'
                and len(owners) == 1 and not pool.get('recovery')):
            only = owners[0]
            if only.get('capacity_action'):
                pool['next_action'] = only['capacity_action']
            elif only.get('status') == 'NO_ELIGIBLE_DATA':
                pool['next_action'] = 'NO_ELIGIBLE_ARCHIVE_DATA_FIND_ADDITIONAL_CAPACITY'
            if (only.get('capacity_action') or only.get('status')=='NO_ELIGIBLE_DATA') and pool.get('secondary_journal_owner'):
                mode=pool['secondary_journal_owner']['status']
                pool['next_action']={
                    'NO_ARCHIVED_SEGMENTS':'QUALIFY_ANOTHER_STORAGE_TIER_OR_ADD_CAPACITY',
                    'BACKOFF':'RECHECK_SECONDARY_OWNER_AFTER_BACKOFF','UNAVAILABLE':'INSPECT_SECONDARY_OWNER',
                    'WAIT_FOR_BACKUP':'WAIT_FOR_BACKUP','SOURCE_UNAVAILABLE':'INSPECT_SECONDARY_OWNER',
                    'MEASURED':'CONTINUE_VERIFIED_SECONDARY_RECLAIM','PRESERVED_INELIGIBLE_JOURNAL':'RECHECK_ELIGIBLE_JOURNALS',
                    'STALE':'REFRESH_SECONDARY_OWNER_EVIDENCE','NO_NET_DECREASE':'RECHECK_PHYSICAL_EFFECT_AFTER_COOLDOWN',
                    'INTENT_PENDING':'RECONCILE_SAME_SECONDARY_ARCHIVE_OPERATION',
                    'WAITING_HOST_HEADROOM':'WAIT_FOR_HOST_IO_OR_MEMORY_HEADROOM'
                }.get(mode,'RECHECK_SECONDARY_OWNER_STATUS')
        if owners:
            route=pool['archive_route']=archive_route(pool)
            if pool.get('status')=='PRESSURE' and route['owner']=='primary_archive':
                pool['next_action']=route['decision']
    return {'pools':pools, 'status':('UNREGISTERED' if not pools else
            'DEGRADED' if any(p['status'] != 'OBSERVED' for p in pools.values()) else 'OBSERVED')}
