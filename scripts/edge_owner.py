"""Source-free edge execution through the host's installed systemd and utilities.

Uses OMC's existing launch records. The root-owned grant and aggregate cgroup
are independent of the company's observation-only compute coordinator.
"""
import hashlib
import gzip
import io
import json
from pathlib import Path
import subprocess
import time

CAP=512*1024**2


def query(n, argv, timeout=20):
    from .program_launch import remote, require
    r=subprocess.run(remote(n,argv),input=b'',capture_output=True,timeout=timeout)
    require(r.returncode==0 and len(r.stdout)<=65536,'Edge owner query failed: '+r.stderr.decode(errors='replace')[-300:])
    return r.stdout


def properties(raw):
    return dict(line.split('=',1) for line in raw.decode().splitlines() if '=' in line)


def grant(n):
    from .program_launch import require
    query(n,['test','!','-L',n['policy']]); query(n,['test','-f',n['policy']])
    meta=query(n,['stat','-c','%u %a',n['policy']]).decode().strip()
    require(meta=='0 644','Edge policy ownership/type')
    raw=query(n,['cat',n['policy']]);p=json.loads(raw)
    require(hashlib.sha256(raw).hexdigest()==n['policy_sha256'],'Edge policy revision changed')
    require(p['schema']=='omc-edge-owner/1' and p['enabled'] is True and p['host_uid']==n['uid'],'Edge owner disabled/identity')
    require(query(n,['sha256sum','/etc/machine-id']).decode().split()[0]==p['machine_id_sha256'],'Edge machine identity')
    return p


def observation(n):
    from .program_launch import require
    p=grant(n)
    values=query(n,['cat','/sys/fs/cgroup/memory/omcedge.slice/memory.limit_in_bytes',
                   '/sys/fs/cgroup/memory/omcedge.slice/memory.memsw.limit_in_bytes',
                   '/sys/fs/cgroup/cpu/omcedge.slice/cpu.cfs_quota_us',
                   '/sys/fs/cgroup/cpu/omcedge.slice/cpu.cfs_period_us',
                   '/sys/fs/cgroup/pids/omcedge.slice/pids.max']).split()
    require(list(map(int,values))==[CAP,CAP,50000,100000,32],'Edge kernel budget mismatch')
    raw=query(n,['cat','/proc/meminfo']).decode();mem={}
    for line in raw.splitlines():
        parts=line.split()
        if len(parts)==3 and parts[2]=='kB':mem[parts[0].rstrip(':')]=int(parts[1])*1024
    busy=query(n,['systemctl','list-units','--no-legend','--plain','--state=running,activating','omcedge-job-*.service'])
    require(not busy.strip(),'EDGE_OWNER_BUSY')
    retained=query(n,['systemctl','list-units','--no-legend','--plain','--all','omcedge-job-*.service']).splitlines()
    require(len(retained)<64,'Edge native result retention full; retire confirmed runs')
    disk = {}
    if 'launch_disk_bytes' in n:
        from .program_launch import workspace_headroom
        disk['workspace_disk'] = workspace_headroom(n, '/var/lib/omc-edge', n['launch_disk_bytes'], query)
    return {**disk,'at':time.time(),'ttl':30,'available_bytes':mem['MemAvailable'],'owner_room_bytes':CAP,
            'owner_reserve_bytes':p['reserve_bytes'],'reservation':False,
            'owner_state':'ROOT_SYSTEMD_CGROUP_V1','kernel_limits':{'ram_bytes':CAP,'ram_plus_swap_bytes':CAP,'cpu_cores':0.5,'tasks':32},
            'owner_identity':{'policy_sha256':n['policy_sha256'],'machine_id_sha256':p['machine_id_sha256']}}


def unit(key):return 'omcedge-job-'+hashlib.sha256(key.encode()).hexdigest()[:24]+'.service'


def run_directory(key):return '/var/lib/omc-edge/'+hashlib.sha256(key.encode()).hexdigest()[:24]


