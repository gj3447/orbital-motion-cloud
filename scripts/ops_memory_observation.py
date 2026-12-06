"""Version-bound continuity of the existing OMC supervisor and owner samples."""
from datetime import datetime,timezone
import hashlib
import json
import math
import os
from pathlib import Path
import shlex
import stat
import subprocess
import time

from . import ops_memory_work as work

ROOT=work.ROOT
OWNER=ROOT.parent/'METAHUMOTONIC_DASHBOARD'
EXTRA=('scripts/resource_judgment.py','programs/resource-verdicts.json','scripts/ops_memory_observation.py','scripts/ops_memory_loop.py','scripts/memory_checkpoint.py','scripts/ops_browser_memory.py','scripts/kv_tier_contract.py',
       'scripts/kv_document_inputs.py','scripts/ops_kv_work.py','scripts/memory_consumer.py',
       'deploy/install_kv_tier.py','deploy/configure_ops_stack.py',
       'deploy/install_resource_native.py','deploy/configure_kv_registry.py','deploy/retire_kv_operation.py','native/kv_server_entry.c')


def native_admission_pins():
    """Bind the selected immutable admission implementation and static policy.

    Never pin changing pool samples, leases, waiters or receipts: those are
    workload observations, not a new implementation on every tick.
    """
    launcher=Path.home()/'.local/bin/proxmox-scratch';info=launcher.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_uid!=os.getuid() or info.st_mode&0o022:raise ValueError('Native launcher ownership changed')
    raw=launcher.read_bytes()
    if len(raw)>16384:raise ValueError('Native launcher bound')
    lines=[line.strip() for line in raw.decode().splitlines() if line.strip() and not line.startswith('#')]
    argv=shlex.split(lines[0]) if len(lines)==1 else []
    if len(argv)!=4 or argv[:2]!=['exec','/usr/bin/python3'] or argv[-1]!='$@':raise ValueError('Native launcher contract changed')
    entry=Path(argv[2]);base=Path.home()/'.local/lib/orca-setting/storage-guard'
    if entry.resolve()!=entry or not entry.is_relative_to(base) or entry.name!='run.py':raise ValueError('Native runtime binding changed')
    config=Path('/etc/storage-guard/dev.json');registry=Path(work.native_registry()['path'])
    policy=registry/'admission-policy.json';work.private_json(policy,16384)
    result={'native-admission:launcher':hashlib.sha256(raw).hexdigest(),
            'native-admission:config':hashlib.sha256(config.read_bytes()).hexdigest(),
            'native-admission:policy':hashlib.sha256(policy.read_bytes()).hexdigest()}
    for name in ('/usr/local/bin/proxmox-scratch','/usr/local/bin/storage-guard','/usr/local/lib/orca-setting/storage_guard.py'):
        path=Path(name);info=path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_uid!=0 or info.st_mode&0o022 or info.st_size>1024**2:raise ValueError('System admission entry ownership changed')
        result['native-admission-system:'+name]=hashlib.sha256(path.read_bytes()).hexdigest()
    files=sorted([*entry.parent.glob('*.py'),*entry.parent.glob('*.json')])
    if not 1<=len(files)<=32:raise ValueError('Native runtime file bound')
    for path in files:
        info=path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_uid!=os.getuid() or info.st_mode&0o022 or info.st_size>1024**2:raise ValueError('Native runtime file changed')
        result['native-admission-runtime:'+path.name]=hashlib.sha256(path.read_bytes()).hexdigest()
    return result

def pins():
    value=work.source_pins()
    value.update({p:hashlib.sha256((ROOT/p).read_bytes()).hexdigest() for p in EXTRA})
    value.update(native_admission_pins())
    for p in ('scripts/resource_health.py','scripts/resource_kv.py','scripts/resource_kv_documents.py',
              'scripts/resource_native.py','scripts/resource_remote.py','scripts/resource_broker.py',
              'graph/resource-policy.json','.cache/resource-broker/native-endpoints.json'):
        value['owner:'+p]=hashlib.sha256((OWNER/p).read_bytes()).hexdigest()
    # Static owner registrations and the deployed artifact pin belong to the
    # candidate. Per-operation records are normal workload state, not a new
    # candidate on every request. Never expose private registration contents.
    for path in sorted((ROOT/'native/p2p-transfer/src').rglob('*.rs')):
        value[str(path.relative_to(ROOT))]=hashlib.sha256(path.read_bytes()).hexdigest()
    return value

LOADED=pins()

