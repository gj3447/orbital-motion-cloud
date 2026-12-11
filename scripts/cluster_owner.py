"""OMC launch adapter for enrolled POSIX owners and explicit CI source scopes."""
import base64
import hashlib
import json
import math
from pathlib import Path
import re
import subprocess
import time
import threading
import tempfile

FUTURE_OBSERVATION_CATCHUP_SECONDS = 1
RETAINED_STORAGE_OBSERVATION_TTL_SECONDS = 300


def supports_retained_refresh(status):
    version = status.get('retained_refresh_version')
    return type(version) is int and version == 1


def retained_storage_preflight(value, node):
    """Describe retained-owner storage from the bounded status sample.

    This is a planning observation only.  The owner performs the final scan
    under its admission lock, so an absent or stale sample cannot widen entry.
    """
    from .program_launch import require
    require(value.get('disk_request_version') == 1, 'Disk protocol changed')
    maximum = value.get('max_run_bytes')
    require(type(maximum) is int and maximum >= 16 * 1024**2,
            'Owner maximum disk bound unavailable')
    require(node.get('max_run_bytes') == maximum, 'Disk protocol changed')
    requested = node.get('launch_disk_bytes', maximum)
    require(type(requested) is int and not isinstance(requested, bool) and requested > 0,
            'Requested disk bound unavailable')
    # The native request uses this same effective cap.  A program may declare a
    # larger temporary bound than one enrolled owner accepts.
    requested = min(requested, maximum)
    raw_age = value.get('retained_observation_age_seconds')
    age = raw_age if (type(raw_age) in (int, float) and not isinstance(raw_age, bool)
                      and math.isfinite(raw_age) and raw_age >= 0) else None
    status_at = value.get('observed_at_epoch')
    elapsed = None
    if type(status_at) in (int, float) and not isinstance(status_at, bool) and math.isfinite(status_at):
        elapsed = max(0.0, time.time() - status_at)
    if age is not None and elapsed is not None:
        age += elapsed
    elif age is not None:
        age = None
    fields = {name: value.get(name) for name in
              ('retained_bytes', 'retained_limit_bytes', 'reserved_disk_bytes')}
    fields = {name: amount if type(amount) is int and not isinstance(amount, bool) and amount >= 0 else None
              for name, amount in fields.items()}
    valid = (age is not None and age <= RETAINED_STORAGE_OBSERVATION_TTL_SECONDS and
             all(amount is not None for amount in fields.values()))
    result = {'schema': 'omc-retained-storage-preflight/1',
              'requested_disk_bytes': requested,
              'retained_bytes': fields['retained_bytes'],
              'retained_limit_bytes': fields['retained_limit_bytes'],
              'reserved_disk_bytes': fields['reserved_disk_bytes'],
              'observation_age_seconds': age,
              'status_observation_elapsed_seconds': elapsed}
    if not valid:
        return {**result, 'status': 'NEEDS_OWNER_MEASUREMENT',
                'next_action': 'REFRESH_RETAINED' if supports_retained_refresh(value) else 'OWNER_ADMISSION_RECHECK'}
    available = max(0, fields['retained_limit_bytes'] - fields['retained_bytes'] - fields['reserved_disk_bytes'])
    if requested > available:
        return {**result, 'status': 'BLOCKED', 'available_bytes': available,
                'next_action': 'RELEASE_OWNER_STORAGE_OR_REDUCE_REQUEST'}
    return {**result, 'status': 'FITS', 'available_bytes': available,
            'next_action': 'OWNER_ADMISSION_RECHECK'}


def command(n, action, *arguments):
    from .program_launch import remote, SSH
    argv=[n['python'],n['runner'],'--config',n['config'],action,*arguments]
    if n.get('wsl_distribution'):
        argv=['wsl.exe','-d',n['wsl_distribution'],'-u','root','--exec',*argv]
        values=','.join("'"+a.replace("'","''")+"'" for a in argv)
        script="$a=@("+values+"); & $a[0] @($a[1..($a.Count-1)]); exit $LASTEXITCODE"
        return [*SSH,n['ssh'][0],'powershell.exe -NoProfile -NonInteractive -EncodedCommand '+base64.b64encode(script.encode('utf-16le')).decode()]
    if n.get('sudo'):
        require_eval_owner(n)
        argv=['sudo','-n',*argv]
    return remote(n,argv)


