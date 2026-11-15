"""Tiny live owner fixture: one parent, one sleeping child, exclusive start marker."""
import ctypes
from ctypes import wintypes
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import uuid

PAYLOAD=b'OMC bounded owner recovery canary v1\n'


def process_identity(pid):
    if sys.platform=='darwin':
        # lstart is stable for a living process. Its second-level precision can
        # conservatively report a reused PID as still live, never justify killing it.
        result=subprocess.run(['/bin/ps','-p',str(pid),'-o','lstart=','-o','stat='],
                              capture_output=True,text=True,timeout=5,env={**os.environ,'LC_ALL':'C'})
        if result.returncode==1 and not result.stdout.strip():return None
        assert result.returncode==0 and 0<len(result.stdout)<=512,'Process identity unavailable'
        created,state=result.stdout.strip().rsplit(None,1)
        return {'created':created,'running':not state.startswith('Z')}
    if os.name=='nt':
        k=ctypes.WinDLL('kernel32',use_last_error=True)
        k.OpenProcess.argtypes=[wintypes.DWORD,wintypes.BOOL,wintypes.DWORD]
        k.OpenProcess.restype=wintypes.HANDLE
        k.GetProcessTimes.argtypes=[wintypes.HANDLE]+[ctypes.POINTER(wintypes.FILETIME)]*4
        k.GetProcessTimes.restype=wintypes.BOOL
        k.WaitForSingleObject.argtypes=[wintypes.HANDLE,wintypes.DWORD]
        k.WaitForSingleObject.restype=wintypes.DWORD
        k.CloseHandle.argtypes=[wintypes.HANDLE]
        handle=k.OpenProcess(0x100000|0x1000,False,pid)
        if not handle:
            error=ctypes.get_last_error()
            if error==87:return None
            raise ctypes.WinError(error)
        try:
            times=[wintypes.FILETIME() for _ in range(4)]
            if not k.GetProcessTimes(handle,*(ctypes.byref(v) for v in times)):
                raise ctypes.WinError(ctypes.get_last_error())
            state=k.WaitForSingleObject(handle,0)
            if state not in (0,258):raise RuntimeError('Process state unavailable')
            return {'created':str((times[0].dwHighDateTime<<32)|times[0].dwLowDateTime),
                    'running':state==258}
        finally:k.CloseHandle(handle)
    path=Path('/proc')/str(pid)/'stat'
    try:parts=path.read_text().rpartition(')')[2].split()
    except FileNotFoundError:return None
    return {'created':parts[19],'running':parts[0]!='Z'}


def perform(root,seconds):
    assert 1<=seconds<=90
    root=Path(root)
    # An accidental duplicate invocation must not create another child.
    with (root/'canary-start.json').open('x') as out:
        child=subprocess.Popen([sys.executable,'-c','import time; time.sleep(180)'])
        marker={'key':root.name,'nonce':uuid.uuid4().hex,'pid':os.getpid(),'child_pid':child.pid,
                'parent_identity':process_identity(os.getpid()),'child_identity':process_identity(child.pid)}
        if sys.platform=='linux':
            marker['cgroup']=Path('/proc/self/cgroup').read_text().strip().split('::',1)[1]
            group=Path('/sys/fs/cgroup')/marker['cgroup'].lstrip('/')
            marker['memory_max']=(group/'memory.max').read_text().strip()
            marker['swap_max']=(group/'memory.swap.max').read_text().strip()
        json.dump(marker,out);out.flush();os.fsync(out.fileno())
    print('CANARY_START '+marker['nonce'],flush=True)
    time.sleep(seconds)
    value={'key':root.name,'nonce':marker['nonce'],'sha256':hashlib.sha256(PAYLOAD).hexdigest()}
    with (root/'canary-complete.json').open('x') as out:json.dump(value,out)
    print('CANARY_COMPLETE '+json.dumps(value,sort_keys=True),flush=True)
    return value


def inspect_run(root):
    root=Path(root)
    path=root/'canary-start.json'
    if not path.exists():return {'started':False}
    assert not path.is_symlink() and path.stat().st_size<=8192
    marker=json.loads(path.read_text());assert marker['key']==root.name
    live=[];processes={}
    for field,birth in [('pid','parent_identity'),('child_pid','child_identity')]:
        actual=process_identity(marker[field]);processes[field]=actual
        if actual and actual['running'] and actual['created']==marker[birth]['created']:live.append(field)
    answer={'started':True,'marker':marker,'live_canary_processes':live,'processes':processes,
            'cancel_exists':(root/'cancel').exists(),'complete':None}
    complete=root/'canary-complete.json'
    if complete.exists():
        assert complete.stat().st_size<=8192
        answer['complete']=json.loads(complete.read_text())
    if 'cgroup' in marker:
        expected='omc-ci-'+hashlib.sha256(root.name.encode()).hexdigest()[:24]+'.service'
        group=Path(marker['cgroup'])
        assert group.name==expected and '..' not in group.parts
        path=Path('/sys/fs/cgroup')/str(group).lstrip('/')/'cgroup.procs'
        try:answer['cgroup_procs']=path.read_text().split()
        except FileNotFoundError:answer['cgroup_procs']=[]
    return answer


if __name__=='__main__':
    metadata=json.loads((Path(__file__).parent/'cluster-input.json').read_text())
    result=Path(os.environ['OMC_CLUSTER_RESULT'])
    value=perform(result.parent,metadata['hold_seconds'])
    result.write_text(json.dumps({'state':'success','canary':value}))
