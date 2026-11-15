"""Return completed image work through the browser owner's API.

The existing OMC controller owns the cadence. Only explicitly enrolled image
CLI output roots are inspected; no process killing, profile scan, or cache write.
"""
import fcntl
import hashlib
import json
import math
import os
from pathlib import Path
import re
import stat
import time
import urllib.error
import urllib.parse
import urllib.request

from . import ops

SCHEMA = 'omc-browser-memory/1'
LIMIT = 1024 * 1024
ACCOUNTS = {'pro-1', 'pro-2', 'pro-3', 'pro-4'}
REQUEST = re.compile(r'image-[a-f0-9]{64}')


def regular(path, limit=LIMIT):
    path = Path(path)
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        before = os.fstat(fd)
        ops.require(stat.S_ISREG(before.st_mode) and before.st_nlink == 1 and
                    before.st_size <= limit, 'Invalid bounded regular file')
        with os.fdopen(os.dup(fd), 'rb') as stream:
            data = stream.read(limit + 1)
        after = os.fstat(fd)
        ops.require(len(data) <= limit and (before.st_ino, before.st_size, before.st_mtime_ns) ==
                    (after.st_ino, after.st_size, after.st_mtime_ns), 'Input changed while reading')
        return data, after
    finally:
        os.close(fd)


def policy(config):
    p = config.get('browser_memory', {})
    ops.require(p.get('enabled') is True, 'Browser memory is not enabled')
    ops.require(set(p) == {'enabled', 'relay_client', 'state_path', 'journal_roots', 'accounts',
                          'min_age_seconds', 'interval_seconds', 'max_attempts', 'hourly_limit'},
                'Browser memory policy fields')
    ops.require(isinstance(p['accounts'], list) and p['accounts'] and
                set(p['accounts']) <= ACCOUNTS, 'Explicit automation accounts required')
    ops.require(isinstance(p['journal_roots'], list) and 1 <= len(p['journal_roots']) <= 4,
                'Explicit output roots required')
    for name in ('state_path', 'relay_client'):
        path = Path(p[name])
        ops.require(path.is_absolute() and path.resolve() == path, 'Exact registered path required')
    for root in p['journal_roots']:
        path = Path(root)
        ops.require(path.is_absolute() and path.resolve() == path and path.is_dir() and
                    path not in (Path('/'), Path.home(), Path.home()/'CD'), 'Bounded output root required')
    for key, low, high in [('min_age_seconds', 0, 3600), ('interval_seconds', 30, 300),
                           ('max_attempts', 1, 3), ('hourly_limit', 1, 60)]:
        ops.require(type(p[key]) is int and low <= p[key] <= high, 'Invalid browser budget: '+key)
    return p


def write(path, value):
    data = (json.dumps(value, sort_keys=True, allow_nan=False) + '\n').encode()
    ops.require(len(data) <= LIMIT, 'Browser state capacity reached')
    path = Path(path)
    temp = path.with_name(path.name+'.writing')
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(os.dup(fd), 'wb') as stream:
            stream.write(data); stream.flush(); os.fsync(stream.fileno())
    finally:
        os.close(fd)
    os.replace(temp, path)
    directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try: os.fsync(directory)
    finally: os.close(directory)


class Owner:
    def __init__(self, path):
        raw, st = regular(path, 16384)
        ops.require(st.st_uid == os.getuid() and not st.st_mode & 0o077, 'Private owner client required')
        config = json.loads(raw)
        self.base = config.get('base_url', config.get('baseUrl'))
        u = urllib.parse.urlsplit(self.base)
        ops.require(u.scheme in ('http', 'https') and u.hostname and not u.username and not u.password
                    and u.path in ('', '/') and not u.query and not u.fragment, 'Owner origin required')
        self.base = self.base.rstrip('/')
        self.token = config['token']
        ops.require(isinstance(self.token, str) and len(self.token) >= 32, 'Owner credential unavailable')

    def call(self, path, method='GET'):
        ops.require(path.startswith('/v1/'), 'Owner API scope')
        request = urllib.request.Request(self.base+path, method=method,
            data=b'{}' if method == 'POST' else None,
            headers={'Authorization': 'Bearer '+self.token, 'Content-Type': 'application/json'})
        # No redirects: never forward the private bearer to another origin.
        class NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, *args): return None
        try:
            with urllib.request.build_opener(NoRedirect).open(request, timeout=10) as response:
                data = response.read(2*LIMIT+1)
                ops.require(len(data) <= 2*LIMIT, 'Owner response bound')
                return json.loads(data)
        except urllib.error.HTTPError as error:
            # The response may contain private context. Retain only its HTTP code.
            raise ValueError('OwnerHTTP'+str(error.code)) from None
        except (OSError, ValueError) as error:
            if isinstance(error, ValueError) and str(error).startswith('OwnerHTTP'): raise
            raise ValueError('OwnerResponseUnavailable') from None