def require_eval_owner(n):
    from .program_launch import require
    if n.get('uid')=='host:dgx':
        from .cluster_job import validate_source_scope
        require(n.get('authority')=='METAHUMO','DGX authority must be preserved')
        validate_source_scope(n['authority'],n['uid'],n.get('source_scope'))
        require(n.get('state_root')=='/var/lib/omc-hoh-ci','Named DGX CI owner only')
        return
    require(n.get('authority')=='Dimension Walker' and n.get('uid')=='host:inspect-eval-01',
            'Privileged owner transport is limited to the registered personal evaluation VM')


def source_allowed(n,repository):
    from .cluster_job import validate_source_scope
    try:validate_source_scope(n['authority'],n['uid'],n.get('source_scope'))
    except ValueError:return False
    return n['authority']=='Dimension Walker' or repository in n['source_scope']['projects']


def verify(n, value):
    from .program_launch import require
    for k in ('policy_sha256','runner_sha256','python_sha256'):
        require(value.get(k)==n[k],'Cluster owner changed: '+k)
    require(value.get('host_uid')==n['uid'],'Cluster host identity')


INTERPRETER_ERROR = 'Cluster query failed: Interpreter changed'
INTERPRETER_REFUSAL = {
    'resource': 'EXECUTOR_IDENTITY', 'code': 'INTERPRETER_CHANGED',
    'next_action': 'VERIFY_PACKAGE_AND_REENROLL_OWNER', 'observation_verified': False,
}


def interpreter_refused(reason, diagnostic):
    return (reason == INTERPRETER_ERROR and isinstance(diagnostic, dict)
            and diagnostic.get('observation_verified') is False and 'retained_storage' not in diagnostic
            and all(diagnostic.get(k) == v for k, v in INTERPRETER_REFUSAL.items()))


def query_failure(result):
    from .program_launch import AdmissionBlocked
    # Only the enrolled runner's fixed refusal vocabulary may cross this boundary on stdout.
    if 0 < len(result.stdout) <= 4096:
        try:
            reply = json.loads(result.stdout)
        except (ValueError, RecursionError):
            reply = None
        if (isinstance(reply, dict) and reply.get('status') == 'REJECTED' and
                reply.get('reason') == 'Interpreter changed'):
            return AdmissionBlocked(INTERPRETER_ERROR, dict(INTERPRETER_REFUSAL))
    detail = result.stderr[-300:].decode(errors='replace').strip()
    return ValueError('Cluster query failed: ' + (detail or 'exit ' + str(result.returncode)))


def query(n, action='status', key=None, *, timeout=None, archive_sha256=None, guard=None, approval=None):
    from .program_launch import require
    args=['--key',key] if key else []
    census = action in {'census-retained', 'show-retained-census'}
    require(census == (approval is not None), 'Census action requires its exact approval')
    if action in {'cancel', 'refresh-retained', 'recover-storage'} or census:
        require(guard is not None, 'Cancellation requires the original execution guard' if action == 'cancel'
                else 'Retained refresh requires the enrolled owner guard')
        serialized=json.dumps(guard,sort_keys=True,separators=(',',':'),allow_nan=False)
        # Windows PowerShell passes wsl.exe native command-line text. Escape
        # embedded JSON quotes for that hop; a POSIX ssh route accepts the JSON directly.
        args+=['--expected',subprocess.list2cmdline([serialized]) if n.get('wsl_distribution') else serialized]
        if census:
            encoded = json.dumps(approval, sort_keys=True, separators=(',', ':'), allow_nan=False)
            args += ['--approval', subprocess.list2cmdline([encoded]) if n.get('wsl_distribution') else encoded]
    else:require(guard is None,'Unexpected owner guard')
    if archive_sha256:
        require(action in {'compact','repair-empty-stage'} and key is None,'Exact archive maintenance request required')
        args=['--sha256',archive_sha256]
    r=subprocess.run(command(n,action,*args),input=b'',capture_output=True,
                     timeout=timeout or (180 if action in {'maintain','compact'} else 30))
    if r.returncode:
        raise query_failure(r)
    require(len(r.stdout) <= 20*1024**2, 'Cluster query response exceeds limit')
    value=json.loads(r.stdout);verify(n,value.get('current_owner',value));return value


