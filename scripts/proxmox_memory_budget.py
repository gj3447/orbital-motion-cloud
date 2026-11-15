#!/usr/bin/env python3
"""Apply the owner-selected aggregate LXC memory budget without restarting guests.

Reads current Proxmox VM allocations (not snapshot sections) and refuses a budget
that consumes the host reserve. Optional bounded cache recovery writes only the
owner's aggregate LXC memory.reclaim with swappiness=0; it never changes limits.
"""
import argparse
import errno
import hashlib
import json
import math
import os
from pathlib import Path
import time
import uuid

GIB = 1024 ** 3
MIB = 1024 ** 2
STATE_ROOT = Path('/var/lib/omc-memory-budget')


def require(ok, message):
    if not ok: raise ValueError(message)


def save(path, value):
    path = Path(path)
    temp = path.with_name(path.name+'.'+uuid.uuid4().hex)
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, 'w') as stream:
        json.dump(value, stream, sort_keys=True, allow_nan=False)
        stream.flush(); os.fsync(stream.fileno())
    temp.replace(path)


def pressure(raw):
    rows = {}
    for line in raw.splitlines():
        kind, *parts = line.split()
        value = float(dict(p.split('=', 1) for p in parts)['avg10'])
        require(math.isfinite(value) and 0 <= value <= 100, 'Invalid PSI observation')
        rows[kind] = value
    require('some' in rows and 'full' in rows, 'Incomplete PSI observation')
    return rows


def cache_observation(policy, root):
    root = Path(root)
    require(root == root.resolve() and root == Path('/sys/fs/cgroup/lxc'), 'Exact host owner LXC target required')
    budget = inspect(policy, root, '/etc/pve/qemu-server', '/proc/meminfo')
    require(budget['status'] == 'ENFORCED', 'Enforce the reviewed host budget before cache recovery')
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        def read(name):
            with os.fdopen(os.open(name, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=fd)) as stream:
                raw = stream.read(65537)
                require(len(raw) <= 65536, 'Cgroup observation bound')
                return raw
        stats = dict((k, int(v)) for k, v in (line.split() for line in read('memory.stat').splitlines()))
        required = ('file', 'inactive_file', 'shmem', 'file_dirty', 'file_writeback', 'workingset_refault_file', 'pswpout')
        require(all(k in stats and stats[k] >= 0 for k in required), 'Incomplete cache accounting')
        current = int(read('memory.current'))
        clean = max(0, min(stats['inactive_file'], stats['file']-stats['shmem'])-stats['file_dirty']-stats['file_writeback'])
        return {'boot_id': Path('/proc/sys/kernel/random/boot_id').read_text().strip(),
                'inode': os.fstat(fd).st_ino, 'current_bytes': current,
                'file_bytes': stats['file'], 'clean_cold_bytes': clean,
                'protected_bytes': max(current-clean+GIB, int(read('memory.min')), int(read('memory.low'))),
                'swap_bytes': int(read('memory.swap.current')), 'swap_out_pages': stats['pswpout'],
                'refault_pages': stats['workingset_refault_file'],
                'memory_psi': pressure(read('memory.pressure')), 'io_psi': pressure(read('io.pressure')),
                'events': dict((k, int(v)) for k, v in (line.split() for line in read('memory.events').splitlines())),
                'limits': {name: read(name).strip() for name in budget['limits']}}
    finally:
        os.close(fd)


def reclaim_cache(root, amount, before):
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        require(os.fstat(fd).st_ino == before['inode'], 'LXC target was recreated')
        with os.fdopen(os.open('memory.current', os.O_RDONLY | os.O_NOFOLLOW, dir_fd=fd)) as stream:
            require(int(stream.read())-amount >= before['protected_bytes'], 'Protected memory floor changed')
        target = os.open('memory.reclaim', os.O_WRONLY | os.O_NOFOLLOW, dir_fd=fd)
        try:
            payload = f'{amount} swappiness=0'.encode()
            require(os.write(target, payload) == len(payload), 'Short native cache request')
            return 'REQUESTED'
        except OSError as error:
            if error.errno != errno.EAGAIN: raise
            return 'PARTIAL_EAGAIN'
        finally:
            os.close(target)
    finally:
        os.close(fd)