def journals(p):
    """Bound traversal; only image-request.json, not arbitrary JSON or home scans."""
    found = []
    seen = set()
    for registered in p['journal_roots']:
        root = Path(registered)
        todo = [(root, 0)]
        while todo:
            directory, depth = todo.pop()
            batch = []
            for item in directory.iterdir():
                ops.require(len(seen) + len(batch) < 512, 'Output inventory bound reached')
                batch.append(item)
            for item in sorted(batch):
                seen.add(str(item))
                if item.is_symlink(): continue
                if item.name == 'image-request.json' and item.is_file():
                    found.append(item)
                    ops.require(len(found) <= 64, 'Journal inventory bound reached')
                elif item.is_dir() and depth < 2 and not item.name.startswith('.'):
                    todo.append((item, depth+1))
    return found


def completed(path, p, now):
    ops.require(not (path.parent/'.image-lock').exists(), 'Image producer still owns output')
    raw, st = regular(path)
    ops.require(0 <= now-st.st_mtime <= 7*86400 and now-st.st_mtime >= p['min_age_seconds'],
                'Journal is new, future or outside retention window')
    row = json.loads(raw)
    ops.require(row.get('schema') == 'image-cli-journal/v1' and row.get('phase') == 'COMPLETED',
                'Image request not complete')
    rid = row.get('request_id', '')
    ops.require(REQUEST.fullmatch(rid) and re.fullmatch('[a-f0-9]{64}', row.get('body_sha256','')),
                'Exact image request identity required')
    indices = row.get('image_indices', [])
    artifacts = row.get('artifacts', [])
    ops.require(indices and len(indices) <= 8 and len(indices) == len(set(indices)) and
                len(artifacts) == len(indices) and {a['index'] for a in artifacts} == set(indices),
                'Every image must be saved')
    total = 0
    for artifact in artifacts:
        output = Path(artifact['file'])
        ops.require(artifact['request_id'] == rid and output.parent == path.parent and
                    output.resolve() == output and type(artifact['bytes']) is int and
                    0 < artifact['bytes'] <= 25*1024**2, 'Artifact ownership/size mismatch')
        total += artifact['bytes']
        ops.require(total <= 32*1024**2, 'Per-request verification budget reached')
        # Stream artifact hashing under the controller's existing memory cap.
        fd = os.open(output, os.O_RDONLY | os.O_NOFOLLOW)
        try:
            info = os.fstat(fd)
            ops.require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and
                        info.st_uid == st.st_uid and info.st_size == artifact['bytes'], 'Saved artifact changed')
            with os.fdopen(os.dup(fd), 'rb') as stream: digest = hashlib.file_digest(stream, 'sha256').hexdigest()
            after = os.fstat(fd)
            ops.require((info.st_ino, info.st_size, info.st_mtime_ns) ==
                        (after.st_ino, after.st_size, after.st_mtime_ns) and digest == artifact['sha256'],
                        'Saved artifact integrity mismatch')
        finally: os.close(fd)
    return rid, hashlib.sha256(raw).hexdigest()