def current(config):
    from .ops import digest
    values=pins()
    return {'digest':digest({'implementation':values,'work_policy':config['memory_work'],'kv_work_policy':config.get('kv_work')}),
            'loaded':values==LOADED and work.source_pins()==work.LOADED_SOURCE_PINS}


def owner_window(since):
    from .rebalance_broker import owner_call
    return owner_call(OWNER,'health','--since',datetime.fromtimestamp(since,timezone.utc).isoformat(),timeout=20)


def window_epoch(text):
    value=datetime.fromisoformat(text.replace('Z','+00:00'))
    if value.tzinfo is None:raise ValueError('Owner window time has no timezone')
    return value.timestamp()


def validate_owner_window(native,since,checked_at):
    required={'host:dev-01','host:pve','host:dgx'}
    if native.get('schema')!='resource-candidate-health/1':raise ValueError('Owner window schema differs')
    if native.get('status') not in {'PENDING','UNKNOWN','OBSERVATION_WINDOW_ACCEPTED'}:raise ValueError('Unknown owner window status')
    if abs(window_epoch(native['requested_since'])-since)>0.001:raise ValueError('Owner proof belongs to another activation window')
    observed=window_epoch(native['observed_at'])
    if not -1<=checked_at-observed<=90 or not required<=set(native['required_hosts']):raise ValueError('Owner proof is stale or misses required hosts')
    if native['status']!='OBSERVATION_WINDOW_ACCEPTED':return
    first=window_epoch(native['first_at']);last=window_epoch(native['last_at'])
    span=native['measured_span_seconds'];gap=native['max_gap_seconds'];count=native['sample_count']
    if not (type(span) in (int,float) and math.isfinite(span) and span>=86400 and
            type(gap) in (int,float) and math.isfinite(gap) and 0<gap<=90 and
            type(count) is int and count>=961 and abs(last-first-span)<=0.001 and
            0<=observed-last<=90 and 0<=first-max(since,observed-25*3600)<=90):
        raise ValueError('Incomplete 24-hour owner evidence')
    deltas=native['os_visible_oom_deltas'];parent=native['ct307_oom_deltas'];identities=native['namespace_identities']
    if (native.get('reasons')!=[] or any(type(deltas.get(uid)) is not int or deltas[uid]!=0 for uid in required)
            or any(type(parent.get(k)) is not int or parent[k]!=0 for k in ('oom','oom_kill'))
            or any(not isinstance(identities.get(uid),list) or len(identities[uid])!=3 or not all(isinstance(x,str) and x for x in identities[uid]) for uid in required)):
        raise ValueError('Owner proof contains missing identity or OOM evidence')


def observe(config,previous,*,now=None,reader=owner_window,identity=None):
    supplied_now=now is not None
    now=time.time() if now is None else now
    identity=current(config) if identity is None else identity
    old=previous or {};reason=None
    if old.get('candidate_digest')!=identity['digest']:reason='CANDIDATE_CHANGED'
    elif not 0<=now-old.get('last_tick_epoch',0)<=90:reason='SUPERVISOR_GAP'
    elif identity['loaded'] and old.get('status')=='IMPLEMENTATION_DRIFT':reason='CANDIDATE_ACTIVATED'
    value={'schema':'omc-memory-supervision/1','candidate_digest':identity['digest'],
           'started_epoch':now if reason else old['started_epoch'],'last_tick_epoch':now,
           'samples':1 if reason else old.get('samples',0)+1,
           'max_tick_gap_seconds':0 if reason else max(old.get('max_tick_gap_seconds',0),now-old['last_tick_epoch'])}
    if reason and old:
        value['previous_window']={'candidate_digest':old.get('candidate_digest'),'started_epoch':old.get('started_epoch'),
                                  'last_tick_epoch':old.get('last_tick_epoch'),'reason':reason}
    elif old.get('previous_window'):value['previous_window']=old['previous_window']
    if not identity['loaded']:
        value.update(status='IMPLEMENTATION_DRIFT',reason='Loaded and current source differ; new effects are held')
        return value
    try:
        native=reader(value['started_epoch'])
        value['owner_window']=native
        validate_owner_window(native,value['started_epoch'],now if supplied_now else time.time())
        value['status']=('ACCEPTED' if native.get('status')=='OBSERVATION_WINDOW_ACCEPTED'
                         and now-value['started_epoch']>=86400 else 'OBSERVING')
    except (OSError,ValueError,KeyError,TypeError,subprocess.SubprocessError) as error:
        value.update(status='OBSERVATION_UNAVAILABLE',reason=str(error)[:400])
    return value
