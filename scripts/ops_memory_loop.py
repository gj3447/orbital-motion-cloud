"""Bounded memory feedback component for the existing OMC operations loop.

Only existing registered targets or explicitly selected native managed jobs are
eligible. Observed decreases are not causal proof. Never changes memory limits,
swap policy, native admission thresholds, or another project's reservations.
"""
from contextlib import contextmanager
from . import memory_checkpoint, resource_judgment
import fcntl
import json
import math
import os
from pathlib import Path
import subprocess
import time
import uuid

MIB=1024**2
ROOT=Path(__file__).resolve().parents[1]
TERMINAL={'STOPPED_NO_PROGRESS','STOPPED_GUARD','STOPPED_UNCERTAIN','STOPPED_POLICY_CHANGE','BUDGET_REACHED'}
# Diagnostic freshness only; never an admission or reclaim authorization TTL.
STATE_MAX_AGE_SECONDS = 600
NO_TARGET_STOP = 'Three pressure observations without eligible registered cache'
MAX_AVAILABILITY_RECOVERIES = 8


def require(ok,message):
    if not ok:raise ValueError(message)


def validate_record(state):
    require(isinstance(state, dict) and state.get('schema') in ('omc-memory-feedback/1','omc-memory-feedback/2'),
            'Unknown memory feedback state')
    status = state.get('status')
    require(isinstance(status, str) and status in TERMINAL | {'READY', 'OBSERVED', 'APPLYING'},
            'Unknown memory feedback status')
    for key in ('actions', 'requested_bytes'):
        require(type(state.get(key)) is int and state[key] >= 0, 'Invalid feedback counter: ' + key)
    return status


def inspect_state(config, *, at=None):
    """Read the registered feedback record without starting or resetting a loop."""
    from . import ops
    policy = config.get('memory_loop', {})
    result = {'status': 'DISABLED', 'freshness': 'UNKNOWN',
              'basis': 'PERSISTED_FEEDBACK_STATE_NOT_PROCESS_LIVENESS',
              'max_age_seconds': STATE_MAX_AGE_SECONDS}
    if not isinstance(policy, dict):
        return {**result, 'status': 'UNAVAILABLE', 'reason': 'Invalid memory feedback policy'}
    if policy.get('enabled') is not True:
        return result
    path = policy.get('state_path')
    if not path:
        return {**result, 'status': 'STATE_NOT_REGISTERED',
                'reason': 'Register memory_loop.state_path to inspect the selected feedback run'}
    result.update(status='UNAVAILABLE')
    try:
        require(isinstance(path, str), 'Feedback state path must be a string')
        result['state_path'] = path
        state = memory_checkpoint.read(config, Path(path))
        status = validate_record(state)
        policy_sha = ops.digest({'policy': policy, 'targets': config.get('memory_targets', {})})
        result.update(record_status=status, actions=state['actions'], requested_bytes=state['requested_bytes'],
                      decision=state.get('decision'), pending_intent=bool(state.get('intent')) or status == 'APPLYING',
                      policy_matches=state.get('config_digest') == policy_sha)
        if state.get('availability_recovery'):
            result['availability_recovery'] = state['availability_recovery']
        stamp = state.get('observed_at_epoch')
        at = time.time() if at is None else at
        require(type(at) in (int, float) and math.isfinite(at), 'Invalid inspection time')
        require(type(stamp) in (int, float) and math.isfinite(stamp) and 0 <= stamp <= at,
                'Missing, invalid or future feedback observation time')
        age = at - stamp
        result.update(observed_at_epoch=stamp, age_seconds=age,
                      freshness='FRESH' if age <= STATE_MAX_AGE_SECONDS else 'STALE')
        # Keep the stop reason visible even when its observation has aged out or
        # the policy changed. Reading this record never reconciles its intent.
        if status in TERMINAL or status == 'APPLYING':
            result['status'] = status
        elif not result['policy_matches']:
            result['status'] = 'POLICY_CHANGED'
        else:
            result['status'] = status if result['freshness'] == 'FRESH' else 'STALE'
    except (OSError, ValueError, KeyError, TypeError) as error:
        result.update(status='UNAVAILABLE', reason=str(error)[:240])
    return result


