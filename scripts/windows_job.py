"""Installed personal Windows execution owner; stdlib, one bounded Job Object.

The authenticated account owns this configuration. It is resource containment,
not an untrusted-code sandbox. Company machines are not enrolled by discovery.
"""
import argparse
import base64
import csv
from contextlib import nullcontext
import ctypes as ct
from ctypes import wintypes as wt
import gzip
import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath, PureWindowsPath
import re
import runpy
import shutil
import stat
import subprocess
import sys
import time

MIB = 1024 ** 2
TERMINATION_GRACE_SECONDS = 30
WORKSPACE_GROWTH_BYTES = 64*MIB
SYSTEM_DISK_RESERVE_BYTES = 2*1024**3
TASKS = {'sha256-stdin', 'gzip-stdin', 'python-version', 'python-unittest-bundle'}
GPU_TASKS = {'torch-inference-bundle', 'torch-training-bundle'}
TASKS |= GPU_TASKS


def require(value, message):
    if not value:
        raise ValueError(message)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def encoded(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()


def write(path, value):
    temporary = path.with_suffix('.writing')
    with temporary.open('wb') as stream:
        stream.write(encoded(value)); stream.flush(); os.fsync(stream.fileno())
    os.replace(temporary, path)


def policy(path):
    raw = Path(path).read_bytes(); require(len(raw) <= 16384, 'Policy size')
    p = json.loads(raw)
    require(p['schema'] == 'omc-windows-owner/1' and p['enabled'] is True, 'Owner disabled')
    require(p['host_uid'] == 'host:windows-metahumo', 'Personal Windows owner identity')
    require(128*MIB <= p['max_memory_bytes'] <= 8*1024*MIB, 'Memory cap')
    require(p['reserve_bytes'] >= 8*1024*MIB, 'Host reserve')
    require(1 <= p['cpu_rate'] <= 5000 and 1 <= p['max_seconds'] <= 7200, 'CPU/time cap')
    require(1 <= p['max_output_bytes'] <= 8*MIB and p['max_state_bytes'] <= 1024*MIB, 'Storage cap')
    require(set(p['tasks']) <= TASKS, 'Unknown task')
    require(Path(p['state_root']).is_absolute(), 'State path')
    require(digest(Path(sys.executable).read_bytes()) == p['python_sha256'], 'Python executable changed')
    if set(p['tasks']) & GPU_TASKS:
        gpu=p['gpu']; require(gpu['enabled'] is True, 'GPU owner disabled')
        require(128*MIB <= gpu['allocator_bytes'] <= 4*1024*MIB and gpu['reserve_bytes'] >= 2*1024*MIB, 'GPU budget')
        require(digest(Path(gpu['python']).read_bytes()) == gpu['python_sha256'], 'GPU Python changed')
        require(digest(Path(gpu['manifest']).read_bytes()) == gpu['manifest_sha256'], 'GPU environment manifest changed')
    p['policy_sha256'] = digest(raw)
    p['_path'] = str(Path(path).resolve())
    return p


def identity(p):
    return {'host_uid': p['host_uid'], 'policy_sha256': p['policy_sha256'],
            'runner_sha256': digest(Path(__file__).read_bytes()),
            'python_sha256': digest(Path(sys.executable).read_bytes())}


def windows_system_root():
    k=ct.WinDLL('kernel32',use_last_error=True)
    k.GetSystemWindowsDirectoryW.argtypes=[wt.LPWSTR,wt.UINT]
    k.GetSystemWindowsDirectoryW.restype=wt.UINT
    buffer=ct.create_unicode_buffer(32768)
    count=k.GetSystemWindowsDirectoryW(buffer,len(buffer))
    require(0<count<len(buffer),'Windows system directory observation failed')
    root=PureWindowsPath(buffer.value).anchor
    require(re.fullmatch(r'[A-Za-z]:\\',root),'Unsupported system volume')
    return root


def system_disk(p):
    reserve=p.get('system_disk_reserve_bytes',SYSTEM_DISK_RESERVE_BYTES)
    require(type(reserve) is int and reserve>=SYSTEM_DISK_RESERVE_BYTES,'System disk reserve policy')
    root=windows_system_root();free=shutil.disk_usage(root).free
    shared = bool(p.get('state_root')) and os.stat(p['state_root']).st_dev == os.stat(root).st_dev
    growth = WORKSPACE_GROWTH_BYTES if shared else 0
    return {'root':root,'free_bytes':free,'reserve_bytes':reserve,'workspace_on_system_volume':shared,
            'eligible':free>=reserve+growth}


def resources():
    class Memory(ct.Structure):
        _fields_ = [('length', wt.DWORD), ('load', wt.DWORD)] + [(n, ct.c_ulonglong) for n in
            ('total', 'available', 'page_total', 'page_available', 'virtual_total', 'virtual_available', 'extended')]
    k = ct.WinDLL('kernel32', use_last_error=True)
    m = Memory(); m.length = ct.sizeof(m)
    require(k.GlobalMemoryStatusEx(ct.byref(m)), 'Memory observation failed')
    def sample():
        values = [ct.c_ulonglong() for _ in range(3)]
        require(k.GetSystemTimes(*(ct.byref(v) for v in values)), 'CPU observation failed')
        return [v.value for v in values]
    first = sample(); time.sleep(.2); second = sample()
    idle, kernel, user = [b-a for a,b in zip(first, second)]; total = kernel+user
    return {'total_bytes': m.total, 'available_bytes': m.available,
            'commit_available_bytes': m.page_available, 'cpu_count': os.cpu_count(),
            'cpu_percent': round(100*(1-idle/total), 2) if total > 0 else None,
            'cpu_method': 'GetSystemTimes two samples 200ms; not reserved cores'}


def gpu_status():
    exe = shutil.which('nvidia-smi')
    if not exe: return {'status': 'UNAVAILABLE', 'devices': []}
    try:
        result = subprocess.run([exe, '--query-gpu=uuid,name,utilization.gpu,memory.used,memory.total',
                                 '--format=csv,noheader,nounits'], capture_output=True, timeout=5, check=True)
        rows = list(csv.reader(result.stdout.decode().splitlines()))
        return {'status': 'OBSERVED', 'devices': [{'uuid': r[0].strip(), 'name': r[1].strip(),
            'utilization_percent': float(r[2]), 'used_bytes': int(r[3])*MIB,
            'total_bytes': int(r[4])*MIB, 'shared_memory': False} for r in rows],
            'admission': 'NOT_A_GPU_RESERVATION'}
    except (ValueError, OSError, subprocess.SubprocessError):
        return {'status': 'UNAVAILABLE', 'devices': []}


class Lock:
    def __init__(self, path): self.path = path
    def __enter__(self):
        import msvcrt
        self.file = self.path.open('a+b')
        self.file.seek(0)
        try: msvcrt.locking(self.file.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            self.file.close(); raise ValueError('OWNER_BUSY')
        return self
    def __exit__(self, *unused):
        import msvcrt
        self.file.seek(0); msvcrt.locking(self.file.fileno(), msvcrt.LK_UNLCK, 1); self.file.close()


def status(p):
    root = Path(p['state_root']); root.mkdir(parents=True, exist_ok=True)
    busy = False
    try:
        with Lock(root/'owner.lock'): pass
    except ValueError: busy = True
    return {'schema': 'omc-windows-status/1', **identity(p), 'observed_at_epoch': time.time(),
            'resources': resources(), 'gpu': gpu_status(), 'busy': busy,
            'disk_free_bytes': shutil.disk_usage(root).free,
            'system_disk':system_disk(p),
            'limits': {k: p[k] for k in ('reserve_bytes', 'max_memory_bytes', 'cpu_rate', 'max_seconds')},
            'tasks': p['tasks'], 'gpu_execution': p.get('gpu'),
            'python': sys.version.split()[0], 'hostname': os.environ.get('COMPUTERNAME')}


def bundle_files(raw):
    value = json.loads(raw)
    require(value.get('schema') == 'omc-python-test-bundle/1', 'Bundle schema')
    require(0 < len(value['files']) <= 128, 'Bundle file count')
    total = 0
    for name, contents in value['files'].items():
        path = PurePosixPath(name)
        require(not path.is_absolute() and '\\' not in name and ':' not in name
                and '..' not in path.parts and path.suffix == '.py', 'Unsafe bundle path')
        require(all(re.fullmatch(r'[a-zA-Z0-9_.-]+', x) for x in path.parts), 'Bundle path characters')
        total += len(contents.encode()); require(total <= MIB, 'Bundle bytes')
    require(0 < len(value['tests']) <= 32 and all(re.fullmatch(r'[A-Za-z_]\w*(\.[A-Za-z_]\w*)*', x)
                                              for x in value['tests']), 'Test module names')
    return value


def gpu_input(raw):
    value=json.loads(raw)
    require(set(value)=={'schema','files','entrypoint','parameters'} and value['schema']=='omc-gpu-python-bundle/1', 'GPU bundle schema')
    bundle_files(encoded({'schema':'omc-python-test-bundle/1','files':value['files'],'tests':['validate_only']}))
    require(value['entrypoint'] in value['files'] and isinstance(value['parameters'],dict), 'GPU entrypoint/parameters')
    return value


def gpu_admission(p):
    gpu=p['gpu']; raw=gpu_status()
    require(raw['status']=='OBSERVED', 'GPU observation unavailable')
    devices=[d for d in raw['devices'] if d['uuid']==gpu['uuid']]
    require(len(devices)==1, 'GPU identity mismatch')
    d=devices[0]
    require(d['total_bytes']-d['used_bytes']>=gpu['allocator_bytes']+gpu['reserve_bytes'], 'GPU_MEMORY_RESERVE')
    require(d['utilization_percent']<=20, 'GPU_BUSY')
    return d


def gpu_worker(task, raw, config):
    p=json.loads(Path(config).read_text()); gpu=p['gpu']; value=gpu_input(raw)
    require(gpu['enabled'] is True and task in p['tasks'], 'GPU task disabled')
    require(digest(Path(sys.executable).read_bytes())==gpu['python_sha256'], 'GPU Python identity')
    os.environ['CUDA_VISIBLE_DEVICES']=gpu['uuid']
    import torch
    require(torch.__version__==gpu['torch_version'] and torch.version.cuda==gpu['cuda_version'], 'GPU runtime version')
    require(torch.cuda.is_available() and torch.cuda.device_count()==1, 'CUDA device unavailable')
    total=torch.cuda.get_device_properties(0).total_memory
    torch.cuda.set_per_process_memory_fraction(gpu['allocator_bytes']/total,0)
    torch.set_num_threads(4); torch.cuda.reset_peak_memory_stats()
    work=Path.cwd()/'work'; work.mkdir()
    for name,contents in value['files'].items():
        target=work/name; target.parent.mkdir(parents=True,exist_ok=True); target.write_text(contents,encoding='utf-8')
    os.chdir(work); sys.path.insert(0,str(work))
    with torch.inference_mode() if task=='torch-inference-bundle' else nullcontext():
        result=runpy.run_path(str(work/value['entrypoint']),init_globals={'OMC_INPUT':value['parameters']})
    torch.cuda.synchronize()
    receipt={'device_uuid':gpu['uuid'],'device_name':torch.cuda.get_device_name(0),'torch_version':torch.__version__,
             'cuda_version':torch.version.cuda,'allocator_limit_bytes':gpu['allocator_bytes'],
             'peak_allocated_bytes':torch.cuda.max_memory_allocated(),'peak_reserved_bytes':torch.cuda.max_memory_reserved(),
             'limit_scope':'PYTORCH_ALLOCATOR_NOT_DEVICE_WIDE_QUOTA','input_sha256':digest(raw)}
    write(work.parent/'gpu-result.json',receipt)
    if 'OMC_RESULT' in result: print(json.dumps(result['OMC_RESULT'],allow_nan=False))


def worker(task, config=None):
    raw = sys.stdin.buffer.read(MIB+1); require(len(raw) <= MIB, 'Input bound')
    if task in GPU_TASKS: gpu_worker(task,raw,config)
    elif task == 'sha256-stdin': print(digest(raw) + '  -')
    elif task == 'gzip-stdin': sys.stdout.buffer.write(gzip.compress(raw, mtime=0))
    elif task == 'python-version': print('Python ' + sys.version.split()[0])
    elif task == 'python-unittest-bundle':
        import unittest
        bundle = bundle_files(raw)
        work = Path.cwd()/'work'; work.mkdir()
        for name, contents in bundle['files'].items():
            target = work/name; target.parent.mkdir(parents=True, exist_ok=True); target.write_text(contents, encoding='utf-8')
        os.chdir(work); sys.path.insert(0, str(work)); os.environ['TMPDIR'] = str(work)
        suite = unittest.defaultTestLoader.loadTestsFromNames(bundle['tests'])
        result = unittest.TextTestRunner(verbosity=2).run(suite)
        raise SystemExit(0 if result.wasSuccessful() else 1)
    else: raise ValueError('Task not installed')


def sampled_tree_bytes(root):
    """Count current files; writers may replace or remove a discovered name."""
    def traversal_error(error):
        if not isinstance(error, FileNotFoundError):
            raise error

    total = 0
    for directory, _, names in os.walk(root, onerror=traversal_error):
        for name in names:
            try:
                info = (Path(directory) / name).stat()
            except FileNotFoundError:
                continue
            if stat.S_ISREG(info.st_mode):
                total += info.st_size
    return total


def termination_readback(wait_process, active_processes, *, timeout=TERMINATION_GRACE_SECONDS,
                         clock=time.monotonic, pause=time.sleep):
    """Confirm retained process handles and Job Object accounting together.

    wait_process may cover several retained process handles. A signalled parent
    or an empty job count alone does not establish descendant termination.
    """
    started=clock()
    while True:
        state=wait_process(100)
        require(state in (0,258),'Process termination observation failed')
        active=active_processes()
        require(type(active) is int and active>=0,'Job process accounting unavailable')
        if state==0 and active==0:return round(clock()-started,3)
        require(clock()-started<timeout,
                'Job termination not confirmed: wait='+str(state)+' active='+str(active))
        pause(.1)


def complete_process_ids(query, *, capacity=128, attempts=3, pause=time.sleep):
    """Retry a changing full PID view; never treat a short buffer as an empty job.

    NumberOfAssignedProcesses can move while the API fills the returned list.
    The documented incomplete case is listed < assigned, not inequality alone.
    """
    last=None
    for attempt in range(attempts):
        last=query();assigned,listed=last['assigned'],last['listed']
        require(type(assigned) is int and type(listed) is int and 0<=assigned<=capacity and
                0<=listed<=capacity,'Job process list exceeds observation bound')
        if last['ok'] and listed>=assigned:
            pids=last['pids']
            require(len(pids)==listed and len(set(pids))==listed and
                    all(type(pid) is int and pid>0 for pid in pids),'Invalid job process identities')
            return pids
        if attempt+1<attempts:pause(.01)
    raise ValueError('Incomplete job process list after bounded retry: assigned='+
                     str(last['assigned'])+' listed='+str(last['listed']))


def process_running(wait_process, observe_members):
    """Refresh liveness after membership work before making a timeout decision."""
    state=wait_process(100)
    require(state in (0,258),'Root process observation failed')
    if state==0:return False
    observe_members()
    state=wait_process(0)
    require(state in (0,258),'Root process observation failed')
    return state==258


def job(argv, cwd, memory, cpu_rate, timeout, output_limit, disk_limit):
    """Create directly in the Job Object (JOB_LIST), closing the suspended gap."""
    import msvcrt
    k = ct.WinDLL('kernel32', use_last_error=True)
    pointer = ct.c_void_p; size = ct.c_size_t
    class Basic(ct.Structure):
        _fields_ = [('a', ct.c_longlong), ('b', ct.c_longlong), ('flags', wt.DWORD),
                    ('minimum', size), ('maximum', size), ('active', wt.DWORD), ('affinity', size),
                    ('priority', wt.DWORD), ('schedule', wt.DWORD)]
    class IO(ct.Structure): _fields_ = [(n, ct.c_ulonglong) for n in ('r','w','o','rc','wc','oc')]
    class Extended(ct.Structure):
        _fields_ = [('basic', Basic), ('io', IO), ('process_memory', size), ('job_memory', size),
                    ('peak_process', size), ('peak_job', size)]
    class Rate(ct.Structure): _fields_ = [('flags', wt.DWORD), ('rate', wt.DWORD)]
    class Accounting(ct.Structure):
        _fields_ = [(n, ct.c_longlong) for n in ('user','kernel','period_user','period_kernel')] + [
            (n,wt.DWORD) for n in ('faults','total','active','terminated')]
    class ProcessIds(ct.Structure):
        _fields_=[('assigned',wt.DWORD),('listed',wt.DWORD),('pids',size*128)]
    class Startup(ct.Structure):
        _fields_ = [('cb',wt.DWORD), ('reserved',wt.LPWSTR), ('desktop',wt.LPWSTR), ('title',wt.LPWSTR)] + [
            (n,wt.DWORD) for n in ('x','y','xsize','ysize','xchars','ychars','fill','flags')] + [
            ('show',wt.WORD), ('reserved2size',wt.WORD), ('reserved2',pointer),
            ('stdin',wt.HANDLE), ('stdout',wt.HANDLE), ('stderr',wt.HANDLE)]
    class StartupEx(ct.Structure): _fields_ = [('info',Startup), ('attrs',pointer)]
    class Process(ct.Structure):
        _fields_ = [('process',wt.HANDLE), ('thread',wt.HANDLE), ('pid',wt.DWORD), ('tid',wt.DWORD)]
    signatures = {
        'CreateJobObjectW': ([pointer,wt.LPCWSTR],wt.HANDLE),
        'SetInformationJobObject': ([wt.HANDLE,ct.c_int,pointer,wt.DWORD],wt.BOOL),
        'QueryInformationJobObject': ([wt.HANDLE,ct.c_int,pointer,wt.DWORD,pointer],wt.BOOL),
        'TerminateJobObject': ([wt.HANDLE,wt.UINT],wt.BOOL),
        'CloseHandle': ([wt.HANDLE],wt.BOOL),
        'InitializeProcThreadAttributeList': ([pointer,wt.DWORD,wt.DWORD,ct.POINTER(size)],wt.BOOL),
        'UpdateProcThreadAttribute': ([pointer,wt.DWORD,size,pointer,size,pointer,pointer],wt.BOOL),
        'DeleteProcThreadAttributeList': ([pointer],None),
        'CreateProcessW': ([wt.LPCWSTR,wt.LPWSTR,pointer,pointer,wt.BOOL,wt.DWORD,pointer,wt.LPCWSTR,pointer,pointer],wt.BOOL),
        'GetExitCodeProcess': ([wt.HANDLE,ct.POINTER(wt.DWORD)],wt.BOOL),
        'WaitForSingleObject': ([wt.HANDLE,wt.DWORD],wt.DWORD),
        'OpenProcess': ([wt.DWORD,wt.BOOL,wt.DWORD],wt.HANDLE),
        'IsProcessInJob': ([wt.HANDLE,wt.HANDLE,ct.POINTER(wt.BOOL)],wt.BOOL),
        'GetProcessTimes': ([wt.HANDLE]+[ct.POINTER(wt.FILETIME)]*4,wt.BOOL),
    }
    for name,(args,result) in signatures.items():
        getattr(k,name).argtypes=args; getattr(k,name).restype=result
    def checked(value):
        if not value: raise ct.WinError(ct.get_last_error())
        return value
    handle=checked(k.CreateJobObjectW(None,None)); attrs=None; pi=Process(); files=[]
    witnesses={};seen=set();root_identity=None
    try:
        limits=Extended(); limits.basic.flags=0x2000|0x100|0x200|8
        limits.basic.active=32; limits.process_memory=memory; limits.job_memory=memory
        checked(k.SetInformationJobObject(handle,9,ct.byref(limits),ct.sizeof(limits)))
        rate=Rate(1|4,cpu_rate); checked(k.SetInformationJobObject(handle,15,ct.byref(rate),ct.sizeof(rate)))
        read=Extended(); checked(k.QueryInformationJobObject(handle,9,ct.byref(read),ct.sizeof(read),None))
        rate_read=Rate(); checked(k.QueryInformationJobObject(handle,15,ct.byref(rate_read),ct.sizeof(rate_read),None))
        require(read.job_memory==memory and read.basic.flags==limits.basic.flags and rate_read.rate==cpu_rate,
                'Kernel limits readback mismatch')
        for name,mode in [('input','rb'),('stdout','xb'),('stderr','xb')]:
            f=(cwd/name).open(mode); files.append(f); os.set_inheritable(f.fileno(),True)
        handles=(wt.HANDLE*3)(*(msvcrt.get_osfhandle(f.fileno()) for f in files))
        jobs=(wt.HANDLE*1)(handle); needed=size()
        k.InitializeProcThreadAttributeList(None,2,0,ct.byref(needed))
        attrs=ct.create_string_buffer(needed.value)
        checked(k.InitializeProcThreadAttributeList(attrs,2,0,ct.byref(needed)))
        checked(k.UpdateProcThreadAttribute(attrs,0,0x2000D,jobs,ct.sizeof(jobs),None,None))
        checked(k.UpdateProcThreadAttribute(attrs,0,0x20002,handles,ct.sizeof(handles),None,None))
        si=StartupEx(); si.info.cb=ct.sizeof(si); si.info.flags=0x100
        si.info.stdin,si.info.stdout,si.info.stderr=handles; si.attrs=ct.cast(attrs,pointer)
        cmd=ct.create_unicode_buffer(subprocess.list2cmdline(argv))
        checked(k.CreateProcessW(argv[0],cmd,None,None,True,0x80000|0x08000000|0x4000,None,str(cwd),ct.byref(si),ct.byref(pi)))
        checked(k.CloseHandle(pi.thread));pi.thread=None
        def remember(pid,process):
            times=[wt.FILETIME() for _ in range(4)]
            checked(k.GetProcessTimes(process,*(ct.byref(v) for v in times)))
            identity=(pid,(times[0].dwHighDateTime<<32)|times[0].dwLowDateTime)
            if identity not in seen:
                require(len(seen)<65536,'Observed process history bound')
                seen.add(identity);witnesses[identity]=process
            elif process!=pi.process:k.CloseHandle(process)
            return identity
        root_identity=remember(pi.pid,pi.process)
        def track_members():
            # Keep noninheritable handles while members are discoverable, before
            # TerminateJobObject can remove them from the job's PID list.
            for ident,process in list(witnesses.items()):
                if ident!=root_identity:
                    state=k.WaitForSingleObject(process,0)
                    require(state in (0,258),'Member process observation failed')
                    if state==0:k.CloseHandle(process);del witnesses[ident]
            def query_ids():
                ids=ProcessIds()
                ok=bool(k.QueryInformationJobObject(handle,3,ct.byref(ids),ct.sizeof(ids),None))
                if not ok and ct.get_last_error()!=234:raise ct.WinError(ct.get_last_error())
                return {'ok':ok,'assigned':ids.assigned,'listed':ids.listed,
                        'pids':list(ids.pids[:min(ids.listed,128)])}
            pids=complete_process_ids(query_ids)
            held={ident[0] for ident in witnesses}
            for pid in pids:
                if pid in held:continue
                process=k.OpenProcess(0x100000|0x1000,False,pid)
                if not process:
                    if ct.get_last_error()==87:continue  # Already gone; coverage remains checked below.
                    raise ct.WinError(ct.get_last_error())
                try:
                    belongs=wt.BOOL()
                    checked(k.IsProcessInJob(process,handle,ct.byref(belongs)))
                    require(belongs.value,'Observed PID no longer belongs to this job')
                    remember(pid,process)
                except BaseException:
                    if process not in witnesses.values():k.CloseHandle(process)
                    raise
        track_members()
        started=time.monotonic(); reason=None
        last_root_wait=258
        def root_wait(milliseconds):
            nonlocal last_root_wait
            last_root_wait=k.WaitForSingleObject(pi.process,milliseconds)
            return last_root_wait
        while process_running(root_wait,track_members):
            if (cwd/'cancel').exists(): reason='CANCELLED'
            elif time.monotonic()-started>timeout: reason='TIMEOUT'
            elif sum((cwd/n).stat().st_size for n in ('stdout','stderr'))>output_limit: reason='OUTPUT_LIMIT'
            elif sampled_tree_bytes(cwd)>disk_limit: reason='DISK_LIMIT'
            if reason:break
        track_members()
        termination_witnesses=len(witnesses)
        before_cleanup=wt.DWORD();checked(k.GetExitCodeProcess(pi.process,ct.byref(before_cleanup)))
        natural_exit=before_cleanup.value if last_root_wait==0 and reason is None else None
        checked(k.TerminateJobObject(handle,125))  # Only this job's remaining descendants.
        accounting=Accounting()
        def active_processes():
            checked(k.QueryInformationJobObject(handle,1,ct.byref(accounting),ct.sizeof(accounting),None))
            return accounting.active
        code=wt.DWORD()
        def wait_witnesses(unused_ms):
            for ident,process in list(witnesses.items()):
                state=k.WaitForSingleObject(process,0)
                require(state in (0,258),'Member termination observation failed')
                if state==0:
                    if ident==root_identity:
                        checked(k.GetExitCodeProcess(process,ct.byref(code)));pi.process=None
                    checked(k.CloseHandle(process));del witnesses[ident]
            return 258 if witnesses else 0
        termination_seconds=termination_readback(wait_witnesses,active_processes)
        if sum((cwd/n).stat().st_size for n in ('stdout','stderr'))>output_limit: reason='OUTPUT_LIMIT'
        checked(k.QueryInformationJobObject(handle,9,ct.byref(read),ct.sizeof(read),None))
        return {'returncode':natural_exit if natural_exit is not None else code.value,
                'reason':reason,'active_processes_after':accounting.active,
                'root_wait_result':last_root_wait,'root_exit_code_before_cleanup':before_cleanup.value,
                'memory_limit_bytes':memory,'peak_job_memory_bytes':read.peak_job,'cpu_rate':rate_read.rate,
                'elapsed_seconds':round(time.monotonic()-started,3), 'job_assignment':'AT_PROCESS_CREATION',
                'termination_wait_seconds':termination_seconds,'termination_witnesses':termination_witnesses,
                'observed_processes':len(seen),'accounted_total_processes':accounting.total,
                'termination_witness_scope':'ROOT_AND_OBSERVED_JOB_MEMBERS'}
    finally:
        for ident,process in witnesses.items():
            if ident!=root_identity:k.CloseHandle(process)
        if pi.process: k.CloseHandle(pi.process)
        if pi.thread: k.CloseHandle(pi.thread)
        if attrs is not None: k.DeleteProcThreadAttributeList(attrs)
        k.CloseHandle(handle)
        for f in files: f.close()


def read_request(raw, p):
    require(len(raw)<=2*MIB,'Request bytes')
    r=json.loads(raw); require(set(r)=={'key','task','memory_bytes','timeout_seconds','output_limit','input_base64',
                                      'policy_sha256','runner_sha256'},'Request fields')
    require(re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,63}',r['key']),'Run ID')
    require(r['task'] in p['tasks'],'Task not enrolled')
    require(type(r['memory_bytes']) is int and 128*MIB<=r['memory_bytes']<=p['max_memory_bytes'],'Requested memory')
    require(type(r['timeout_seconds']) is int and 1<=r['timeout_seconds']<=p['max_seconds'],'Requested time')
    require(type(r['output_limit']) is int and 1<=r['output_limit']<=p['max_output_bytes'],'Requested output')
    ident=identity(p)
    require(all(r[k]==ident[k] for k in ('policy_sha256','runner_sha256')),'Owner revision changed')
    data=base64.b64decode(r['input_base64'],validate=True); require(len(data)<=MIB,'Input bytes')
    return r,data


def result(record, directory):
    answer=dict(record)
    if record['status'] in {'SUCCEEDED','FAILED','CANCELLED'}:
        for name in ('stdout','stderr'):
            path=directory/name
            if path.exists():
                with path.open('rb') as stream: data=stream.read(8*MIB)
            else: data=b''
            answer[name+'_base64']=base64.b64encode(data).decode()
    return answer


def run(p, raw):
    r,data=read_request(raw,p); root=Path(p['state_root']); root.mkdir(parents=True,exist_ok=True)
    directory=root/r['key']; record=directory/'run.json'; request_sha=digest(encoded(r))
    with Lock(root/'owner.lock'):
        if record.exists():
            old=json.loads(record.read_text()); require(old['request_sha256']==request_sha,'Run ID already bound')
            return result(old,directory)
        require(not directory.exists(),'Incomplete prior run; inspect without retry')
        require(digest(Path(p['_path']).read_bytes())==p['policy_sha256'],'Owner policy changed before admission')
        require(system_disk(p)['eligible'],'SYSTEM_DISK_RESERVE')
        if r['task'] in GPU_TASKS:
            require(r['memory_bytes']>=2*1024*MIB,'GPU task needs at least 2GiB host RAM')
            gpu_input(data); gpu_admission(p)
        require(resources()['available_bytes']>=p['reserve_bytes']+r['memory_bytes'],'MEMORY_RESERVE')
        require(shutil.disk_usage(root).free>=2*1024*MIB+WORKSPACE_GROWTH_BYTES,'DISK_RESERVE')
        require(sum(x.stat().st_size for x in root.rglob('*') if x.is_file())+WORKSPACE_GROWTH_BYTES<=p['max_state_bytes'],'STATE_CAP')
        directory.mkdir(); (directory/'input').write_bytes(data)
        value={'schema':'omc-windows-run/1',**identity(p),'key':r['key'],'task':r['task'],
               'request_sha256':request_sha,'input_sha256':digest(data),'status':'START_INTENT','at':time.time()}
        write(record,value)
        try:
            python=p['gpu']['python'] if r['task'] in GPU_TASKS else sys.executable
            actual=job([python,str(Path(__file__).resolve()),'--worker',r['task'],'--config',p['_path']],directory,
                       r['memory_bytes'],p['cpu_rate'],r['timeout_seconds'],r['output_limit'],WORKSPACE_GROWTH_BYTES)
            value.update(actual,status='CANCELLED' if actual['reason']=='CANCELLED' else
                         ('SUCCEEDED' if actual['returncode']==0 and not actual['reason'] else 'FAILED'))
            if value['status']=='SUCCEEDED' and r['task'] in GPU_TASKS:
                gpu_result=json.loads((directory/'gpu-result.json').read_text())
                require(gpu_result['input_sha256']==digest(data) and gpu_result['device_uuid']==p['gpu']['uuid'],'GPU result binding')
                value['gpu_result']=gpu_result
        except Exception as error:
            value.update(status='UNKNOWN',error=str(error))
        value['at']=time.time(); write(record,value)
        return result(value,directory)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--worker',choices=sorted(TASKS))
    parser.add_argument('--config'); parser.add_argument('action',nargs='?',choices=['status','run','show','cancel'])
    parser.add_argument('--key'); args=parser.parse_args()
    if args.worker: worker(args.worker,args.config); return 0
    try:
        p=policy(args.config)
        if args.action=='status': value=status(p)
        elif args.action=='run': value=run(p,sys.stdin.buffer.read(2*MIB+1))
        else:
            require(args.key and re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,63}',args.key),'Run ID')
            directory=Path(p['state_root'])/args.key; record=json.loads((directory/'run.json').read_text())
            if args.action=='cancel' and record['status']=='START_INTENT': (directory/'cancel').touch(exist_ok=True)
            value=result(record,directory)
        print(json.dumps(value,sort_keys=True)); return 0
    except Exception as error:
        print(json.dumps({'status':'REJECTED','reason':str(error)})); return 2


if __name__=='__main__': raise SystemExit(main())