def send(n,argv,data):
    from .program_launch import remote,require
    r=subprocess.run(remote(n,argv),input=data,capture_output=True,timeout=20)
    require(r.returncode==0,'Edge data staging failed: '+r.stderr.decode(errors='replace')[-300:])


def verify_output(task,directory):
    from .program_launch import require
    data=(directory/'input').read_bytes();out=(directory/'stdout').read_bytes()
    require(len(data)<=1024**2 and len(out)<=2*1024**2,'Edge data/output bound')
    if task=='sha256-stdin':require(out==hashlib.sha256(data).hexdigest().encode()+b'  -\n','Edge hash result mismatch')
    elif task=='gzip-stdin':
        with gzip.GzipFile(fileobj=io.BytesIO(out)) as stream: restored=stream.read(1024**2+1)
        require(restored==data,'Edge gzip round-trip mismatch')
    else:raise ValueError('Edge output verifier unavailable')


def execute(n,p,profile,key,memory,data,directory):
    from .program_launch import require
    policy=grant(n); argv=profile['argv']
    require(argv in policy['commands'],'Edge command not enrolled')
    from .program_launch import eligibility
    observed = observation({**n, 'launch_disk_bytes':p['max_disk_bytes']})
    reason = eligibility(n, p, observed, memory, time.time())
    require(reason is None, reason)
    name=unit(key)
    old=query(n,['systemctl','show',name,'--property=LoadState']).decode()
    require('LoadState=not-found' in old,'Edge run already exists; reconcile it')
    retained=int(query(n,['sudo','-n','du','-sb','/var/lib/omc-edge']).split()[0])
    require(retained+3*1024**2<=256*1024**2,'Edge retained data budget')
    target=run_directory(key)
    query(n,['sudo','-n','mkdir','-m','750',target])
    query(n,['sudo','-n','chgrp','airobotics',target])
    metadata={'key':key,'input_sha256':hashlib.sha256(data).hexdigest(),'host_uid':n['uid'],
              'policy_sha256':n['policy_sha256'],'task':'sha256-stdin' if argv[0].endswith('sha256sum') else 'gzip-stdin'}
    for file,content in [('input',data),('request.json',json.dumps(metadata,sort_keys=True).encode())]:
        send(n,['sudo','-n','dd','of='+target+'/'+file,'conv=excl','status=none'],content)
    for file in ('stdout','stderr'):
        query(n,['sudo','-n','install','-o','airobotics','-g','airobotics','-m','600','/dev/null',target+'/'+file])
    if not (directory/'input').exists():(directory/'input').write_bytes(data);(directory/'input').chmod(0o600)
    require(query(n,['sudo','-n','sha256sum',target+'/input']).decode().split()[0]==metadata['input_sha256'],'Edge input transfer mismatch')
    args=['sudo','-n','systemd-run','--quiet','--no-block',
          '--unit='+name,'--slice=omcedge.slice','--service-type=exec',
          '--description=OMC edge '+key+' '+metadata['input_sha256'],
          '--property=User='+policy['user'],'--property=WorkingDirectory=/',
          '--property=Requires=omcedge-memory.service','--property=After=omcedge-memory.service',
          '--property=MemoryMax='+str(CAP),'--property=CPUQuota=50%','--property=TasksMax=16',
          '--property=RuntimeMaxSec='+str(min(p['timeout_seconds'],120)),
          '--property=KillMode=control-group','--property=RemainAfterExit=yes','--property=NoNewPrivileges=yes',
          '--property=ProtectSystem=strict','--property=ProtectHome=yes','--property=PrivateTmp=yes',
          '--property=PrivateDevices=yes','--property=RestrictAddressFamilies=AF_UNIX',
          '--property=ReadWritePaths='+target+'/stdout '+target+'/stderr',
          '--property=StandardInput=file:'+target+'/input','--property=StandardOutput=file:'+target+'/stdout',
          '--property=StandardError=file:'+target+'/stderr','--property=UMask=0077',
          '--','/usr/bin/flock','--nonblock','/var/lib/omc-edge/worker.lock',*argv]
    query(n,args)
    deadline=time.monotonic()+min(p['timeout_seconds'],120)+15
    while True:
        receipt=read_result(n,key)
        if receipt['termination_confirmed']:break
        require(time.monotonic()<deadline,'Edge termination deadline; reconcile same run')
        time.sleep(.5)
    fetch_output(n,key,directory,p['max_output_bytes'])
    require(receipt['termination_confirmed'],'Edge termination unconfirmed')
    if receipt['status']=='SUCCEEDED':
        verify_output('sha256-stdin' if argv[0].endswith('sha256sum') else 'gzip-stdin',directory)
        receipt['output_verified']=True
    return {'returncode':0 if receipt['status']=='SUCCEEDED' else 125,'transport_error':None,'owner_receipt':receipt}