def validate(policy):
    require(policy.get('enabled') is True,'Memory feedback is not enabled')
    for key,low,high in [('max_actions',1,32),('max_total_reclaim_bytes',1,2*1024**3),
                         ('cooldown_seconds',30,300),('min_effect_bytes',1,MIB)]:
        require(type(policy.get(key)) is int and low<=policy[key]<=high,'Invalid memory policy: '+key)
    for key in ('max_memory_psi_percent','max_io_psi_percent','max_refault_ratio'):
        n=policy.get(key);require(type(n) in (int,float) and math.isfinite(n) and 0<=n<=100,'Invalid pressure policy: '+key)
    require(isinstance(policy.get('targets',[]),list) and len(policy.get('targets',[]))<=16,'Memory target bound')
    selectors=policy.get('managed_projects',[])
    require(isinstance(selectors,list) and len(selectors)<=4,'Managed target selector bound')
    for row in selectors:
        require(isinstance(row.get('project_id'),str) and len(row['project_id'])==20,'Explicit managed project ID required')
        require(isinstance(row.get('labels'),list) and 1<=len(row['labels'])<=4 and all(isinstance(x,str) and x for x in row['labels']),'Explicit managed job labels required')
        require(type(row.get('max_reclaim_bytes')) is int and 0<row['max_reclaim_bytes']<=256*MIB,'Managed reclaim action bound')
        require(type(row.get('protected_bytes')) is int and row['protected_bytes']>=0,'Managed protected floor required')
    require(policy.get('targets') or selectors,'No memory targets selected')


def native_guard():
    path=Path.home()/'.local/bin/storage-guard'
    result=subprocess.run([str(path),'jobs'],capture_output=True,text=True,timeout=15,check=True)
    require(len(result.stdout)<=2*1024**2,'Native admission observation bound')
    value=json.loads(result.stdout)
    require(value.get('schema')=='storage-jobs/v1' and value.get('owner')=='gj3447/ORCA_SETTING/storage','Unexpected admission owner')
    require(0<=time.time()-value['observed_epoch']<=30,'Stale admission observation')
    head=value['resource_headroom']
    require(type(head['available_memory_bytes']) is int and head['available_memory_bytes']>=0,'Unknown effective headroom')
    require(type(head['limits']['min_available_memory_bytes']) is int and head['limits']['min_available_memory_bytes']>0,'Unknown admission reserve')
    return value


def init_epoch():
    # In an LXC, CLOCK_BOOTTIME can start at the host boot; PID 1 start ticks
    # distinguish the lifetime of the guest owner from the host's uptime.
    name=Path('/proc/1/comm').read_text().strip()
    require(name in {'systemd','init'},'Cannot identify the native init lifetime')
    boot=int(next(line.split()[1] for line in Path('/proc/stat').read_text().splitlines() if line.startswith('btime ')))
    require(abs(time.time()-time.clock_gettime(time.CLOCK_BOOTTIME)-boot)<3,'Inconsistent native boot clocks')
    ticks=int(Path('/proc/1/stat').read_text().rsplit(')',1)[1].split()[19])
    return boot+ticks/os.sysconf('SC_CLK_TCK')


def separate_owner_admission(config, path, *, guard_reader=None, init_reader=None):
    """A pre-restart loss can hold kernel reclaim while separately budgeted owners resume."""
    import stat
    try:
        path=Path(path)
        require(str(path)==config['memory_loop'].get('state_path') and path.resolve()==path,
                'Feedback state must be the registered direct path')
        info=path.lstat()
        require(stat.S_ISREG(info.st_mode) and info.st_uid==os.geteuid() and not info.st_mode&0o077,
                'Unexpected feedback record owner')
        anchor,replica=memory_checkpoint.paths(config,path)
        require(not any(os.path.lexists(p) for p in (anchor,replica,memory_checkpoint.other_slot(replica))),
                'Checkpointed effect history requires its own reconciliation')
        started=(init_reader or init_epoch)()
        require(0 < max(info.st_ctime,info.st_mtime)+2 < started <= time.time(),
                'Current runtime may still own the prior effect')
        guard=(guard_reader or native_guard)()
        head=guard['resource_headroom']
        require(guard['owner']=='gj3447/ORCA_SETTING/storage' and 0<=time.time()-guard['observed_epoch']<=30
                and head['blockers']==[] and head['available_memory_bytes']>=head['limits']['min_available_memory_bytes'],
                'Fresh healthy native admission required')
        require(not eligible_targets(config,guard),'Current registered reclaim target overlaps')
        return {'status':'INDEPENDENT_OWNERS_READY','kernel_reclaim':'HOLD_UNKNOWN_BUDGET',
                'guest_init_epoch':started,'owner_observed_epoch':guard['observed_epoch'],
                'available_memory_bytes':head['available_memory_bytes']}
    except (OSError,ValueError,KeyError,IndexError,TypeError,StopIteration,subprocess.SubprocessError) as error:
        return {'status':'HOLD','kernel_reclaim':'HOLD_UNKNOWN_BUDGET','reason':str(error)[:240]}


