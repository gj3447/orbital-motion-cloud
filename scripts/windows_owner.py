"""DW adapter to the installed Windows owner; never treats SSH exit as job success."""
import base64
import hashlib
import json
from pathlib import Path, PureWindowsPath
import subprocess
import tempfile
import time


def require(value, message):
    if not value: raise ValueError(message)


def absolute(value):
    require(isinstance(value,str) and PureWindowsPath(value).is_absolute()
            and not value.startswith(('\\\\','//')) and not any(x in value for x in ('\x00','\n','\r')),
            'Local Windows absolute path required')
    return value


def command(n, action, key=None):
    from .program_launch import SSH
    args=[n['python'],n['runner'],'--config',n['config'],action]
    if key: args+=['--key',key]
    values=','.join("'"+x.replace("'","''")+"'" for x in args)
    script="$ProgressPreference='SilentlyContinue'; $a=@("+values+"); & $a[0] @($a[1..($a.Count-1)]); exit $LASTEXITCODE"
    encoded=base64.b64encode(script.encode('utf-16-le')).decode()
    require(len(n['ssh'])==1,'Windows owner requires its registered direct SSH alias')
    return [*SSH,n['ssh'][0],'powershell.exe -NoProfile -NonInteractive -EncodedCommand '+encoded]


def validate_identity(n, value):
    for key in ('host_uid','policy_sha256','runner_sha256','python_sha256'):
        expected=n['uid'] if key=='host_uid' else n[key]
        require(value.get(key)==expected,'Windows owner identity/revision mismatch: '+key)


def query(n, action='status', key=None):
    r=subprocess.run(command(n,action,key),input=b'',capture_output=True,timeout=20)
    require(len(r.stdout)<=24*1024**2,'Windows response bound')
    require(r.returncode==0,'Windows owner query failed: '+r.stderr.decode(errors='replace')[-300:])
    value=json.loads(r.stdout); validate_identity(n,value)
    return value


def observation(n):
    from .windows_job import WORKSPACE_GROWTH_BYTES
    raw=query(n); require(raw['schema']=='omc-windows-status/1','Windows status schema')
    require(0<=time.time()-raw['observed_at_epoch']<=30,'Windows status stale/clock skew')
    require(not raw['busy'],'WINDOWS_OWNER_BUSY')
    require(type(raw.get('disk_free_bytes')) is int and raw['disk_free_bytes'] >= 2*1024**3 + WORKSPACE_GROWTH_BYTES, 'Windows disk reserve')
    system=raw.get('system_disk')
    require(isinstance(system,dict) and type(system.get('free_bytes')) is int and
            type(system.get('reserve_bytes')) is int and system['reserve_bytes']>=2*1024**3,
            'Windows system disk not observed; refresh owner capability')
    # Older owners do not report whether both paths share a volume.
    growth = 0 if system.get('workspace_on_system_volume') is False else WORKSPACE_GROWTH_BYTES
    require(system['free_bytes']>=system['reserve_bytes']+growth,'SYSTEM_DISK_RESERVE')
    if n.get('requested_task','').startswith('torch-'):
        gpu=raw.get('gpu_execution') or {}; require(gpu.get('enabled') is True,'GPU execution disabled')
        devices=[d for d in raw['gpu']['devices'] if d['uuid']==gpu['uuid']]
        require(len(devices)==1,'GPU identity unavailable'); d=devices[0]
        require(d['total_bytes']-d['used_bytes']>=gpu['allocator_bytes']+gpu['reserve_bytes'],'GPU_MEMORY_RESERVE')
        require(d['utilization_percent']<=20,'GPU_BUSY')
    space = (raw['disk_free_bytes'],2*1024**3)
    if growth and system['free_bytes']-system['reserve_bytes'] < space[0]-space[1]:
        space = (system['free_bytes'],system['reserve_bytes'])
    return {'at':raw['observed_at_epoch'],'ttl':30,'available_bytes':raw['resources']['available_bytes'],
            'owner_reserve_bytes':raw['limits']['reserve_bytes'],
            'owner_room_bytes':raw['limits']['max_memory_bytes'],'owner_state':'WINDOWS_JOB_OBJECT',
            'reservation':False,'cpu_percent':raw['resources']['cpu_percent'],
            'system_disk':system,
            'workspace_disk':{'requested_bytes':WORKSPACE_GROWTH_BYTES,'available_bytes':space[0],'reserve_bytes':space[1]},
            'tasks':raw['tasks'],'owner_identity':{k:raw[k] for k in
                       ('host_uid','policy_sha256','runner_sha256','python_sha256')}}