def fetch_output(n,key,directory,limit=1024**2):
    from .program_launch import remote,require
    total=0
    for file in ('stdout','stderr'):
        r=subprocess.run(remote(n,['sudo','-n','head','-c',str(limit+1),run_directory(key)+'/'+file]),
                         input=b'',capture_output=True,timeout=20)
        require(r.returncode==0,'Edge output unavailable');total+=len(r.stdout)
        require(total<=limit,'Edge output bound')
        (directory/file).write_bytes(r.stdout);(directory/file).chmod(0o600)


def read_result(n,key):
    grant(n)
    fields=properties(query(n,['systemctl','show',unit(key),'--property=LoadState,ActiveState,SubState,Result,ExecMainStatus,ExecMainCode,MainPID,InvocationID,MemoryMax,CPUQuotaPerSecUSec,TasksMax,ControlGroup,Description']))
    from .program_launch import require
    require(fields.get('Description','').startswith('OMC edge '+key+' '),'Edge unit ownership mismatch')
    done=fields.get('MainPID')=='0' and fields.get('SubState') in {'exited','dead','failed'} and fields.get('InvocationID')
    success=done and fields.get('Result')=='success' and fields.get('ExecMainStatus')=='0' and fields.get('ExecMainCode')=='1'
    return {'host_uid':n['uid'],'unit':unit(key),'policy_sha256':n['policy_sha256'],
            'status':'SUCCEEDED' if success else 'FAILED' if done else 'UNKNOWN',
            'termination_confirmed':bool(done),'properties':fields}


def cancel(n,key):
    grant(n);before=read_result(n,key)
    if not before['termination_confirmed']:
        query(n,['sudo','-n','systemctl','kill','--signal=TERM','--kill-who=all',unit(key)])
        deadline=time.monotonic()+20
        while time.monotonic()<deadline:
            current=read_result(n,key)
            if current['termination_confirmed']:return {**current,'cancellation_requested':True}
            time.sleep(.5)
        return {**current,'cancellation_requested':True}
    return before


def retire(n,key):
    from .program_launch import require
    value=read_result(n,key);require(value['termination_confirmed'],'Do not retire an unconfirmed job')
    query(n,['sudo','-n','systemctl','stop',unit(key)])
    return {**value,'retired':True}


def reconcile(n,value,directory):
    from .program_launch import require
    selected=next(r for r in value['plan']['candidates'] if r['node']==value['node'])
    require(selected['observation']['owner_identity']['policy_sha256']==n['policy_sha256'],
            'Edge owner policy changed')
    receipt=read_result(n,value['run_id'])
    require(receipt['properties']['Description'].endswith(value['request']['input_sha256']),'Edge request identity mismatch')
    if not receipt['termination_confirmed']:return {**value,'status':'UNKNOWN','owner_receipt':receipt}
    fetch_output(n,value['run_id'],directory)
    if receipt['status']=='SUCCEEDED':verify_output(value['request']['program'],directory);receipt['output_verified']=True
    return {**value,'status':receipt['status'],'returncode':0 if receipt['status']=='SUCCEEDED' else 125,
            'owner_receipt':receipt,'transport_error':None,'reconciled_at':time.time(),
            'stdout':str(directory/'stdout'),'stderr':str(directory/'stderr'),
            'stdout_sha256':hashlib.sha256((directory/'stdout').read_bytes()).hexdigest()}