def initialize(config):
    p = policy(config); path = Path(p['state_path'])
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if path.exists():
        value = json.loads(regular(path)[0])
        ops.require(value.get('schema') == SCHEMA and value.get('policy_sha256') == ops.digest(p),
                    'Existing browser state must be reviewed, not reset')
        return value
    now = time.time()
    value = {'schema':SCHEMA,'requests':{},'total_attempts':0,'hour':int(now//3600),
             'hour_attempts':0,'status':'READY','policy_sha256':ops.digest(p)}
    write(path,value)
    return value


def inspect(config):
    if config.get('browser_memory', {}).get('enabled') is not True: return {'status':'DISABLED'}
    try:
        p = policy(config); raw, _ = regular(p['state_path']); value = json.loads(raw)
        ops.require(value.get('schema') == SCHEMA, 'Browser state schema')
        return {k:value.get(k) for k in ['status','observed_at_epoch','decision','total_attempts','last_result','protected_count']}
    except (OSError, ValueError, KeyError, TypeError):
        return {'status':'UNAVAILABLE','reason':'Browser state or policy unavailable'}


def step(config, *, apply=False, owner=None, now=None, deadline=None):
    if config.get('browser_memory', {}).get('enabled') is not True: return {'status':'DISABLED'}
    p = policy(config); fixed_time = now; now = time.time() if now is None else now
    ops.require(math.isfinite(now), 'Finite browser clock required')
    path = Path(p['state_path']); path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    lockfd = os.open(path.with_suffix('.lock'), os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    with ops.memory_coordinator(apply), os.fdopen(lockfd, 'a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        ops.require(path.exists(), 'Browser state missing; explicit initialization required')
        value = json.loads(regular(path)[0])
        ops.require(value.get('schema') == SCHEMA, 'Browser state schema')
        # Never replace uncertain state or silently restart request attempt budgets.
        signature = ops.digest(p)
        ops.require(value.get('policy_sha256', signature) == signature, 'Browser policy changed; review existing state')
        if now-value.get('observed_at_epoch', 0) < p['interval_seconds']:
            return {**value,'decision':'COOLDOWN'}
        value.update(policy_sha256=signature,observed_at_epoch=now,status='OBSERVED',decision='NO_ELIGIBLE_IMAGE',protected_count=0)
        if int(now//3600) > value['hour']: value.update(hour=int(now//3600),hour_attempts=0)
        ops.require(int(now//3600) >= value['hour'], 'Browser clock moved backward')
        owner = owner or Owner(p['relay_client'])
        candidates = journals(p)
        runtime = None
        for journal in candidates:
            if deadline is not None and time.monotonic() >= deadline: break
            try:
                rid, signature = completed(journal, p, now)
            except (OSError, ValueError, KeyError, TypeError):
                value['protected_count'] += 1; continue
            prior = value['requests'].get(rid, {})
            if prior.get('status') == 'CLOSED': continue
            if prior.get('journal_sha256', signature) != signature:
                value['protected_count'] += 1; continue
            if prior.get('attempts',0) >= p['max_attempts']:
                value['protected_count'] += 1; continue
            if value['hour_attempts'] >= p['hourly_limit']:
                value['decision'] = 'HOURLY_BUDGET'; break
            runtime = runtime or owner.call('/v1/runtime')
            accounts = runtime.get('accounts', [])
            matches = [(a,r) for a in accounts if a.get('account') in p['accounts']
                       for r in a.get('requests',[]) if r.get('request_id') == rid]
            if len(matches) != 1:
                value['protected_count'] += 1; continue
            account, request = matches[0]
            if (account.get('paused') is not False or account.get('ui_busy') is not False or
                account.get('active_slots') != 0 or request.get('state') != 'COMPLETED' or request.get('occupies_slot') is not False):
                value['protected_count'] += 1; continue
            gui = owner.call('/v1/accounts/'+account['account']+'/generation')
            observed = gui.get('observed_at',0)
            fresh_time = time.time() if fixed_time is None else now
            if (gui.get('state') != 'IDLE' or gui.get('scan_complete') is not True or
                gui.get('ready_to_send') is not True or gui.get('active_slots') != 0 or
                not 0 <= fresh_time-observed <= 30):
                value['protected_count'] += 1; continue
            # The owner API rechecks exact tab identity, busy state and drafts
            # under its own UI lock; OMC never manipulates CDP or a process PID.
            if not apply:
                value.update(decision='WOULD_CLEAN',last_result={'request_id':rid,'status':'DRY_RUN'}); break
            if len(value['requests']) >= 512 and rid not in value['requests']:
                value.update(status='HOLD',decision='STATE_CAPACITY'); break
            ops.require(deadline is None or time.monotonic() < deadline, 'Browser deadline before effect')
            ops.require(completed(journal,p,now) == (rid,signature), 'Output changed before cleanup')
            attempt = prior.get('attempts',0)+1
            value['requests'][rid] = {'status':'APPLYING','attempts':attempt,'journal_sha256':signature}
            value['total_attempts'] += 1; value['hour_attempts'] += 1
            write(path,value)
            try:
                result = owner.call('/v1/requests/'+rid+'/images/cleanup','POST')
                ops.require(result.get('request_id') == rid and result.get('closed') is True, 'Cleanup result mismatch')
                value['requests'][rid]['status'] = 'CLOSED'
                value.update(decision='CLEANED',last_result={'request_id':rid,'status':'CLOSED','attempt':attempt})
            except (OSError, ValueError, KeyError, TypeError):
                # This exact owner operation is idempotent for an already closed
                # tab. Reattempt the same ID only, under the persisted max_attempts.
                value['requests'][rid]['status'] = 'UNKNOWN'
                value.update(status='DEGRADED',decision='OWNER_OUTCOME_UNCONFIRMED',last_result={'request_id':rid,'status':'UNKNOWN','attempt':attempt})
            break  # One owner effect per controller tick.
        if apply: write(path,value)
        return value