def observer_registration(catalog_directory, alias):
    from .program_launch import token
    return Path(catalog_directory) / ('retained-observer-' + token(alias) + '.json')


def census_registration(catalog_directory, alias):
    from .program_launch import token
    return Path(catalog_directory) / ('retained-census-observer-' + token(alias) + '.json')


def observer_path(n, pin):
    """A registration can name only a content-addressed measurement release on this owner."""
    from .program_launch import require, SHA
    require(n['adapter'] == 'cluster-job' and n['authority'] == 'Dimension Walker'
            and n['uid'] == 'host:windows-metahumo-wsl' and n.get('wsl_distribution'),
            'Observer requires the enrolled WSL owner')
    require(isinstance(pin, dict) and pin.get('schema') == 'omc-retained-observer/1'
            and pin.get('host_uid') == n['uid']
            and all(pin.get(k) == n[k] for k in ('runner_sha256', 'policy_sha256', 'python_sha256')),
            'Observer registration differs from execution owner')
    digest = pin.get('observer_sha256')
    require(isinstance(digest, str) and SHA.fullmatch(digest), 'Invalid observer digest')
    return str(Path(n['state_root']) / 'runtime' / ('retained-observer-' + digest) / 'observer.py')


def refresh_retained(n, *, registration=None):
    """Refresh the enrolled owner's cached usage under its native measurement budget."""
    from .program_launch import require
    observed = query(n)
    guard = {k: observed[k] for k in ('host_uid', 'policy_sha256', 'runner_sha256', 'python_sha256')}
    target = n
    if not supports_retained_refresh(observed):
        if registration is None or not registration.exists():
            return {'schema': 'omc-retained-refresh/1', 'host_uid': n['uid'], 'status': 'UNAVAILABLE',
                    'reason': 'OWNER_REFRESH_UNSUPPORTED'}
        from .placement import load
        pin = load(registration)
        target = {**n, 'runner': observer_path(n, pin)}
        guard['observer_sha256'] = pin['observer_sha256']
    value = query(target, 'refresh-retained', guard=guard)
    if 'observer_sha256' in guard:
        require(value.get('observer_sha256') == guard['observer_sha256'], 'Unbound observer reply')
    require(value.get('schema') == 'omc-retained-refresh/1' and value.get('status') in {'REFRESHED', 'INCOMPLETE'},
            'Invalid retained storage refresh result')
    if value['status'] == 'REFRESHED':
        require(type(value.get('retained_bytes')) is int and value['retained_bytes'] >= 0
                and value.get('source') in {'FRESH_CACHE', 'OWNER_SCAN'}, 'Missing complete retained storage sample')
    else:
        require(isinstance(value.get('reason'), str) and value['reason'] and 'retained_bytes' not in value,
                'Incomplete retained refresh must report its blocker')
    return value


def retained_census(n, registration, approval_id, *, show=False):
    """Use the separately enrolled observer. The owner persists the single attempt before scanning."""
    from .cluster_job import CENSUS_BUDGETS
    from .placement import load
    from .program_launch import require
    require(approval_id in CENSUS_BUDGETS, 'Unknown one-time retained census approval')
    seconds, entries = CENSUS_BUDGETS[approval_id]
    pin = load(registration)
    target = {**n, 'runner': observer_path(n, pin)}
    identity = {k: pin[k] for k in ('host_uid', 'policy_sha256', 'runner_sha256', 'python_sha256')}
    guard = {**identity, 'observer_sha256': pin['observer_sha256']}
    approval = {**identity, 'schema': 'omc-retained-census-approval/1', 'id': approval_id,
                'max_seconds': seconds, 'max_entries': entries}
    if not show:
        observed = query(n)
        require(type(observed.get('active')) is int and observed['active'] == 0,
                'Owner must be idle for the one-time census')
    result = query(target, 'show-retained-census' if show else 'census-retained',
                   guard=guard, approval=approval, timeout=30 if show else seconds + 25)
    require(result.get('schema') == 'omc-retained-census/1' and result.get('approval') == approval and
            all(result.get(k) == v for k, v in guard.items()), 'Unbound retained census result')
    status = result.get('status')
    if status == 'COMPLETE':
        require(type(result.get('retained_bytes')) is int and result['retained_bytes'] >= 0 and
                type(result.get('entries_scanned')) is int and 0 <= result['entries_scanned'] <= approval['max_entries'] and
                type(result.get('observed_at_epoch')) in (int, float) and math.isfinite(result['observed_at_epoch']),
                'Invalid complete retained census')
    else:
        require(status in {'START_INTENT', 'INCOMPLETE'} and 'retained_bytes' not in result,
                'Incomplete census cannot supply a storage sample')
    return result