def _pressure(raw):
    result={}
    for line in raw.splitlines():
        kind,*fields=line.split();values=dict(x.split('=',1) for x in fields)
        mean=float(values['avg10']);total=int(values['total'])
        require(math.isfinite(mean) and 0<=mean<=100 and total>=0,'Invalid PSI observation')
        result[kind]={'avg10':mean,'total_us':total}
    require('some' in result and 'full' in result,'Incomplete PSI observation')
    return result


def observe_target(target):
    boot=Path('/proc/sys/kernel/random/boot_id').read_text().strip()
    require(target['boot_id']==boot,'Memory target boot changed')
    p=Path(target['cgroup']);require(p.is_absolute() and p.resolve()==p and p.is_relative_to('/sys/fs/cgroup') and p!=Path('/sys/fs/cgroup'),'Exact non-root memory target required')
    fd=os.open(p,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
    try:
        require(os.fstat(fd).st_ino==target['inode'],'Memory target recreated')
        def read(name):
            with os.fdopen(os.open(name,os.O_RDONLY|os.O_NOFOLLOW,dir_fd=fd)) as stream:
                text=stream.read(65537);require(len(text)<=65536,'Cgroup observation bound');return text
        current=int(read('memory.current'));stats=dict((k,int(v)) for k,v in (line.split() for line in read('memory.stat').splitlines()))
        require(all(k in stats for k in ('anon','file','inactive_file','shmem','file_dirty','file_writeback','workingset_refault_file')),'Incomplete file-cache observation')
        require(current>=0 and all(v>=0 for v in stats.values()),'Negative cgroup accounting')
        clean=max(0,min(stats['inactive_file'],stats['file']-stats['shmem'])-stats['file_dirty']-stats['file_writeback'])
        return {'observed_at_epoch':time.time(),'current_bytes':current,'file_bytes':stats['file'],
                'clean_cold_estimate_bytes':clean,'refault_pages':stats['workingset_refault_file'],
                'memory_psi':_pressure(read('memory.pressure')),'io_psi':_pressure(read('io.pressure')),
                'swap_current_bytes':int(read('memory.swap.current')),
                'events':dict((k,int(v)) for k,v in (line.split() for line in read('memory.events').splitlines())),
                'writable':os.access(p/'memory.reclaim',os.W_OK),'boot_id':boot,'inode':target['inode']}
    finally:os.close(fd)


def eligible_targets(config,guard):
    policy=config['memory_loop'];out={}
    for name in policy.get('targets',[]):
        require(name in config.get('memory_targets',{}),'Unregistered memory target: '+name)
        target=dict(config['memory_targets'][name])
        if target.get('expires_at_epoch') is not None:
            require(type(target['expires_at_epoch']) in (int,float) and math.isfinite(target['expires_at_epoch']),'Invalid target expiry')
            if time.time()>=target['expires_at_epoch']:continue
        out[name]=target
    boot=Path('/proc/sys/kernel/random/boot_id').read_text().strip()
    for selector in policy.get('managed_projects',[]):
        for lease in guard.get('leases',[]):
            if lease.get('project')!=selector['project_id'] or lease.get('label') not in selector['labels']:continue
            if lease.get('supervisor_state')!='LIVE' or not lease.get('child_pid'):continue
            pid=int(lease['child_pid'])
            try:
                raw=Path(f'/proc/{pid}/cgroup').read_text().strip()
                require(raw.startswith('0::') and '\n' not in raw,'Unknown worker cgroup hierarchy')
                path=Path('/sys/fs/cgroup')/raw[3:].lstrip('/')
                require(path.name=='omc-managed-'+lease['id']+'.scope','Worker does not belong to its native reservation')
                require(path.resolve()==path,'Managed cgroup symlink')
                out['managed:'+lease['id']]={'allow_reclaim':True,'cgroup':str(path),'inode':path.stat().st_ino,
                    'boot_id':boot,'max_reclaim_bytes':selector['max_reclaim_bytes'],'protected_bytes':selector['protected_bytes'],
                    'lease_id':lease['id'],'child_pid':pid,'project_id':selector['project_id'],'job_label':lease['label']}
            except FileNotFoundError:continue # Normal completion is not an eligible target.
    require(len(out)<=16,'Combined memory target bound')
    return out


def choose(policy,guard,targets,observations,*,at=None):
    at=time.time() if at is None else at
    return resource_judgment.choose_memory(policy, guard, targets, observations, at)


def reconsider_availability(config,state,*,apply,guard_reader,observer,at=None):
    """Reobserve a no-candidate pause; never retry a failed/uncertain actuator.

    The existing supervisor supplies the cadence. Recovery needs a full cooldown
    of fresh healthy headroom or the same newly eligible target. It only arms the
    next normal step, which must repeat all native checks before any kernel write.
    No target renewal, new coordinator, limit change or budget reset occurs here.
    """
    policy=config['memory_loop']
    if (state.get('decision',{}).get('reason')!=NO_TARGET_STOP or
            state.get('no_progress')!=0 or state.get('intent') or state.get('postcheck_pending')):
        return
    for key in ('actions','requested_bytes','availability_recoveries'):
        value=state.get(key,0)
        require(type(value) is int and value>=0,'Invalid recovery counter: '+key)
    if (state['actions']>=policy['max_actions'] or
            state['requested_bytes']>=policy['max_total_reclaim_bytes'] or
            state.get('availability_recoveries',0)>=MAX_AVAILABILITY_RECOVERIES):
        return
    guard=guard_reader()
    targets=eligible_targets(config,guard);observations={}
    for name,target in list(targets.items()):
        try:observations[name]=observer(target)
        except FileNotFoundError:
            if not target.get('lease_id'):raise
            del targets[name]
    now=time.time() if at is None else at
    require(guard.get('owner')=='gj3447/ORCA_SETTING/storage' and
            type(guard.get('observed_epoch')) in (int,float) and
            0<=now-guard['observed_epoch']<=30,'Fresh native owner observation required for recovery')
    plan=choose(policy,guard,targets,observations,at=now)
    reason=plan.get('reason')
    ready=reason=='ADMISSION_MEMORY_HEALTHY' or plan.get('action')=='RECLAIM'
    # CPU/load refusal is not recovery of the complete native admission condition.
    if reason=='ADMISSION_MEMORY_HEALTHY' and guard['resource_headroom'].get('blockers'):
        ready=False;reason='OTHER_RESOURCE_PRESSURE'
    from . import ops
    basis=ops.digest({'reason':reason,'target':targets.get(plan.get('workload'))})
    previous=state.get('availability_recovery',{})
    first=previous.get('first_observed_at_epoch')
    continuous=(ready and previous.get('basis')==basis and
                previous.get('status')=='OBSERVING' and
                type(first) in (int,float) and 0<=now-first and
                0<now-previous.get('observed_at_epoch',now)<=2*policy['cooldown_seconds'])
    recovery={'status':'OBSERVING' if ready else 'WAITING','reason':reason,'basis':basis,
              'observed_at_epoch':now,'first_observed_at_epoch':first if continuous else now,
              'stable_seconds':now-first if continuous else 0,
              'required_seconds':policy['cooldown_seconds']}
    state.update(availability_recovery=recovery,observed_at_epoch=now,
                 headroom=guard['resource_headroom'],targets_observed=observations,
                 owner_observation={k:guard.get(k) for k in ('owner','observed_epoch','config_sha256','implementation_sha256')})
    if apply and continuous and recovery['stable_seconds']>=policy['cooldown_seconds']:
        state['availability_recoveries']=state.get('availability_recoveries',0)+1
        state.update(status='OBSERVED',blocked_observations=0,
                     decision={'action':'HOLD','reason':'AVAILABILITY_RECOVERED_RECHECK_BEFORE_EFFECT'})
        recovery['status']='REARMED'
        state['history']=(state.get('history',[])+[{'epoch':now,'status':state['status'],
            'decision':state['decision'],'operation_id':None,'outcome':None,
            'recovered_from':{'status':'STOPPED_NO_PROGRESS','reason':NO_TARGET_STOP}}])[-64:]


def completed_receipt(lease_id):
    from .ops_memory_work import native_registry, private_json
    root=Path(native_registry()['path'])
    value=private_json(root/'receipts'/f'{lease_id}.json')
    require(value.get('schema')=='storage-job-receipt/v1' and value.get('id')==lease_id,
            'Exact native completion receipt required')
    return value


def review_completed_target(config,state_path,expected_sha256,*,apply=False,
                            guard_reader=native_guard,receipt_reader=completed_receipt):
    """Explicitly reconcile an acknowledged IO-only stop after its job finished.

    Never rearm unknown effects, OOM, swap growth, policy drift or spent budgets.
    The native receipt is required: absence from the active list is insufficient.
    No kernel request occurs and all cumulative counters remain unchanged.
    """
    from . import ops
    policy=config['memory_loop'];validate(policy);path=Path(state_path)
    with ops.memory_coordinator(apply),path.with_suffix('.lock').open('a') as mutex:
        fcntl.flock(mutex,fcntl.LOCK_EX|fcntl.LOCK_NB)
        require(path.is_file() and not path.is_symlink() and path.stat().st_size<=ops.LIMIT,'Existing feedback state required')
        raw=path.read_bytes()
        require(ops.hashlib.sha256(raw).hexdigest()==expected_sha256,'Feedback state changed before review')
        state=json.loads(raw)
        require(state == memory_checkpoint.read(config, path), "Reviewed memory state differs from its committed checkpoint")
        require(state.get('schema') in ('omc-memory-feedback/1','omc-memory-feedback/2') and state.get('status')=='STOPPED_GUARD' and
                state.get('decision',{}).get('reason')=='Post-reclaim pressure/refault/OOM guard' and
                not state.get('intent') and state.get('no_progress')==0,'Only acknowledged delayed pressure stops can be reviewed')
        require(state.get('config_digest')==ops.digest({'policy':policy,'targets':config.get('memory_targets',{})}),
                'Feedback policy changed')
        require(0<state['actions']<policy['max_actions'] and 0<state['requested_bytes']<policy['max_total_reclaim_bytes'],
                'Original budget exhausted')
        outcome=state.get('outcome',{})
        require(outcome.get('native',{}).get('status') in ('REQUESTED','PARTIAL_EAGAIN') and
                outcome.get('violations')==[],'Uncertain or immediately unsafe reclaim cannot be rearmed')
        name=state.get('last_workload','');require(name.startswith('managed:'),'Only terminated registered jobs supported')
        lease_id=name.removeprefix('managed:')
        require(len(lease_id)==32 and all(c in '0123456789abcdef' for c in lease_id),'Invalid lease identity')
        before=state['last_after'];after=state['targets_observed'][name]
        require((before['boot_id'],before['inode'])==(after['boot_id'],after['inode']),'Stopped target changed')
        require(after['swap_current_bytes']==before['swap_current_bytes'] and
                all(after['events'].get(k,0)==before['events'].get(k,0) for k in ('oom','oom_kill','oom_group_kill','low')) and
                after['refault_pages']==before['refault_pages'] and
                after['memory_psi']['some']['avg10']<=policy['max_memory_psi_percent'] and
                after['io_psi']['some']['avg10']>policy['max_io_psi_percent'],
                'Only IO pressure without swap/refault/OOM/protection change is eligible')
        receipt=receipt_reader(lease_id);guard=guard_reader()
        require(guard.get('owner')=='gj3447/ORCA_SETTING/storage' and
                0<=time.time()-guard['observed_epoch']<=30,'Fresh native observation required')
        require(receipt.get('id')==lease_id and receipt.get('exit_code')==0 and receipt.get('finished_at') and
                receipt.get('boot_id')==before['boot_id'] and receipt.get('scope_unit')==f'omc-managed-{lease_id}.scope',
                'Native job did not finish successfully with the original identity')
        require(any(s['project_id']==receipt.get('project') and receipt.get('label') in s['labels']
                    for s in policy.get('managed_projects',[])),'Original target is outside current owner selection')
        require(not any(x.get('id')==lease_id for x in guard.get('leases',[])), 'Native lease still exists')
        head=guard['resource_headroom']
        require(head['available_memory_bytes']>=head['limits']['min_available_memory_bytes'],
                'Current memory admission has not recovered')
        review={'at':time.time(),'previous_state_sha256':expected_sha256,
                'reason':'IO-only stop; exact original native job completed and released; current memory headroom recovered',
                'lease_id':lease_id,'native_finished_at':receipt['finished_at'],
                'previous_status':state['status'],'previous_decision':state['decision'],
                'kernel_effect':False,'budget_reset':False}
        reviews=state.get('owner_reviews',[]);require(len(reviews)<8,'Owner review budget reached')
        if apply:
            require(path.read_bytes()==raw,'Feedback changed during review')
            state.update(status='OBSERVED',postcheck_pending=False,observed_at_epoch=review['at'],
                         decision={'action':'HOLD','reason':'COMPLETED_TARGET_REVIEWED_RECHECK_BEFORE_EFFECT'},
                         owner_reviews=reviews+[review])
            state['history']=(state.get('history',[])+[{'epoch':review['at'],'status':state['status'],
                'decision':state['decision'],'operation_id':None,'outcome':None,'review':review}])[-64:]
            memory_checkpoint.write(config,path,state)
        return {'status':'REVIEWED' if apply else 'REVIEW_ELIGIBLE','review':review,
                'actions':state['actions'],'requested_bytes':state['requested_bytes'],'state_changed':apply}


@contextmanager
def feedback_lock(path):
    # Its presence distinguishes a new session from a missing prior ledger.
    lock_path = path.with_suffix('.lock')
    try:
        mutex = lock_path.open('x')
        first_use = True
    except FileExistsError:
        mutex = lock_path.open('a')
        first_use = False
    with mutex:
        fcntl.flock(mutex, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield first_use


def step(config,state_path,*,apply=False,guard_reader=native_guard,observer=observe_target,actuator=None,at=None,deadline=None):
    try:
        return _step(config,state_path,apply=apply,guard_reader=guard_reader,observer=observer,
                     actuator=actuator,at=at,deadline=deadline)
    except memory_checkpoint.CheckpointUnavailable as error:
        return {'status':'UNAVAILABLE','decision':{'action':'HOLD','reason':'MEMORY_FEEDBACK_CHECKPOINT_UNAVAILABLE'},
                'detail':str(error)}


def _step(config,state_path,*,apply,guard_reader,observer,actuator,at,deadline):
    from . import ops
    policy=config.get('memory_loop',{})
    if policy.get('enabled') is not True:return {'status':'DISABLED','decision':{'action':'HOLD','reason':'MEMORY_LOOP_DISABLED'}}
    validate(policy);fixed_time=at;at=time.time() if at is None else at
    require(type(at) in (int,float) and math.isfinite(at),'Finite observation time required')
    path=Path(state_path);path.parent.mkdir(parents=True,exist_ok=True)
    with ops.memory_coordinator(apply), feedback_lock(path) as first_use:
        try:
            cursor, replica = memory_checkpoint.paths(config, path)
            if first_use and not any(os.path.lexists(p) for p in (path,cursor,replica,memory_checkpoint.other_slot(replica))):
                state = {'schema':'omc-memory-feedback/1','status':'READY','actions':0,'requested_bytes':0,
                         'no_progress':0,'history':[],'session_id':uuid.uuid4().hex}
            else:
                state = memory_checkpoint.read(config, Path(path))
                status = validate_record(state)
                if status in {'READY', 'OBSERVED'}:
                    require(isinstance(state.get('session_id'), str) and state['session_id'] and
                            type(state.get('no_progress')) is int and state['no_progress'] >= 0 and
                            isinstance(state.get('history'), list) and not state.get('intent'),
                            'Incomplete or ambiguous memory feedback history')
                if status in TERMINAL:
                    require(isinstance(state.get('decision'), dict) and
                            isinstance(state['decision'].get('action'), str), 'Missing terminal memory decision')
        except (OSError, ValueError, TypeError) as error:
            return {'status':'UNAVAILABLE','decision':{'action':'HOLD','reason':'MEMORY_FEEDBACK_STATE_UNAVAILABLE'},
                    'detail':str(error)[:240]}
        policy_sha=ops.digest({'policy':policy,'targets':config.get('memory_targets',{})})
        if state.get('status')=='APPLYING':state.update(status='STOPPED_UNCERTAIN',decision={'action':'HOLD','reason':'Prior reclaim result unknown; reconcile before another request'})
        if state.get('config_digest',policy_sha)!=policy_sha:state.update(status='STOPPED_POLICY_CHANGE',decision={'action':'HOLD','reason':'Memory policy changed; start a reviewed new state'})
        if state['status'] in TERMINAL:
            if state['status']=='STOPPED_NO_PROGRESS':
                try:reconsider_availability(config,state,apply=apply,guard_reader=guard_reader,
                                            observer=observer,at=fixed_time)
                except (OSError,ValueError,KeyError,TypeError,subprocess.SubprocessError) as error:
                    state['availability_recovery']={'status':'BLOCKED','reason':str(error)[:240]}
            memory_checkpoint.write(config,path,state);return state
        state['config_digest']=policy_sha
        step_operation=None
        try:
            guard=guard_reader();targets=eligible_targets(config,guard);observations={}
            for name,target in list(targets.items()):
                try:observations[name]=observer(target)
                except FileNotFoundError:
                    if not target.get('lease_id'):raise
                    del targets[name]
            plan=choose(policy,guard,targets,observations,at=at if fixed_time is not None else time.time())
            state.update(observed_at_epoch=at,headroom=guard['resource_headroom'],decision=plan,status='OBSERVED',
                         owner_observation={k:guard.get(k) for k in ('owner','observed_epoch','config_sha256','implementation_sha256')},
                         targets_observed=observations)
            state['blocked_observations']=state.get('blocked_observations',0)+1 if plan.get('reason')=='NO_ELIGIBLE_REGISTERED_CACHE' else 0
            if state['blocked_observations']>=3:
                state.update(status='STOPPED_NO_PROGRESS',decision={'action':'HOLD','reason':NO_TARGET_STOP})
            if state.get('postcheck_pending') and state.get('last_after'):
                last=state['last_after'];name=state.get('last_workload');o=observations.get(name)
                if o and at-state.get('last_action_at_epoch',0)<=2*policy['cooldown_seconds'] and (o['boot_id'],o['inode'])==(last['boot_id'],last['inode']):
                    pages=max(1,state.get('last_request_bytes',0)//4096)
                    delayed_guard=(o['memory_psi']['some']['avg10']>policy['max_memory_psi_percent'] or o['io_psi']['some']['avg10']>policy['max_io_psi_percent'] or o.get('swap_current_bytes',0)>last.get('swap_current_bytes',0) or any(o['events'].get(k,0)>last['events'].get(k,0) for k in ('oom','oom_kill')))
                    if delayed_guard or o['refault_pages']-last['refault_pages']>pages*policy['max_refault_ratio']:
                        state.update(status='STOPPED_GUARD',decision={'action':'HOLD','reason':'Post-reclaim pressure/refault/OOM guard'});memory_checkpoint.write(config,path,state);return state
                state['postcheck_pending']=False
            if plan['action']=='RECLAIM' and apply:
                if at-state.get('last_action_at_epoch',0)<policy['cooldown_seconds']:
                    state['decision']={'action':'HOLD','reason':'COOLDOWN'}
                elif state['actions']>=policy['max_actions'] or state['requested_bytes']+plan['bytes']>policy['max_total_reclaim_bytes']:
                    state.update(status='BUDGET_REACHED',decision={'action':'HOLD','reason':'Memory feedback action budget exhausted'})
                else:
                    name=plan['workload'];before=observations[name];target={**targets[name],'protected_bytes':plan['protected_bytes']}
                    # Re-resolve the owner's lease and physical identity immediately before effect.
                    fresh=guard_reader();fresh_targets=eligible_targets(config,fresh)
                    if name not in fresh_targets and target.get('lease_id'):
                        state['decision']={'action':'HOLD','reason':'NATIVE_JOB_COMPLETED'};memory_checkpoint.write(config,path,state);return state
                    require(name in fresh_targets and fresh_targets[name]==targets[name],'Memory owner/target changed before effect')
                    check=observer(target)
                    fresh_plan=choose(policy,fresh,{name:target},{name:check},at=at if fixed_time is not None else time.time())
                    if fresh_plan.get('action')!='RECLAIM':
                        state['decision']=fresh_plan;memory_checkpoint.write(config,path,state);return state
                    plan['bytes']=min(plan['bytes'],fresh_plan['bytes']);target['protected_bytes']=max(target['protected_bytes'],fresh_plan['protected_bytes']);before=check
                    require(deadline is None or time.monotonic()<deadline,'Memory step deadline reached before effect')
                    operation=state['session_id']+':'+str(state['actions']+1);step_operation=operation
                    state.update(status='APPLYING',intent={'operation_id':operation,'workload':name,'target':target,'bytes':plan['bytes'],'observed_at_epoch':at},
                                 actions=state['actions']+1,requested_bytes=state['requested_bytes']+plan['bytes'])
                    memory_checkpoint.write(config,path,state) # Charge intent before the non-idempotent kernel write.
                    memory_checkpoint.claim_effect(config,path,state)
                    result=(actuator or ops.reclaim)({**config,'memory_targets':{name:target}},name,plan['bytes'])
                    require(result.get('schema')=='omc-memory-reclaim/1' and result.get('status') in ('REQUESTED','PARTIAL_EAGAIN'),'Unknown native reclaim result')
                    after=observer(target);decrease=max(0,before['file_bytes']-after['file_bytes'])
                    violations=[]
                    if after['current_bytes']<target['protected_bytes']:violations.append('Protected floor crossed')
                    if after['memory_psi']['some']['avg10']>policy['max_memory_psi_percent']:violations.append('Memory PSI guard')
                    if after['io_psi']['some']['avg10']>policy['max_io_psi_percent']:violations.append('IO PSI guard')
                    if any(after['events'].get(k,0)>before['events'].get(k,0) for k in ('oom','oom_kill')):violations.append('OOM event')
                    if after.get('swap_current_bytes',0)>before.get('swap_current_bytes',0):violations.append('Swap usage increased')
                    state['no_progress']=0 if decrease>=policy['min_effect_bytes'] else state['no_progress']+1
                    state.update(status='STOPPED_GUARD' if violations else 'STOPPED_NO_PROGRESS' if state['no_progress']>=3 else 'OBSERVED',
                                 last_action_at_epoch=at,last_operation_id=operation,postcheck_pending=True,last_after=after,last_workload=name,last_request_bytes=plan['bytes'],
                                 outcome={'native':result,'file_decrease_bytes':decrease,'violations':violations,'causality':'NOT_ESTABLISHED_CONCURRENT_ACCOUNTING'})
                    state.pop('intent',None)
            state['history']=(state['history']+[{'epoch':at,'status':state['status'],'decision':state['decision'],'operation_id':step_operation,
                                                 'outcome':state.get('outcome') if step_operation else None}])[-64:]
            memory_checkpoint.write(config,path,state);return state
        except memory_checkpoint.CheckpointUnavailable:
            raise
        except (OSError,ValueError,KeyError,TypeError,subprocess.SubprocessError) as error:
            # An ambiguous write is never retried from a fresh observation alone.
            uncertain=state.get('status')=='APPLYING'
            state.update(status='STOPPED_UNCERTAIN' if uncertain else 'STOPPED_GUARD',decision={'action':'HOLD','reason':str(error)[:400]})
            memory_checkpoint.write(config,path,state);return state