def cache_guards(before, after, amount):
    failures = []
    if (before['boot_id'], before['inode'], before['limits']) != (after['boot_id'], after['inode'], after['limits']):
        failures.append('Target identity or budget changed')
    if after['current_bytes'] < before['protected_bytes']: failures.append('Protected floor crossed')
    if after['memory_psi']['some'] > 0.1 or after['io_psi']['some'] > 1: failures.append('PSI pressure')
    if after['swap_bytes'] > before['swap_bytes'] or after['swap_out_pages'] > before['swap_out_pages']:
        failures.append('Swap increased')
    if any(after['events'].get(k, 0) > before['events'].get(k, 0) for k in ('low', 'oom', 'oom_kill', 'oom_group_kill')):
        failures.append('Protection or OOM event')
    if after['refault_pages']-before['refault_pages'] > max(64, amount//os.sysconf('SC_PAGE_SIZE')//4):
        failures.append('Refault guard')
    return failures


def cache_status(policy, path, *, observer=None, at=None):
    """Fresh read-only view, including a stopped recovery's unchanged state."""
    path = Path(path)
    require(not path.is_symlink() and (not path.exists() or path.is_file() and
            path.stat().st_size <= 65536), 'Bounded direct recovery state required')
    raw = path.read_bytes() if path.exists() else None
    require(raw is None or len(raw) <= 65536, 'Recovery state grew beyond its bound')
    state = json.loads(raw) if raw is not None else None
    require(state is None or isinstance(state, dict) and state.get('schema') == 'omc-host-cache-recovery/1',
            'Unknown host recovery state')
    observation = (observer or (lambda: cache_observation(policy, '/sys/fs/cgroup/lxc')))()
    require((path.read_bytes() if path.exists() else None) == raw, 'Recovery state changed during inspection')
    return {'schema':'omc-host-cache-status/1', 'observed_at_epoch':time.time() if at is None else at,
            'policy_sha256':hashlib.sha256(json.dumps(policy,sort_keys=True).encode()).hexdigest(),
            'recovery_state_sha256':hashlib.sha256(raw).hexdigest() if raw is not None else None,
            'observation':observation, 'recovery_state':state, 'kernel_effect':False, 'state_changed':False}


def review_cache_stop(policy, path, expected_sha256, reason, *, apply=False,
                      observer=None, sleeper=time.sleep, clock=time.monotonic):
    """Review only an acknowledged request's delayed swap/PSI-only stop.

    Thirty seconds of stable fresh observations are required. Prior uncertainty,
    OOM/protection events, ineffective-request stops and spent budgets remain
    latched. No kernel action or budget reset occurs in this operation.
    """
    require(isinstance(expected_sha256,str) and len(expected_sha256)==64 and
            all(x in '0123456789abcdef' for x in expected_sha256), 'Exact recovery state digest required')
    require(isinstance(reason,str) and 8 <= len(reason) <= 512, 'Owner review reason required')
    path=Path(path)
    require(path.is_file() and not path.is_symlink() and path.stat().st_size<=65536,
            'Existing bounded direct recovery state required')
    raw=path.read_bytes();require(hashlib.sha256(raw).hexdigest()==expected_sha256,'Recovery state changed before review')
    state=json.loads(raw)
    require(state.get('schema')=='omc-host-cache-recovery/1' and state.get('status')=='STOPPED_GUARD' and
            state.get('reason') in ('Post-request guard: Swap increased','Post-request guard: PSI pressure') and not state.get('intent'),
            'Only a resolved, acknowledged delayed swap/PSI stop can be reviewed')
    outcome=state.get('outcome',{})
    require(outcome.get('kernel') in ('REQUESTED','PARTIAL_EAGAIN') and outcome.get('violations')==[],
            'Prior request was uncertain or already violated a guard')
    require(type(state.get('actions')) is int and 0<state['actions']<8 and
            type(state.get('requested_bytes')) is int and 0<state['requested_bytes']<2*GIB,
            'Original recovery budget has no remaining capacity')
    reviews=state.get('reviews',[])
    require(isinstance(reviews,list) and len(reviews)<8, 'Review history bound reached')
    old=state.get('last_after');require(isinstance(old,dict),'Acknowledged post-request observation required')
    policy_sha=hashlib.sha256(json.dumps(policy,sort_keys=True).encode()).hexdigest()
    observer=observer or (lambda:cache_observation(policy,'/sys/fs/cgroup/lxc'))
    started=clock();first=observer()
    require(state.get('binding')==[first['boot_id'],first['inode'],policy_sha] and
            (old['boot_id'],old['inode'],old['limits'])==(first['boot_id'],first['inode'],first['limits']),
            'Original target or owner policy changed')
    guarded_events=('low','oom','oom_kill','oom_group_kill')
    require(all(first['events'].get(k,0)==old['events'].get(k,0) for k in guarded_events),
            'Protection/OOM events changed since the acknowledged request')
    require(first['memory_psi']['some']<=0.1 and first['io_psi']['some']<=1 and
            first['current_bytes']>=first['protected_bytes'] and first['clean_cold_bytes']>=MIB,
            'Fresh cache or pressure is not eligible for review')
    sleeper(30)
    second=observer();elapsed=clock()-started
    require(30<=elapsed<=45,'Review observations were not a fresh 30-second pair')
    require(not cache_guards(first,second,state['last_request_bytes']) and
            second['swap_out_pages']==first['swap_out_pages'] and
            second['refault_pages']>=first['refault_pages'], 'Cache did not stabilize during review')
    require(path.read_bytes()==raw,'Recovery state changed during review')
    review={'previous_state_sha256':expected_sha256,'reason':reason,'observed_at_epoch':time.time(),
            'stable_seconds':elapsed,'previous_stop':{k:state.get(k) for k in
                ('status','reason','binding','actions','requested_bytes','last_after','last_action_at_epoch','last_request_bytes','outcome')},
            'observation':second,'kernel_effect':False,'budget_reset':False}
    if not apply:
        return {'schema':'omc-host-cache-review/1','status':'REVIEW_ELIGIBLE','review':review,'state_changed':False}
    state.update(status='OBSERVED',reason='Owner reviewed a stable delayed swap/PSI stop; no new kernel request',
                 last_after=second,observation=second,observed_at_epoch=review['observed_at_epoch'],reviews=reviews+[review])
    require(len(json.dumps(state).encode())<=65536,'Reviewed state exceeds its existing bound')
    save(path,state)
    return {'schema':'omc-host-cache-review/1','status':'REVIEWED','review':review,'state_changed':True,
            'actions':state['actions'],'requested_bytes':state['requested_bytes']}


def cache_step(policy, path, amount, *, apply=False, observer=None, writer=None, at=None):
    """One owner operation: <=256MiB, <=8 requests/2GiB, durable ambiguity latch."""
    require(type(amount) is int and 0 < amount <= 256*MIB, 'Cache request must be 1..256MiB')
    observer = observer or (lambda: cache_observation(policy, '/sys/fs/cgroup/lxc'))
    writer = writer or (lambda n, before: reclaim_cache('/sys/fs/cgroup/lxc', n, before))
    at = time.time() if at is None else at
    require(type(at) in (int,float) and math.isfinite(at), 'Finite recovery time required')
    path = Path(path)
    require(not path.is_symlink() and (not path.exists() or path.stat().st_size <= 65536), 'Bounded direct recovery state required')
    state = json.loads(path.read_text()) if path.exists() else {'schema':'omc-host-cache-recovery/1', 'status':'READY', 'actions':0, 'requested_bytes':0}
    require(state.get('schema') == 'omc-host-cache-recovery/1', 'Unknown host recovery state')
    require(type(state.get('actions')) is int and 0 <= state['actions'] <= 8 and
            type(state.get('requested_bytes')) is int and 0 <= state['requested_bytes'] <= 2*GIB,
            'Invalid persisted cache budget')
    if state['status'] == 'APPLYING':
        state.update(status='STOPPED_UNCERTAIN', reason='Prior kernel request was not acknowledged')
    if state['status'].startswith('STOPPED') or state['status'] == 'BUDGET_REACHED':
        save(path, state); return state
    policy_sha = hashlib.sha256(json.dumps(policy, sort_keys=True).encode()).hexdigest()
    try:
        before = observer()
        binding = [before['boot_id'], before['inode'], policy_sha]
        require(state.get('binding', binding) == binding, 'Host, cgroup or reviewed policy changed')
        state.update(binding=binding, observed_at_epoch=at, observation=before)
        if state.get('last_after'):
            failures = cache_guards(state['last_after'], before, state['last_request_bytes'])
            require(not failures, 'Post-request guard: '+', '.join(failures))
        require(before['memory_psi']['some'] <= 0.1 and before['io_psi']['some'] <= 1, 'Pressure too high for proactive cache recovery')
        require(before['current_bytes']-amount >= before['protected_bytes'] and before['clean_cold_bytes'] >= amount,
                'Insufficient eligible cache above the protected floor')
        state.update(status='PLANNED', planned_bytes=amount)
        if apply:
            require(at-state.get('last_action_at_epoch', 0) >= 30, 'Cache recovery cooldown')
            if state['actions'] >= 8 or state['requested_bytes']+amount > 2*GIB:
                state.update(status='BUDGET_REACHED'); save(path, state); return state
            state.update(status='APPLYING', actions=state['actions']+1, requested_bytes=state['requested_bytes']+amount,
                         intent={'bytes':amount, 'before':before, 'at_epoch':at})
            save(path, state)
            result = writer(amount, before)
            require(result in ('REQUESTED', 'PARTIAL_EAGAIN'), 'Unknown kernel result')
            after = observer(); failures = cache_guards(before, after, amount)
            decrease = max(0, before['current_bytes']-after['current_bytes'])
            state['no_progress'] = state.get('no_progress',0)+1 if decrease < MIB else 0
            state.update(status='STOPPED_GUARD' if failures else 'STOPPED_NO_PROGRESS' if state['no_progress']>=3 else 'OBSERVED',
                         last_action_at_epoch=at, last_after=after, last_request_bytes=amount,
                         outcome={'kernel':result, 'observed_decrease_bytes':decrease, 'violations':failures,
                                  'causality':'NOT_ESTABLISHED_CONCURRENT_ACCOUNTING'})
            state.pop('intent',None)
        save(path, state); return state
    except (OSError, ValueError, KeyError, TypeError) as error:
        state.update(status='STOPPED_UNCERTAIN' if state['status']=='APPLYING' else 'STOPPED_GUARD', reason=str(error))
        save(path, state); return state


def vm_budget(root):
    total = 0
    for path in sorted(Path(root).glob('*.conf')):
        found = False
        for line in path.read_text().splitlines():
            if line.startswith('['):
                break
            if line.startswith('memory: '):
                value = int(line.split(':', 1)[1])
                if found or value <= 0:
                    raise ValueError('Invalid VM memory setting: ' + path.name)
                total += value * 1024 ** 2
                found = True
        if not found:
            raise ValueError('Missing explicit VM memory allocation: ' + path.name)
    if not total:
        raise ValueError('No VM allocations observed')
    return total


def plan(policy, total, reserved_vms, current, swap_current):
    keys = {'lxc_max_bytes', 'lxc_high_bytes', 'lxc_swap_bytes', 'host_reserve_bytes', 'apply_margin_bytes'}
    if set(policy) != keys or any(type(v) is not int or v < 0 for v in policy.values()):
        raise ValueError('Invalid host memory policy')
    high, maximum = policy['lxc_high_bytes'], policy['lxc_max_bytes']
    if not GIB <= high < maximum or policy['host_reserve_bytes'] < 4 * GIB or policy['apply_margin_bytes'] < GIB:
        raise ValueError('Invalid host reserve or memory bounds')
    if reserved_vms + maximum + policy['host_reserve_bytes'] > total:
        raise ValueError('VM allocations plus LXC budget would consume the host reserve')
    if current + policy['apply_margin_bytes'] > high or swap_current > policy['lxc_swap_bytes']:
        raise ValueError('Current use is too high for a safe live limit change')
    return {'memory.high': high, 'memory.max': maximum, 'memory.swap.max': policy['lxc_swap_bytes']}


def inspect(policy, root, vm_root, meminfo):
    root = Path(root)
    mem = dict(line.split(':', 1) for line in Path(meminfo).read_text().splitlines())
    current = int((root / 'memory.current').read_text())
    swap = int((root / 'memory.swap.current').read_text())
    total = int(mem['MemTotal'].split()[0]) * 1024
    reserved = vm_budget(vm_root)
    wanted = {'memory.high': policy['lxc_high_bytes'], 'memory.max': policy['lxc_max_bytes'],
              'memory.swap.max': policy['lxc_swap_bytes']}
    actual = {name: (root / name).read_text().strip() for name in wanted}
    # An already-installed limit is not rewritten below live consumption.
    # Still validate the physical budget after any VM allocation change.
    changed = any(actual[name] != str(value) for name, value in wanted.items())
    plan(policy, total, reserved, current if changed else 0, swap if changed else 0)
    return {'status': 'CHANGE_NEEDED' if changed else 'ENFORCED', 'physical_bytes': total,
            'vm_configured_bytes': reserved, 'host_reserve_bytes': policy['host_reserve_bytes'],
            'lxc_current_bytes': current, 'lxc_swap_current_bytes': swap,
            'before': actual, 'limits': wanted}


def main():
    # Keep policy calculation importable on remote test workers. Native mutation
    # still requires the POSIX owner lock; there is no Windows lock fallback.
    import fcntl
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', required=True)
    parser.add_argument('--apply', action='store_true')
    parser.add_argument('--cache-reclaim-bytes', type=int,
                        help='Explicit host cache recovery; plan unless --apply, max 256MiB/request and 2GiB total')
    parser.add_argument('--cache-status', action='store_true',
                        help='Read fresh cache observations and unchanged recovery state; no writes')
    parser.add_argument('--review-cache-stop', metavar='STATE_SHA256',
                        help='Review an acknowledged delayed swap/PSI-only stop after 30s stability; preserves budgets, writes state only with --apply')
    parser.add_argument('--review-reason', help='Explicit owner reason for reviewing the exact stopped state')
    args = parser.parse_args()
    policy = json.loads(Path(args.config).read_text())
    root = Path('/sys/fs/cgroup/lxc')
    require(not args.review_reason or args.review_cache_stop, 'Review reason requires a review request')
    if args.cache_status:
        require(not args.apply and args.cache_reclaim_bytes is None and not args.review_cache_stop, 'Cache status is read-only')
        require(Path(args.config).resolve() == Path('/etc/omc/proxmox-memory-budget.json'), 'Use the host owner policy')
        print(json.dumps(cache_status(policy, STATE_ROOT/'cache-recovery.json'),sort_keys=True))
        return
    STATE_ROOT.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (STATE_ROOT/'owner.lock').open('a') as mutex:
        try: fcntl.flock(mutex, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print(json.dumps({'status':'BUSY', 'reason':'Another owner memory operation is running'})); return
        if args.review_cache_stop:
            require(args.cache_reclaim_bytes is None and Path(args.config).resolve()==Path('/etc/omc/proxmox-memory-budget.json'),
                    'Review uses only the fixed host policy and cannot also reclaim')
            result=review_cache_stop(policy,STATE_ROOT/'cache-recovery.json',args.review_cache_stop,args.review_reason,apply=args.apply)
            print(json.dumps(result,sort_keys=True));return
        if args.cache_reclaim_bytes is not None:
            require(Path(args.config).resolve() == Path('/etc/omc/proxmox-memory-budget.json'), 'Use the host owner policy')
            result = cache_step(policy, STATE_ROOT/'cache-recovery.json', args.cache_reclaim_bytes, apply=args.apply)
            print(json.dumps(result, sort_keys=True))
            if result['status'].startswith('STOPPED'): raise SystemExit(2)
            return
        apply_budget(policy, root, args.apply)


def apply_budget(policy, root, apply):
    result = inspect(policy, root, '/etc/pve/qemu-server', '/proc/meminfo')
    if apply and result['status'] == 'CHANGE_NEEDED':
        # Re-read current use and VM budget immediately before the bounded writes.
        result = inspect(policy, root, '/etc/pve/qemu-server', '/proc/meminfo')
        for name, value in result['limits'].items():
            if result['before'][name] != str(value):
                (root / name).write_text(str(value))
        result = inspect(policy, root, '/etc/pve/qemu-server', '/proc/meminfo')
        if result['status'] != 'ENFORCED':
            raise RuntimeError('Memory budget readback mismatch')
    print(json.dumps(result, sort_keys=True))


if __name__ == '__main__':
    main()