def describe_observer(catalog, decision, catalog_directory):
    """Advertise a pinned fallback in a preview without claiming a measurement."""
    from .placement import load
    for row in decision.get('candidates', []):
        storage = row.get('observation', {}).get('retained_storage', {})
        if storage.get('status') != 'NEEDS_OWNER_MEASUREMENT' or storage.get('next_action') == 'REFRESH_RETAINED':
            continue
        alias = row['node']
        registration = observer_registration(catalog_directory, alias)
        if registration.is_file():
            try:
                observer_path(catalog['nodes'][alias], load(registration))
            except (ValueError, OSError, KeyError, TypeError):
                continue
            storage.update(next_action='REFRESH_RETAINED', refresh_provider='REGISTERED_OBSERVER')


def feedback_worker_identity(n):
    """Read the enrolled entrypoint and the exact bytes selected for feedback-browser."""
    import inspect
    from deploy.upgrade_cluster_archive import owner_command
    from .feedback_dispatch import dispatcher_source, feedback_identity
    from .program_launch import require, SHA
    require(n['authority']=='Dimension Walker' and n['uid']=='host:windows-metahumo-wsl'
            and n['adapter']=='cluster-job' and n.get('wsl_distribution'), 'Expected personal WSL feedback owner')
    code = inspect.getsource(dispatcher_source) + inspect.getsource(feedback_identity) + """
import hashlib,json
from pathlib import Path
path=Path(r['config'])
if path.resolve()!=path or not path.is_file(): raise ValueError('Owner policy path changed')
with path.open('rb') as stream: raw=stream.read(1024*1024+1)
if len(raw)>1024*1024 or hashlib.sha256(raw).hexdigest()!=r['policy_sha256']: raise ValueError('Owner policy changed')
p=json.loads(raw)
if not p['enabled'] or p['host_uid']!=r['host_uid'] or p['authority']!='Dimension Walker': raise ValueError('Feedback owner changed')
print(json.dumps({**feedback_identity(p),'host_uid':p['host_uid'],'policy_sha256':r['policy_sha256']}))"""
    request={'config':n['config'],'policy_sha256':n['policy_sha256'],'host_uid':n['uid']}
    # PowerShell's encoded command has a native length limit. Pin the fixed
    # observer in argv and send its bytes with the narrow read request on stdin.
    expected=hashlib.sha256(code.encode()).hexdigest()
    loader=("import hashlib,json,sys\nw=json.load(sys.stdin)\ns=w['source']\n"
            f"if hashlib.sha256(s.encode()).hexdigest()!={expected!r}: raise ValueError('Observer changed')\n"
            "exec(s,{'r':w['request']})")
    result=subprocess.run(owner_command(n,loader),input=json.dumps({'source':code,'request':request}).encode(),
                          capture_output=True,timeout=15)
    require(result.returncode==0 and len(result.stdout)<=4096,'Cannot verify installed feedback worker')
    receipt=json.loads(result.stdout)
    require(receipt.get('host_uid')==n['uid'] and receipt.get('policy_sha256')==n['policy_sha256']
            and all(isinstance(receipt.get(k),str) and SHA.fullmatch(receipt[k])
                    for k in ('entrypoint_sha256','worker_sha256'))
            and receipt.get('dispatch_mode') in ('FEEDBACK_EXTENSION','DIRECT_TASK_WORKER','DIRECT_OWNER_WORKER'),
            'Worker observation differs from enrolled owner')
    return receipt


def feedback_worker_pin(n):
    """The verifier digest used by HOH and the MHC quote, behind any dispatcher."""
    return feedback_worker_identity(n)['worker_sha256']