def pin(n, argv, cwd):
    require(argv[:3]==[n['python'],n['runner'],'--worker'] and len(argv)==4,'Installed Windows task profile')
    require(cwd==n['state_root'],'Windows task working directory')
    raw=query(n); require(argv[3] in raw['tasks'],'Windows task not enrolled')
    return raw['python_sha256']


def prepare_request(n,p,profile,key,memory,data,directory):
    from . import owner_receipt
    request={'key':key,'task':profile['argv'][3],'memory_bytes':memory,
             'timeout_seconds':p['timeout_seconds'],'output_limit':p['max_output_bytes'],
             'input_base64':base64.b64encode(data).decode(),
             'policy_sha256':n['policy_sha256'],'runner_sha256':n['runner_sha256']}
    binding=owner_receipt.bind(n,request,hashlib.sha256(data).hexdigest(),'windows-job')
    owner_receipt.persist(directory,binding)
    return request,binding


def execute(n, p, profile, key, memory, data, directory):
    from .program_launch import execute as transport
    from . import owner_receipt
    request,binding=prepare_request(n,p,profile,key,memory,data,directory)
    # Only the one request input and bounded wire output exist temporarily.
    with tempfile.TemporaryDirectory(prefix='transport-',dir=directory) as temporary:
        temp=Path(temporary); source=temp/'request'; source.write_text(json.dumps(request)); source.chmod(0o600)
        # The worker's execution deadline is unchanged; allow the native owner
        # its bounded kernel-termination readback before the transport expires.
        from .windows_job import TERMINATION_GRACE_SECONDS
        wire=transport(command(n,'run'),directory,source,temp,p['timeout_seconds']+TERMINATION_GRACE_SECONDS,
                       2*p['max_output_bytes']+65536)
        require(wire['transport_error'] is None and wire['returncode']!=255,'Windows transport uncertain; use reconcile')
        raw=json.loads((temp/'stdout').read_bytes())
        if raw.get('status')=='REJECTED': raise ValueError('Windows owner rejected: '+raw.get('reason',''))
        validate_identity(n,raw)
        require(raw.get('key')==key and raw.get('task')==request['task'] and
                raw.get('input_sha256')==hashlib.sha256(data).hexdigest(),'Windows result/input identity')
        owner_receipt.verify(raw,binding)
        require(raw.get('status') in {'SUCCEEDED','FAILED','CANCELLED'} and raw.get('active_processes_after')==0,
                'Windows termination unconfirmed; use reconcile')
        outputs={name:base64.b64decode(raw.get(name+'_base64',''),validate=True) for name in ('stdout','stderr')}
        require(all(len(contents)<=p['max_output_bytes'] for contents in outputs.values()),'Windows output bound')
        for name,contents in outputs.items():
            (directory/name).write_bytes(contents); (directory/name).chmod(0o600)
        require(raw.get('status') in {'SUCCEEDED','FAILED','CANCELLED'} and raw.get('active_processes_after')==0,
                'Windows termination unconfirmed; use reconcile')
        return {'returncode':0 if raw['status']=='SUCCEEDED' else (raw.get('returncode') or 125),
                'transport_error':None,'owner_receipt':{k:v for k,v in raw.items() if not k.endswith('_base64')}}


def reconcile(n, value, directory):
    """Read the same owner run after a lost reply; never starts another task."""
    from . import owner_receipt
    old=next(r for r in value['plan']['candidates'] if r['node']==value['node'])['observation']['owner_identity']
    validate_identity(n,old)
    raw=query(n,'show',value['run_id'])
    require(raw.get('key')==value['run_id'] and raw.get('input_sha256')==value['request']['input_sha256'],
            'Owner run/input mismatch')
    if raw.get('status') not in {'SUCCEEDED','FAILED','CANCELLED'}:
        return {**value,'status':'UNKNOWN','owner_status':raw.get('status'),'reconciled_at':time.time()}
    require(raw.get('active_processes_after')==0,'Owner termination unconfirmed')
    limit=owner_receipt.verify(raw,owner_receipt.from_record(value,'windows-job',directory))
    outputs={name:base64.b64decode(raw.get(name+'_base64',''),validate=True) for name in ('stdout','stderr')}
    require(all(len(data)<=limit for data in outputs.values()),'Owner result bound')
    for name in ('stdout','stderr'):
        data=outputs[name]
        (directory/name).write_bytes(data); (directory/name).chmod(0o600)
        value[name]=str(directory/name)
    value.update(status='SUCCEEDED' if raw['status']=='SUCCEEDED' else 'FAILED',
        returncode=0 if raw['status']=='SUCCEEDED' else (raw.get('returncode') or 125),
        transport_error=None,owner_receipt={k:v for k,v in raw.items() if not k.endswith('_base64')},
        stdout_sha256=hashlib.sha256((directory/'stdout').read_bytes()).hexdigest(),reconciled_at=time.time())
    return value