def cancel(n,value):
    """Check original owner and execution before any mutating request."""
    from .program_launch import require
    rows=[r for r in value.get('plan',{}).get('candidates',[]) if r.get('node')==value.get('node')]
    require(len(rows)==1,'Original owner observation missing')
    previous=rows[0].get('observation',{}).get('owner_identity',{})
    require(set(previous)=={'host_uid','policy_sha256','runner_sha256','python_sha256'},
            'Original execution owner identity incomplete')
    verify(n,previous)
    raw=query(n,'show',value['run_id'])
    require(raw.get('key')==value['run_id'] and raw.get('input_sha256')==value['request']['input_sha256'],
            'Original execution input/key changed')
    require(all(raw.get(k)==v for k,v in previous.items()),'Original execution owner changed')
    if raw['status'] in {'SUCCEEDED','FAILED','CANCELLED'}:return raw
    require(raw.get('current_owner',raw).get('guarded_cancel_version')==1,
            'Owner needs guarded-cancel support; no unbound cancellation sent')
    request_hash=raw.get('request_sha256')
    require(isinstance(request_hash,str) and len(request_hash)==64,'Original execution request digest missing')
    guard={**previous,'input_sha256':value['request']['input_sha256'],'request_sha256':request_hash}
    return query(n,'cancel',value['run_id'],guard=guard)


def require_fresh_observation(value):
    from .program_launch import require
    observed = value.get('observed_at_epoch')
    require(type(observed) in (int, float), 'Cluster observation timestamp missing')
    age = time.time() - observed
    # A small clock skew can make an otherwise fresh owner observation appear
    # future-dated. Wait once for that bounded skew, then apply the unchanged
    # freshness rule to the original owner timestamp.
    if age < 0:
        require(age >= -FUTURE_OBSERVATION_CATCHUP_SECONDS, 'Cluster observation stale')
        time.sleep(-age)
    require(0 <= time.time() - observed <= 30, 'Cluster observation stale')


def observation(n):
    from .program_launch import AdmissionBlocked, require
    value=query(n)
    require_fresh_observation(value)
    require(value['active']<value['limits']['max_parallel'],'OWNER_BUSY')
    blockers=value.get('admission_blockers',[])
    disk={}
    if n.get('disk_request_version')==1:
        require(value.get('disk_request_version')==1 and value['max_run_bytes']==n['max_run_bytes'],'Disk protocol changed')
        retained = retained_storage_preflight(value, n)
        # Capacity blockers are decided with this program's effective bound by
        # eligibility; identity/unknown observation blockers remain absolute.
        blockers=[b for b in blockers if b not in {'DISK_RESERVE','Workspace disk reserve',
                    'Backing volume disk reserve','cache_root disk reserve','tmp_root disk reserve',
                    'Retained owner storage budget'}]
        disk={'owner_disk_room_bytes':value['disk_capacity_bytes'],'owner_max_disk_bytes':value['max_run_bytes']}
        if retained['status'] == 'BLOCKED':
            raise AdmissionBlocked('Retained owner storage budget', {'retained_storage': retained})
        disk['retained_storage'] = retained
    elif 'launch_disk_bytes' in n:
        disk['owner_default_disk_bytes'] = value.get('max_run_bytes')
        retained = {'schema': 'omc-retained-storage-preflight/1',
                    'status': 'NEEDS_OWNER_MEASUREMENT', 'requested_disk_bytes': None,
                    'next_action': 'OWNER_ADMISSION_RECHECK'}
        if 'Retained owner storage budget' in blockers:
            retained.update(status='BLOCKED', next_action='RELEASE_OWNER_STORAGE_OR_REDUCE_REQUEST')
            raise AdmissionBlocked('Retained owner storage budget', {'retained_storage': retained})
        disk['retained_storage'] = retained
    require(not blockers,'OWNER_DISK_ADMISSION: '+', '.join(blockers))
    ledger_scope, ledger_schema = value.get('ledger_scope_sha256'), value.get('ledger_scope_schema')
    if ledger_scope is not None or ledger_schema is not None:
        require(ledger_schema == 'omc-cluster-ledger-scope/1' and
                isinstance(ledger_scope, str) and re.fullmatch(r'[a-f0-9]{64}', ledger_scope),
                'Cluster ledger scope identity invalid')
    rollout_scope = value.get('rollout_scope_sha256')
    if rollout_scope is not None:
        require(ledger_scope is not None and type(value.get('rollout_guard_version')) is int and
                value['rollout_guard_version'] == 1 and isinstance(rollout_scope, str) and
                re.fullmatch('[0-9a-f]{64}', rollout_scope), 'Invalid guarded rollout scope')
    return {**disk,'physical_pool_uuid':value.get('physical_pool_uuid'),'at':value['observed_at_epoch'],'ttl':30,'available_bytes':value['available_bytes'],
            'bounded_tmp_sha256':value.get('bounded_tmp_sha256'),
            'writer_mount_verified': (type(value.get('writer_mount_binding_version')) is int and
                value['writer_mount_binding_version'] == 1 and (value.get('storage_binding') or {}).get('state') == 'VERIFIED'),
            'owner_reserve_bytes':value['limits']['reserve_bytes'],'owner_room_bytes':value['room_bytes'],
            'owner_state':value['enforcement'],'reservation':False,
            'owner_identity':{k:value[k] for k in ('host_uid','policy_sha256','runner_sha256','python_sha256')},
            **({'rollout_scope_sha256': rollout_scope} if rollout_scope is not None else {}),
            **({'ledger_scope_schema': ledger_schema, 'ledger_scope_sha256': ledger_scope}
               if ledger_scope is not None else {})}


def pin(n, argv, cwd):
    from .program_launch import require
    require(argv[:3]==[n['python'],n['runner'],'--task'] and len(argv)==4 and cwd==n['state_root'],'Installed cluster profile')
    verify(n,query(n));return n['python_sha256']


def prepare_request(n,p,profile,key,memory,data,directory, *, rollout_scope_sha256=None):
    from .program_launch import require
    from . import owner_receipt
    value=json.loads(data)
    task=profile['argv'][3]
    binding=value.get('settlement_binding')
    fields={'archive_sha256','revision'} | ({'settlement_binding'} if binding is not None else set())
    require(set(value)==fields,'Cluster workload fields')
    if binding is not None:
        require(task=='feedback-browser' and isinstance(binding,dict) and
                set(binding)=={'schema','job_id','terms_digest'} and
                binding['schema']=='mhc-hoh-test-credit-binding/1' and binding['job_id']==key and
                isinstance(binding['terms_digest'],str) and re.fullmatch(r'[0-9a-f]{64}',binding['terms_digest']),
                'TEST_CREDIT binding is only accepted for its exact feedback-browser run')
    request={**value,'key':key,'task':task,'memory_bytes':memory,
             'timeout_seconds':p['timeout_seconds'],'input_sha256':hashlib.sha256(data).hexdigest(),
             'policy_sha256':n['policy_sha256'],'runner_sha256':n['runner_sha256']}
    if n.get('disk_request_version')==1:
        request['disk_bytes']=min(p['max_disk_bytes'],n['max_run_bytes'])
    if p.get('write_policy') == 'BOUNDED_TEMPORARY' or profile.get('require_write_budget'):
        from . import bounded_tmp
        require('disk_bytes' in request and task != 'feedback-browser', 'Native bounded temporary output contract required')
        request['write_budget'] = {**bounded_tmp.limits(request['disk_bytes'],memory,p.get('max_write_inodes')),
                                   'helper_sha256':bounded_tmp.fingerprint()}
    if rollout_scope_sha256 is not None:
        request['rollout_scope_sha256'] = rollout_scope_sha256
    binding=owner_receipt.bind(n,request,request['input_sha256'],'cluster-job')
    owner_receipt.persist(directory,binding)
    return request,binding


def terminal_outputs(reply, limit):
    """Separate delivered output from a missing stream represented by empty text."""
    from .program_launch import require
    missing = reply.get('missing_output_files', [])
    require(isinstance(missing, list) and all(name in ('stdout','stderr') for name in missing),
            'Invalid cluster output availability')
    outputs, hashes = {}, {}
    for name in ('stdout','stderr'):
        text = reply.get(name, '')
        require(isinstance(text, str), 'Cluster output must be text')
        data = text.encode('utf-8')
        require(len(data) <= limit and (name not in missing or not data), 'Cluster output bound or availability')
        outputs[name] = data
        if name in reply and name not in missing:
            hashes[name] = hashlib.sha256(data).hexdigest()
    return outputs, hashes


def execute(n,p,profile,key,memory,data,directory, *, rollout_scope_sha256=None):
    from .program_launch import require,execute as transport
    from . import owner_receipt
    request,binding=prepare_request(n,p,profile,key,memory,data,directory,rollout_scope_sha256=rollout_scope_sha256)
    # A confirmed pre-admission refusal may be retried with the same run ID.
    # Wire files belong to this transport attempt, not the persistent run.
    with tempfile.TemporaryDirectory(prefix='wire-',dir=directory) as folder:
        wire=Path(folder)
        source=wire/'request';source.write_text(json.dumps(request));source.chmod(0o600)
        response=transport(command(n,'run'),directory,source,wire,p['timeout_seconds']+60,20*1024**2)
        require(response['transport_error'] is None and response['returncode']!=255,'Cluster transport uncertain; reconcile same ID')
        raw=json.loads((wire/'stdout').read_bytes())
    measurement_unavailable = False
    if raw.get('status') == 'REJECTED' and raw.get('reason') == 'RETAINED_STORAGE_MEASUREMENT_UNAVAILABLE':
        fields = {'schema', 'status', 'reason', 'execution_started', 'host_uid', 'policy_sha256',
                  'runner_sha256', 'python_sha256', 'key', 'input_sha256', 'request_sha256'}
        require(response['transport_error'] is None and response['returncode'] == 0 and set(raw) == fields and
                raw['schema'] == 'omc-cluster-admission-refusal/1' and raw['execution_started'] is False and
                all(raw.get(name) == binding['expected'][name] for name in
                    ('host_uid', 'policy_sha256', 'runner_sha256', 'python_sha256', 'key', 'input_sha256', 'request_sha256')),
                'Retained measurement refusal does not bind the original request')
        measurement_unavailable = True
    if raw.get('status')=='REJECTED' and (raw.get('reason') in {
            'OWNER_BUSY','MEMORY_RESERVE','DISK_RESERVE','Workspace disk reserve','Backing volume disk reserve','Retained owner storage budget'} or
            measurement_unavailable):
        return {'returncode':125,'transport_error':None,'admission_refused':raw['reason']}
    require(raw.get('status')!='REJECTED','Cluster owner rejected: '+str(raw.get('reason','')))
    verify(n,raw)
    require(raw.get('key')==key and raw.get('input_sha256')==request['input_sha256'] and
            raw.get('archive_sha256')==request['archive_sha256'],'Cluster output/input mismatch')
    limit=owner_receipt.verify(raw,binding)
    require(raw['status'] in {'SUCCEEDED','FAILED','CANCELLED'},'Cluster run not settled')
    outputs, hashes = terminal_outputs(raw, limit)
    for name, data in outputs.items():
        (directory/name).write_bytes(data)
        raw.pop(name, None)
    return {'returncode':0 if raw['status']=='SUCCEEDED' else (raw.get('returncode') or 125),
            'transport_error':None,'owner_receipt':raw,'owner_output_sha256':hashes}


def reconcile(n,value,directory, *, persist_outputs=True):
    from .program_launch import require
    from . import owner_receipt
    from .memory_tier import atomic
    raw=query(n,'show',value['run_id'])
    require(raw.get('key')==value['run_id'] and raw.get('input_sha256')==value['request']['input_sha256'],'Cluster job/input mismatch')
    previous=next(r for r in value['plan']['candidates'] if r['node']==value['node'])['observation']['owner_identity']
    require(all(raw.get(k)==v for k,v in previous.items()),'Original execution owner changed')
    previous_hashes = value.get('owner_output_sha256')
    prior = value.get('owner_receipt') or {}
    if prior.get('status') in {'SUCCEEDED','FAILED','CANCELLED'}:
        stable = ('status', 'returncode', 'effect_status', 'task_result', 'termination',
                  'reason', 'boot_id', 'unit_identity', 'finished_at_epoch')
        require(all(raw.get(k) == prior[k] for k in stable if k in prior),
                'Previously confirmed cluster outcome differs on replay')
    if raw['status'] not in {'SUCCEEDED','FAILED','CANCELLED'}:
        require(previous_hashes is None, 'Previously confirmed cluster execution is no longer terminal')
        return {**value,'status':'UNKNOWN','owner_status':raw['status']}
    modern = (value.get('native_request_binding') is not None or value.get('owner_receipt') or
              'binding_schema' in value.get('request', {}) or 'execution_binding_sha256' in value.get('request', {}) or
              any(Path(directory).glob('native-request-*.json')))
    binding = (owner_receipt.from_record(value,'cluster-job',directory) if modern
               else owner_receipt.legacy_cluster_wire_binding(value, directory))
    limit=owner_receipt.verify(raw,binding)
    owner_receipt.verify_legacy_cluster_terminal(raw, binding)
    outputs, hashes = terminal_outputs(raw, limit)
    if previous_hashes is not None:
        require(isinstance(previous_hashes, dict) and all(k in hashes and hashes[k] == v for k, v in previous_hashes.items()),
                'Previously delivered cluster output differs on replay')
    for name, data in outputs.items():
        if persist_outputs:
            atomic(directory/name, data)
            value[name] = str(directory/name)
            if name in hashes:
                value[name+'_sha256'] = hashes[name]
            else:
                value.pop(name+'_sha256', None)
    if persist_outputs:
        value['owner_output_sha256'] = hashes
    raw = {k: v for k, v in raw.items() if k not in outputs}
    value.update(status='SUCCEEDED' if raw['status']=='SUCCEEDED' else 'FAILED',
                 returncode=0 if raw['status']=='SUCCEEDED' else (raw.get('returncode') or 125),
                 owner_receipt=raw,reconciled_at=time.time(),transport_error=None)
    return value


def stage_size_args(n, size):
    """Negotiate the installed CLI, including pre-capability status versions."""
    from .program_launch import require
    observed = query(n)
    pool_uid = observed.get('physical_pool_uuid')
    require(pool_uid is None or pool_uid == n.get('physical_pool', {}).get('pool_uuid'),
            'PHYSICAL_POOL_BINDING_REQUIRED')
    if observed.get('stage_accepts_expected_bytes'):
        return ['--expected-bytes', str(size)]
    probe = subprocess.run(command(n, '--help'), input=b'', capture_output=True, timeout=30)
    if probe.returncode == 0 and len(probe.stdout) <= 16384 and b'--expected-bytes EXPECTED_BYTES' in probe.stdout:
        return ['--expected-bytes', str(size)]
    return []


def stage(n, emit, timeout=300, *, expected_sha256=None):
    """Stream an immutable archive twice: digest, then owner-admitted transfer.

    No local source tree or unbounded local archive is created.
    """
    from .program_launch import require
    class HashSink:
        def __init__(self):self.hash=hashlib.sha256();self.bytes=0
        def write(self,data):
            self.bytes+=len(data);require(self.bytes<=256*1024**2,'Staging archive bound')
            self.hash.update(data);return len(data)
        def flush(self):pass
    sink=HashSink();emit(sink);expected=sink.hash.hexdigest()
    if expected_sha256 is not None:
        require(expected == expected_sha256 and sink.bytes > 0, 'Archive bytes differ from the intended launch')
    size_args=stage_size_args(n,sink.bytes)
    if 'physical_pool' in n:
        from . import launch_pool
        require(size_args, 'Shared pool staging requires owner-enforced expected bytes')
        stage_id = hashlib.sha256(json.dumps([n['uid'], n['state_root'], expected],
                                             separators=(',', ':')).encode()).hexdigest()
        with launch_pool.stage_capacity(n['physical_pool'], sink.bytes, stage_id):
            result = _transfer_stage(n, emit, timeout, expected, size_args)
    else:
        result = _transfer_stage(n, emit, timeout, expected, size_args)
    if expected_sha256 is not None:
        require(type(result.get('bytes')) is int and result['bytes'] == sink.bytes, 'Staged archive size differs')
    return result


def _transfer_stage(n, emit, timeout, expected, size_args):
    from .program_launch import require
    process=subprocess.Popen(command(n,'stage','--sha256',expected,*size_args),stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE)
    timer=threading.Timer(timeout,process.kill);timer.start()
    try:
        stream=process.stdin
        try:emit(stream)
        except BrokenPipeError:pass
        finally:
            try:stream.close()
            except BrokenPipeError:pass
        process.stdin=None
        output,error=process.communicate(timeout=timeout)
        require(process.returncode==0,'Cluster archive staging failed: '+error.decode(errors='replace')[-500:]+' '+output.decode(errors='replace')[-500:])
        value=json.loads(output);require(value['status']=='READY' and value['sha256']==expected,'Staging identity mismatch')
        return value
    finally:
        timer.cancel()
        if process.poll() is None:process.kill();process.wait()
