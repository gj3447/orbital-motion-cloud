"""Personal POSIX execution owner for OMC launch profiles.

Source execution defaults to explicitly enrolled DW machines. A named DGX CI
exception requires its own owner scope; native-only workers stay unchanged.
Linux uses systemd cgroups; Darwin uses a
bounded process group with sampled aggregate RSS (not a kernel RAM guarantee).
"""
import argparse
from contextlib import contextmanager
import fcntl
import gzip
import hashlib
import json
import os
import pwd
from pathlib import Path, PurePosixPath
import re
import resource
import selectors
import shutil
import signal
import stat
import subprocess
import sys
import tarfile
import threading
import time

MIB = 1024**2
TERMINAL = {'SUCCEEDED', 'FAILED', 'CANCELLED'}
REGENERABLE_TASKS = {'backend', 'python', 'interface', 'linux-contract', 'engine-node', 'engine-python', 'chu-check'}
# HOH/Engine since the first DGX decision; CHU/CHU_OS added by the user's 2026-11-22 decision.
DGX_CI_PROJECTS = ('gj3447/HOH', 'gj3447/HOH-Engine', 'gj3447/CHU', 'gj3447/CHU_OS')
# Each scope a recorded user decision approved: HOH/Engine first, then with CHU/CHU_OS.
APPROVED_DGX_SCOPES = (list(DGX_CI_PROJECTS[:2]), list(DGX_CI_PROJECTS))
# Task results that maintenance may treat as a verified CI outcome.
CI_RESULT_SCHEMAS = {'hoh-cluster-shard/1', 'omc-chu-check/1'}
RETAINED_REFRESH_VERSION = 1
RETAINED_REFRESH_MAX_SECONDS = 15
RETAINED_REFRESH_MAX_ENTRIES = 200000
RETAINED_REFRESH_MAX_DEPTH = 64
RETAINED_REFRESH_MAX_RUN_RECORDS = 8192
RETAINED_REFRESH_MAX_RECORD_BYTES = 16 * MIB
RETAINED_REFRESH_MAX_CACHE_BYTES = 64 * 1024
CENSUS_SCHEMA = 'omc-retained-census/1'
# Published scopes are immutable. A follow-up gets its own once-only record.
CENSUS_BUDGETS = {
    'wsl-retained-bootstrap-20261129': (60, 1_000_000),
    'wsl-retained-complete-20261204': (60, 3_000_000),
}
CENSUS_MAX_RECORD_BYTES = 64 * 1024
ADMISSION_REFUSAL_SCHEMA = 'omc-cluster-admission-refusal/1'
RETAINED_MEASUREMENT_UNAVAILABLE = 'RETAINED_STORAGE_MEASUREMENT_UNAVAILABLE'


def validate_source_scope(authority,host,scope=None):
    if authority=='Dimension Walker':return
    require(authority=='METAHUMO' and host=='host:dgx','Unregistered source execution owner')
    require(isinstance(scope,dict) and set(scope)=={'projects','purpose','decision_ref'},'Explicit DGX source scope required')
    require(scope['projects'] in APPROVED_DGX_SCOPES and scope['purpose']=='FIXED_COMMIT_CI_ONLY','DGX source scope must remain limited to the approved CI projects')
    require(isinstance(scope['decision_ref'],str) and 1<=len(scope['decision_ref'])<=512,'Source scope needs its owner decision reference')


def recovery_projects(p):
    projects = p.get('storage_recovery_projects', [])
    require(isinstance(projects,list) and len(projects) <= 64 and
            all(isinstance(v,str) and re.fullmatch(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+',v) for v in projects),
            'Invalid storage recovery projects')
    require(not projects or p['authority']=='Dimension Walker', 'Additional recovery projects require a DW owner')
    return projects


def validate_dgx_policy(p):
    validate_source_scope(p['authority'],p['host_uid'],p.get('source_scope'))
    require(p['root']=='/var/lib/omc-hoh-ci' and p['user']=='omc-hoh-ci','Dedicated DGX CI account and root required')
    require(p['max_memory_bytes']<=4*1024**3 and p['aggregate_memory_bytes']<=4*1024**3 and
            p['reserve_bytes']>=16*1024**3 and p['cpu_cores']<=4 and p['max_parallel']==1 and
            p['max_seconds']<=3600,'DGX inference reserve/CI limits')
    require(set(p['tasks'])<=REGENERABLE_TASKS|{'toolchain'},'DGX CI task scope')


def source_metadata(archive,p,request=None):
    if p['host_uid']!='host:dgx':return None
    metadata=None
    with tarfile.open(archive,'r:*') as stream:
        for member in stream:
            path=PurePosixPath(member.name)
            require(not path.is_absolute() and '..' not in path.parts and not member.issym() and not member.islnk(),'DGX input path/link')
            require(not any(part in {'.env','id_rsa','id_ed25519','.credentials','.netrc'} or part.startswith('.env.') for part in path.parts),'Credential path is outside CI source scope')
            if member.name=='cluster-input.json':
                require(metadata is None and member.isfile() and member.size<=8192,'CI metadata bound/duplicate')
                metadata=json.load(stream.extractfile(member))
    require(isinstance(metadata,dict) and metadata.get('schema')=='hoh-cluster-input/1' and
            metadata.get('repository') in p['source_scope']['projects'] and
            re.fullmatch('[a-f0-9]{40}',metadata.get('revision','')),'Only scoped committed CI inputs are accepted')
    if request:require(metadata['revision']==request['revision'],'CI input revision changed')
    return metadata


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def sha(path):
    h = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for block in iter(lambda: stream.read(MIB), b''):
            h.update(block)
    return h.hexdigest()


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()).hexdigest()


def save(path, value):
    temporary = path.with_name(path.name + '.' + str(os.getpid()) + '.writing')
    with temporary.open('w') as stream:
        json.dump(value, stream, sort_keys=True); stream.flush(); os.fsync(stream.fileno())
    os.replace(temporary, path)


def config(path):
    p = json.loads(Path(path).read_text())
    require(p['schema'] == 'omc-cluster-owner/1' and p['enabled'], 'Owner disabled')
    validate_source_scope(p['authority'],p['host_uid'],p.get('source_scope'))
    recovery_projects(p)
    require(p['host_uid'] in {'host:windows-metahumo-wsl', 'host:mac-operator', 'host:macbook',
                            'host:inspect-eval-01','host:dgx'}, 'Owner scope')
    if p['host_uid']=='host:dgx':
        require(p['authority']=='METAHUMO','DGX authority must not be relabeled')
        validate_dgx_policy(p)
        info=Path(path).stat()
        require(info.st_uid==0 and not info.st_mode&0o022 and Path(path).resolve()==Path(path),'DGX scope must be a direct root-owned policy')
        if p.get('dns'):
            dns=p['dns'];resolver=Path(dns['path']);info=resolver.stat()
            require(set(dns)=={'path','sha256'} and str(resolver)==p['root']+'/resolv-'+dns['sha256']+'.conf'
                    and resolver.resolve()==resolver and info.st_uid==0 and not info.st_mode&0o022
                    and sha(resolver)==dns['sha256'],'DGX resolver binding changed')
    require(128*MIB <= p['max_memory_bytes'] <= 8*1024*MIB, 'Memory limit')
    require(p['reserve_bytes'] >= 2*1024*MIB and 1 <= p['cpu_cores'] <= 8, 'Host protection')
    require(1 <= p['max_seconds'] <= 7200 and 1 <= p['max_parallel'] <= 2, 'Owner limits')
    require(Path(p['root']).is_absolute() and Path(p['python']).is_absolute(), 'Absolute owner paths')
    if p.get('task_workers') is not None:
        # A named task may run its own pinned worker; every other task keeps the owner worker.
        workers=p['task_workers'];require(isinstance(workers,dict) and set(workers)<=set(p['tasks']),'Task worker scope')
        for spec in workers.values():
            require(isinstance(spec,dict) and set(spec)=={'path','sha256'} and Path(spec['path']).is_absolute()
                    and re.fullmatch('[a-f0-9]{64}',spec['sha256']),'Task worker binding')
    if p.get('tmp_root') is not None:
        # A job's TMPDIR may live on a faster local disk than its retained workspace.
        tmp=Path(p['tmp_root']);require(tmp.is_absolute() and '..' not in tmp.parts and tmp!=Path('/'),'Temporary root path')
        # /tmp is private only inside the DGX unit (PrivateTmp=yes); elsewhere it is the shared host /tmp.
        require(tmp!=Path('/tmp') or p['host_uid']=='host:dgx','Temporary root path')
    require(sha(p['python']) == p['python_sha256'], 'Interpreter changed')
    p['_path'] = str(Path(path).resolve()); p['policy_sha256'] = sha(path)
    return p


def identity(p):
    return {k: p[k] for k in ('host_uid', 'policy_sha256', 'python_sha256')} | {
        'runner_sha256': sha(__file__), 'guarded_cancel_version':1}


def retained_measurement_refusal(p, request):
    """Bind an admission refusal to the exact request without creating a run."""
    current = identity(p)
    return {
        'schema': ADMISSION_REFUSAL_SCHEMA,
        'status': 'REJECTED',
        'reason': RETAINED_MEASUREMENT_UNAVAILABLE,
        'execution_started': False,
        **{key: current[key] for key in ('host_uid', 'policy_sha256', 'runner_sha256', 'python_sha256')},
        **{key: request[key] for key in ('key', 'input_sha256')},
        'request_sha256': digest(request),
    }


def worker_memory_available(host_available, hierarchy):
    # Workers are launched with --slice=omc-ci.slice in the system manager.
    # Its slice, parent slice, and visible cgroup namespace root can each bind.
    available = host_available
    for group in (hierarchy, hierarchy/'omc.slice', hierarchy/'omc.slice/omc-ci.slice'):
        for name in ('memory.max', 'memory.high'):
            try:
                limit = (group/name).read_text().strip()
            except FileNotFoundError:
                continue
            if limit != 'max':
                current = int((group/'memory.current').read_text())
                require(current >= 0 and int(limit) >= 0, 'Invalid worker cgroup headroom')
                available = min(available, max(0, int(limit)-current))
    return available


def memory_available():
    if sys.platform == 'darwin':
        text = subprocess.check_output(['/usr/bin/vm_stat'], text=True, timeout=5)
        page = int(re.search(r'page size of (\d+) bytes', text)[1])
        fields = dict(re.findall(r'([^\n:]+):\s+(\d+)\.', text))
        # Conservative: do not count compressor space or file-backed pages twice.
        return page * sum(int(fields.get(k, 0)) for k in ('Pages free', 'Pages inactive', 'Pages speculative'))
    values = {row.split(':')[0]: int(row.split()[1])*1024 for row in Path('/proc/meminfo').read_text().splitlines()}
    return worker_memory_available(values['MemAvailable'], Path('/sys/fs/cgroup'))


class Lock:
    def __init__(self, path, *, blocking=True): self.path,self.blocking = path,blocking
    def __enter__(self):
        self.handle = self.path.open('a')
        try:
            fcntl.flock(self.handle, fcntl.LOCK_EX | (0 if self.blocking else fcntl.LOCK_NB))
        except BaseException:
            self.handle.close()
            raise
        return self
    def __exit__(self, *args): self.handle.close()


def active(p):
    return [json.loads(f.read_text()) for f in (Path(p['root'])/'runs').glob('*/run.json')
            if json.loads(f.read_text())['status'] not in TERMINAL]


def storage_paths(p):
    paths={'root':p['root'],'work_root':p.get('work_root',p['root']+'/runs'),
           'cache_root':p.get('cache_root',p['root']+'/cache')}
    if p.get('backing_path'):paths['backing_path']=p['backing_path']
    if p.get('tmp_root'):paths['tmp_root']=p['tmp_root']
    return paths


def volume_observation(path):
    """Filesystem identity, not proof of a physical host/VHDX placement."""
    require(sys.platform=='linux','Storage binding requires Linux mount observations')
    path=Path(path)
    require(path.is_absolute() and path.is_dir() and path.resolve()==path,'Storage path missing or redirected')
    response=subprocess.run(['/usr/bin/findmnt','--json','--target',str(path),
        '--output','TARGET,SOURCE,FSTYPE,UUID,FSROOT'],capture_output=True,text=True,timeout=5)
    require(response.returncode==0 and len(response.stdout)<=16384,'Volume observation unavailable')
    rows=json.loads(response.stdout)['filesystems'];require(len(rows)==1,'Ambiguous volume observation')
    mount=rows[0]
    require(all(isinstance(mount.get(k),str) and mount[k] for k in ('target','source','fstype','fsroot')),
            'Incomplete volume identity')
    # Block device names may change across boots. For non-block mounts the
    # namespace source is meaningful but is explicitly weaker than a disk UUID.
    uuid=mount.get('uuid')
    require(uuid or mount['fstype'] in {'9p','drvfs','nfs','nfs4','cifs'},'Stable volume identity unavailable')
    identity={k:mount[k] for k in ('target','fstype','fsroot')}
    identity.update(kind='FILESYSTEM_UUID' if uuid else 'MOUNT_SOURCE',value=uuid or mount['source'])
    stat=os.statvfs(path)
    real_inodes=mount['fstype'] not in {'9p','drvfs','cifs'} and 0<stat.f_files and 0<=stat.f_favail<=stat.f_files
    return {'identity':identity,'free_inodes':stat.f_favail if real_inodes else None,
            'inode_observation':'AVAILABLE' if real_inodes else 'UNAVAILABLE',
            'free_bytes':stat.f_bavail*stat.f_frsize}


def storage_snapshot(p):
    return {role:{'path':path,**volume_observation(path)} for role,path in storage_paths(p).items()}


def storage_status(p):
    contract=p.get('storage_binding')
    if contract is None:return {'state':'UNBOUND','blockers':[],'volumes':{}}
    blockers=[];observations={}
    try:
        require(isinstance(contract,dict) and set(contract)=={'schema','volumes'} and
                contract['schema']=='omc-storage-binding/1','Storage binding schema')
        paths=storage_paths(p);require(set(contract['volumes'])==set(paths),'Storage binding coverage changed')
        for role,path in paths.items():
            expected=contract['volumes'][role]
            require(set(expected)=={'path','identity','min_free_inodes'} and expected['path']==path,
                    'Storage binding path changed: '+role)
            observed=volume_observation(path);observations[role]={'path':path,**observed}
            if observed['identity']!=expected['identity']:blockers.append('VOLUME_IDENTITY:'+role)
            minimum=expected['min_free_inodes']
            require(minimum is None or type(minimum) is int and minimum>0,'Invalid inode reserve')
            if minimum is not None:
                if observed['free_inodes'] is None:blockers.append('INODE_OBSERVATION:'+role)
                elif observed['free_inodes']<minimum:blockers.append('INODE_RESERVE:'+role)
    except (OSError,ValueError,KeyError,TypeError,subprocess.SubprocessError) as error:
        blockers.append('STORAGE_BINDING_UNAVAILABLE:'+str(error)[:200])
    return {'state':'BLOCKED' if blockers else 'VERIFIED','blockers':blockers,'volumes':observations}


def require_storage(p):
    observed=storage_status(p)
    require(not observed['blockers'],'; '.join(observed['blockers']))
    return observed


def disk_admission(p, requested=None, commitments=0):
    budget=p['max_run_bytes'] if requested is None else requested
    required=p['disk_reserve_bytes']+budget+commitments
    root=shutil.disk_usage(p['root']).free
    workspace=shutil.disk_usage(p.get('work_root',p['root']+'/runs')).free
    backing=shutil.disk_usage(p['backing_path']).free if p.get('backing_path') else None
    binding=storage_status(p);blockers=list(binding['blockers'])
    if root<required:blockers.append('DISK_RESERVE')
    if workspace<required:blockers.append('Workspace disk reserve')
    if backing is not None and backing<required:blockers.append('Backing volume disk reserve')
    extra = {}
    for role in ('cache_root', 'tmp_root'):
        if p.get(role):
            extra[role] = shutil.disk_usage(p[role]).free
            if extra[role] < required:
                blockers.append(role + ' disk reserve')
    # Do not traverse legacy NTFS/NFS trees during a 30-second health query.
    # Admission below still measures synchronously under the owner lock.
    sample=cached_retained_sample(p,now=time.time())
    age=sample['age_seconds'] if sample else None
    retained=sample['bytes'] if sample and 0<=age<=300 else None
    if retained is not None and retained+budget+commitments>p['max_retained_bytes']:
        blockers.append('Retained owner storage budget')
    capacity=min([root,workspace,*extra.values()]+([backing] if backing is not None else []))-p['disk_reserve_bytes']-commitments
    if retained is not None:capacity=min(capacity,p['max_retained_bytes']-retained-commitments)
    return {'disk_free_bytes':root,'workspace_disk_free_bytes':workspace,'additional_disk_free_bytes':extra,
            'backing_disk_free_bytes':backing,'disk_required_bytes':required,
            'retained_bytes':retained,'retained_observation_age_seconds':age,
            'retained_limit_bytes':p['max_retained_bytes'],'admission_blockers':blockers,
            'storage_binding':binding,'disk_capacity_bytes':max(0,min(p['max_run_bytes'],capacity)),
            'reserved_disk_bytes':commitments}


def status(p, requested_disk=None):
    rows = active(p)
    reserved = sum(row['memory_bytes'] for row in rows)
    storage=disk_admission(p,requested_disk,sum(row.get('disk_bytes',p['max_run_bytes']) for row in rows))
    try:
        scope = ledger_scope(p)
    except (OSError, ValueError):
        # Status remains usable by older registration and normal admission
        # callers.  Rollout preparation treats this missing proof as a block.
        scope = None
    available = memory_available()
    # Other admitted jobs may still grow to their declared caps after this sample.
    room = max(0, min(p['aggregate_memory_bytes'], available-p['reserve_bytes'])-reserved)
    return {'schema': 'omc-cluster-status/1', 'stage_accepts_expected_bytes': True, 'disk_request_version':1,
            'writer_mount_binding_version':1,
            'bounded_tmp_sha256':p['bounded_tmp_sha256'] if budget_helper(p) else None,
            'retained_refresh_version': RETAINED_REFRESH_VERSION,
            'storage_recovery_version':1 if p.get('maintain_successful_ci') is True and p.get('physical_pool_uuid') else 0,
            'max_run_bytes':p['max_run_bytes'], 'physical_pool_uuid':p.get('physical_pool_uuid'),
            **({'ledger_scope_schema':'omc-cluster-ledger-scope/1', 'ledger_scope_sha256':scope, 'rollout_guard_version':1,
                'rollout_scope_sha256':rollout_scope(p, scope)}
               if scope is not None else {}), **identity(p), 'observed_at_epoch': time.time(),
            'available_bytes': available, 'active': len(rows), 'reserved_bytes': reserved,
            'room_bytes': room,
            **storage, 'limits': {k:p[k] for k in
                ('max_memory_bytes','aggregate_memory_bytes','reserve_bytes','max_parallel','cpu_cores','max_seconds')},
            'enforcement': 'SYSTEMD_CGROUP' if sys.platform == 'linux' else 'SAMPLED_PROCESS_GROUP_RSS'}


def ledger_scope(p):
    """Return a stable, non-path-bearing identity for this owner's run ledger.

    A rollout compares this value across a retained old run and a fresh owner
    observation.  The owner root itself stays local, while a changed root cannot
    silently be treated as the same duplicate-prevention and reservation ledger.
    """
    root = Path(p['root'])
    runs = root / 'runs'
    require(root.is_absolute() and root.resolve() == root and root.is_dir(),
            'Owner ledger root changed')
    require(runs.is_dir() and not runs.is_symlink() and runs.resolve() == runs,
            'Owner ledger runs namespace changed')
    root_stat, runs_stat = root.stat(), runs.stat()
    limit_names = ('max_parallel', 'aggregate_memory_bytes', 'reserve_bytes',
                   'max_retained_bytes', 'disk_reserve_bytes', 'max_run_bytes')
    limits = {key: p.get(key) for key in limit_names}
    require(all(type(value) is int and value >= 0 for value in limits.values()),
            'Owner ledger admission limits unavailable')
    return digest({'schema': 'omc-cluster-ledger-scope/1', 'host_uid': p['host_uid'],
                   'root': {'device': root_stat.st_dev, 'inode': root_stat.st_ino},
                   'runs': {'device': runs_stat.st_dev, 'inode': runs_stat.st_ino},
                   'admission_limits': limits})


def rollout_scope(p, ledger=None):
    """Two served revisions must share the native ledger and its storage/admission contract."""
    return digest({'schema': 'omc-rollout-scope/1', 'ledger': ledger if ledger is not None else ledger_scope(p),
                   'paths': storage_paths(p), 'tmp_root': p.get('tmp_root'), 'storage_binding': p.get('storage_binding'),
                   'max_memory_bytes': p.get('max_memory_bytes'), 'max_seconds': p.get('max_seconds'),
                   'cpu_cores': p.get('cpu_cores')})


def key(value):
    require(isinstance(value, str) and re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}', value), 'Run key')
    return value


def archive_path(p, value):
    require(isinstance(value, str) and re.fullmatch('[a-f0-9]{64}', value), 'Archive digest')
    path = Path(p['root'])/'packages'/(value+'.tar')
    compressed = path.with_suffix('.tar.gz')
    return compressed if not path.exists() and compressed.exists() else path


def archive_identity(path, limit=256*1024**2):
    """Identity is always the original tar bytes, regardless of storage encoding."""
    require(path.is_file() and not path.is_symlink(), 'Archive binding changed')
    h=hashlib.sha256(); size=0
    with (gzip.open(path,'rb') if path.suffix=='.gz' else path.open('rb')) as stream:
        for block in iter(lambda:stream.read(MIB),b''):
            size+=len(block);require(size<=limit,'Decoded archive bound');h.update(block)
    return h.hexdigest(),size


def repair_empty_stage(p, expected):
    """Retire a proven empty interrupted transfer, retaining its inspection receipt."""
    require_storage(p)
    root=Path(p['root']);archive_path(p,expected)
    with Lock(root/'owner.lock'),Lock(root/'stage.lock'):
        require(not active(p),'Owner busy')
        path=root/'packages'/(expected+'.incoming')
        receipt=root/(expected+'.empty-stage-repair.json')
        if not path.exists() and receipt.exists():return json.loads(receipt.read_text())
        require(path.is_file() and not path.is_symlink(),'Incomplete stage binding changed')
        info=path.stat();require(info.st_size==0 and time.time()-info.st_mtime>=600,'Only an old empty transfer can be retired')
        require(not any(json.loads(f.read_text()).get('archive_sha256')==expected for f in (root/'runs').glob('*/run.json')),'Existing execution reference')
        value={'status':'EMPTY_STAGE_REPAIRED','sha256':expected,'bytes':0,'partial_sha256':sha(path),
               'inode':info.st_ino,'mtime_ns':info.st_mtime_ns,'at':time.time()}
        save(receipt,value)
        after=path.stat()
        require(all(getattr(after,k)==getattr(info,k) for k in ('st_dev','st_ino','st_mode','st_size','st_mtime_ns','st_ctime_ns')),'Incomplete stage changed during inspection')
        path.unlink();return value


def compact_archive(p, expected):
    """Losslessly encode one settled CI input; preserve failed runs and all evidence."""
    require_storage(p)
    root=Path(p['root']);path=archive_path(p,expected)
    require(root.resolve()==root,'Owner root changed')
    with Lock(root/'owner.lock'),Lock(root/'stage.lock'):
        require(not active(p),'Owner busy; compaction requires an idle owner')
        path=archive_path(p,expected)
        original,size=archive_identity(path,p['max_archive_bytes'])
        require(original==expected,'Archive identity changed')
        if path.suffix=='.gz':return {'status':'COMPACTED','sha256':expected,'bytes':size,'stored_bytes':path.stat().st_size,'reused':True}
        require(time.time()-path.stat().st_mtime>=600,'Active staging lease')
        references=[]
        for f in (root/'runs').glob('*/run.json'):
            row=json.loads(f.read_text())
            if row.get('archive_sha256')==expected:
                require(row['status'] in TERMINAL and row['task'] in REGENERABLE_TASKS,'Non-CI or unsettled reference')
                require(all((f.parent/name).is_file() for name in ('request.json','stdout','stderr')),'Execution evidence missing')
                references.append(row['key'])
        require(references,'Unsubmitted inputs are preserved')
        # Older native-build workers require their exact uncompressed base path.
        for candidate in (root/'packages').iterdir():
            if not (candidate.name.endswith('.tar') or candidate.name.endswith('.tar.gz')):continue
            require(not candidate.is_symlink(),'Package binding changed')
            with tarfile.open(candidate,'r:*') as archive:
                try:member=archive.getmember('hoh-acceptance.json')
                except KeyError:continue
                require(member.isfile() and member.size<=65536,'Acceptance metadata bound')
                metadata=json.load(archive.extractfile(member))
                require(metadata.get('base',{}).get('sha256')!=expected,'Native build base must remain uncompressed')
        require(shutil.disk_usage(root).free>=p['disk_reserve_bytes']+size,'Disk reserve')
        require(retained_bytes(p)+size<=p['max_retained_bytes'],'Retained owner storage budget')
        temporary=root/(expected+'.compact.gz')
        require(not temporary.exists(),'Incomplete compaction requires inspection')
        target=path.with_suffix('.tar.gz')
        try:
            with path.open('rb') as source,temporary.open('xb') as raw:
                with gzip.GzipFile(filename='',mode='wb',fileobj=raw,compresslevel=1,mtime=0) as out:
                    shutil.copyfileobj(source,out,MIB)
                raw.flush();os.fsync(raw.fileno())
            require(archive_identity(temporary,p['max_archive_bytes'])==(expected,size),'Compressed roundtrip mismatch')
            stored=temporary.stat().st_size
            require(stored<size,'Compression does not reduce storage')
            require(archive_identity(path,p['max_archive_bytes'])==(expected,size),'Source changed during compaction')
            if target.exists():require(archive_identity(target,p['max_archive_bytes'])==(expected,size),'Prior compacted input changed')
            os.chmod(temporary,0o400)
            if os.getuid()==0:os.chown(temporary,path.stat().st_uid,path.stat().st_gid)
            os.replace(temporary,target)
            # Persist the verified replacement before retiring the duplicate encoding.
            fd=os.open(target.parent,os.O_RDONLY)
            try:os.fsync(fd)
            finally:os.close(fd)
            path.unlink()
            (root/'storage-accounting.json').unlink(missing_ok=True)
            receipt={'status':'COMPACTED','sha256':expected,'bytes':size,'stored_bytes':stored,
                     'saved_bytes':size-stored,'references':references,'at':time.time(),'encoding':'gzip'}
            save(root/(expected+'.compaction.json'),receipt)
            return receipt
        finally:
            temporary.unlink(missing_ok=True)


def stage(p, expected, stream, expected_bytes=None):
    require_storage(p)
    destination = archive_path(p, expected)
    maybe_maintain(p)
    with Lock(Path(p['root'])/'owner.lock'), Lock(Path(p['root'])/'stage.lock'):
        require_storage(p)
        if destination.exists():
            actual, original_bytes = archive_identity(destination,p['max_archive_bytes'])
            require(actual == expected, 'Existing archive corrupted')
            # Explicit staging lease: a coordinator may not have submitted its
            # first shard yet. Maintenance must preserve this input meanwhile.
            os.utime(destination, None)
            return {'status':'READY','sha256':expected,'bytes':original_bytes,'stored_bytes':destination.stat().st_size,'reused':True}
        retained = sum(f.stat().st_size for f in destination.parent.iterdir() if f.suffix in {'.tar', '.incoming', '.gz'})
        stream_limit = p['max_archive_bytes'] if expected_bytes is None else expected_bytes
        require(type(stream_limit) is int and 0 < stream_limit <= p['max_archive_bytes'], 'Declared archive bound')
        require(retained + stream_limit <= p['max_package_bytes'], 'Package budget')
        commitments = sum(r['disk_bytes'] if 'disk_bytes' in r else p['max_run_bytes'] for r in active(p))
        required = p['disk_reserve_bytes'] + stream_limit + commitments
        require(shutil.disk_usage(p['root']).free >= required, 'Disk reserve')
        if p.get('backing_path'):
            require(shutil.disk_usage(p['backing_path']).free >= required, 'Backing volume disk reserve')
        temporary = destination.with_suffix('.incoming')
        require(not temporary.exists(), 'Incomplete stage requires inspection')
        h = hashlib.sha256(); size = 0
        with temporary.open('xb') as output:
            for data in iter(lambda: stream.read(MIB), b''):
                size += len(data); require(size <= stream_limit, 'Archive/package bound')
                output.write(data); h.update(data)
            output.flush(); os.fsync(output.fileno())
        require(expected_bytes is None or size == expected_bytes, 'Declared archive size mismatch')
        require(h.hexdigest() == expected, 'Archive digest mismatch')
        source_metadata(temporary,p)
        if sys.platform=='linux' and os.getuid()==0:
            owner=pwd.getpwnam(p['user']);os.chown(temporary,owner.pw_uid,owner.pw_gid)
        os.chmod(temporary, 0o400); os.replace(temporary,destination)
        return {'status':'READY','sha256':expected,'bytes':size,'reused':False}


def extract(path, target, max_bytes):
    seen = set(); total = 0
    with tarfile.open(path, 'r:*') as archive:
        for member in archive:
            relative = PurePosixPath(member.name)
            require(not relative.is_absolute() and '..' not in relative.parts and '\\' not in member.name,
                    'Unsafe archive member')
            require(member.name not in seen and len(seen)<20000, 'Duplicate/member count')
            seen.add(member.name)
            require(member.isdir() or member.isfile(), 'Archive links/devices are forbidden')
            destination = target.joinpath(*relative.parts)
            if member.isdir(): destination.mkdir(parents=True,exist_ok=True); continue
            total += member.size; require(total <= max_bytes, 'Expanded archive bound')
            destination.parent.mkdir(parents=True,exist_ok=True)
            with archive.extractfile(member) as source, destination.open('xb') as output:
                shutil.copyfileobj(source,output,MIB)
            os.chmod(destination, 0o700 if member.mode & 0o111 else 0o600)


def group_memory(pgid):
    out = subprocess.check_output(['ps','-axo','pgid=,rss='],text=True,timeout=5)
    return sum(int(fields[1])*1024 for line in out.splitlines()
               if len(fields:=line.split())==2 and int(fields[0])==pgid)


def kernel_memory_peak(unit, root=Path('/sys/fs/cgroup/omc.slice/omc-ci.slice')):
    try:
        value=int((root/(unit+'.service')/'memory.peak').read_text())
        return value if value>=0 else None
    except (OSError,ValueError):
        # A short-lived/already collected cgroup is unmeasured, not zero RAM.
        return None


def tree_bytes(root):
    total=0
    for folder,dirs,files in os.walk(root):
        for name in files:
            try: total += (Path(folder)/name).lstat().st_size
            except FileNotFoundError: pass
    return total


class RetainedAdmissionUnavailable(ValueError):
    """A native admission scan must not turn a missing entry into free capacity."""


def descriptor_tree_bytes(root, *, deadline=None, entry_limit=None, max_depth=None, verify_root=False):
    """Traverse direct descriptors with the existing retained-tree link semantics."""
    root = Path(root).absolute()
    require(root.is_dir() and not root.is_symlink() and root.resolve() == root,
            'Retained root unavailable')
    before = root.stat() if verify_root else None
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    total = entries = 0

    def visit(directory_fd, depth):
        nonlocal total, entries
        if max_depth is not None and depth > max_depth:
            raise RetainedRefreshIncomplete('DEPTH_LIMIT')
        with os.scandir(directory_fd) as directory:
            for entry in directory:
                if deadline is not None:
                    refresh_tick(deadline)
                entries += 1
                if entry_limit is not None and entries > entry_limit:
                    raise RetainedRefreshIncomplete('ENTRY_LIMIT')
                if entry.is_dir(follow_symlinks=False):
                    child_fd = os.open(entry.name, flags, dir_fd=directory_fd)
                    try:
                        visit(child_fd, depth + 1)
                    finally:
                        os.close(child_fd)
                elif not (entry.is_symlink() and entry.is_dir(follow_symlinks=True)):
                    total += entry.stat(follow_symlinks=False).st_size

    descriptor = os.open(root, flags)
    try:
        if verify_root:
            opened = os.fstat(descriptor)
            require((opened.st_dev, opened.st_ino) == (before.st_dev, before.st_ino),
                    'Retained root changed before traversal')
        visit(descriptor, 0)
    finally:
        os.close(descriptor)
    if deadline is not None:
        refresh_tick(deadline)
    if verify_root:
        after = root.stat()
        require((before.st_dev, before.st_ino) == (after.st_dev, after.st_ino) and
                root.is_dir() and not root.is_symlink() and root.resolve() == root,
                'Retained root changed during admission')
    return total, entries


def complete_tree_bytes(root):
    """Count one retained root completely or reject the native admission scan."""
    try:
        total, _ = descriptor_tree_bytes(root, verify_root=True)
        return total
    except (OSError, ValueError, RecursionError) as error:
        raise RetainedAdmissionUnavailable('Retained storage measurement unavailable: ' + str(error)) from error


class RetainedRefreshIncomplete(Exception):
    def __init__(self, reason):
        self.reason = reason


def retained_roots(p):
    roots=[Path(p['root'])]
    if p.get('cache_root'):
        native=Path(p['cache_root']).parent
        require(Path(p['work_root']).parent==native,'Native workspace/cache owner must match')
        if native!=roots[0] and roots[0] not in native.parents:roots.append(native)
    return roots


def retained_bytes(p):
    return sum(complete_tree_bytes(root) for root in retained_roots(p))


def refresh_tick(deadline):
    if time.monotonic()>deadline:
        raise RetainedRefreshIncomplete('TIME_LIMIT')


def bounded_tree_bytes(root, *, deadline, entry_limit):
    try:
        return descriptor_tree_bytes(root, deadline=deadline, entry_limit=entry_limit,
                                     max_depth=RETAINED_REFRESH_MAX_DEPTH)
    except ValueError as error:
        raise ValueError('Retained root changed: ' + str(error)) from error


def read_accounting_record(path, limit):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as stream:
        info = os.fstat(stream.fileno())
        require(stat.S_ISREG(info.st_mode) and 0 <= info.st_size <= limit, 'Accounting record size or type')
        raw = stream.read(info.st_size + 1)
    require(len(raw) == info.st_size, 'Accounting record changed while reading')
    value = json.loads(raw)
    require(isinstance(value, dict), 'Accounting record must be an object')
    return value, len(raw)


def refresh_active_runs(p, *, deadline, entry_limit):
    root=Path(p['root'])/'runs'
    require(root.is_dir() and not root.is_symlink() and root.resolve()==root,'Run directory changed')
    entries=0
    remaining_bytes=RETAINED_REFRESH_MAX_RECORD_BYTES
    try:
        with os.scandir(root) as directory:
            for entry in directory:
                refresh_tick(deadline)
                entries+=1
                if entries>min(entry_limit, RETAINED_REFRESH_MAX_RUN_RECORDS):
                    raise RetainedRefreshIncomplete('RUN_RECORD_LIMIT')
                if not entry.is_dir(follow_symlinks=False):
                    raise RetainedRefreshIncomplete('RUN_DIRECTORY_CHANGED')
                record=Path(entry.path)/'run.json'
                value,size=read_accounting_record(record,min(MIB,remaining_bytes))
                remaining_bytes-=size
                if value.get('status') not in TERMINAL:
                    return True,entries
    except (FileNotFoundError, json.JSONDecodeError, OSError, ValueError, TypeError):
        raise RetainedRefreshIncomplete('RUN_STATE_UNAVAILABLE')
    return False,entries


def cached_retained_sample(p, *, now):
    path=Path(p['root'])/'storage-accounting.json'
    try:
        value,_=read_accounting_record(path,RETAINED_REFRESH_MAX_CACHE_BYTES)
        require(value['policy_sha256']==p['policy_sha256'],'Storage accounting policy changed')
        require(type(value['bytes']) is int and value['bytes']>=0,'Storage accounting bytes')
        require(type(value['observed_at_epoch']) in (int,float) and 0<=value['observed_at_epoch']<2**63,
                'Invalid storage observation timestamp')
        age=now-value['observed_at_epoch']
        return {'bytes':value['bytes'],'observed_at_epoch':value['observed_at_epoch'],'age_seconds':age}
    except (OSError,ValueError,KeyError,TypeError):
        return None


def save_retained_sample(path, value, deadline):
    temporary=path.with_name(path.name+'.refresh-'+str(os.getpid())+'.writing')
    try:
        with temporary.open('x') as stream:
            os.chmod(temporary,0o600)
            json.dump(value,stream,sort_keys=True)
            stream.flush()
            os.fsync(stream.fileno())
        refresh_tick(deadline)
        os.replace(temporary,path)
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        temporary.unlink(missing_ok=True)


def refresh_retained(p, expected):
    """Refresh retained-owner bytes only through an explicit bounded action."""
    root=Path(p['root'])
    started=time.monotonic()
    try:
        # Maintenance takes these two locks in this order. The refresh shares
        # that order and never queues behind a stage or a real owner action.
        with Lock(root/'owner.lock',blocking=False), Lock(root/'stage.lock',blocking=False):
            if '_path' in p:
                require(sha(p['_path']) == p['policy_sha256'], 'Retained refresh owner policy changed')
            try:
                require_storage(p)
            except ValueError:
                return {'schema':'omc-retained-refresh/1','status':'INCOMPLETE',
                        'reason':'STORAGE_BINDING_UNAVAILABLE',
                        'retained_limit_bytes':p['max_retained_bytes'],
                        'elapsed_seconds':round(time.monotonic()-started,3)}
            current=identity(p)
            fields=('host_uid','policy_sha256','runner_sha256','python_sha256')
            require(isinstance(expected,dict) and set(expected)==set(fields) and
                    all(expected[name]==current[name] for name in fields),
                    'Retained refresh owner identity changed')
            now=time.time()
            cached=cached_retained_sample(p,now=now)
            if cached is not None and 0<=cached['age_seconds']<=300:
                return {**current,'schema':'omc-retained-refresh/1','status':'REFRESHED','source':'FRESH_CACHE',
                        'retained_bytes':cached['bytes'],'retained_limit_bytes':p['max_retained_bytes'],
                        'observed_at_epoch':cached['observed_at_epoch'],'age_seconds':cached['age_seconds'],
                        'entries_scanned':0,'elapsed_seconds':round(time.monotonic()-started,3)}
            deadline=started+RETAINED_REFRESH_MAX_SECONDS
            active_runs,run_entries=refresh_active_runs(p,deadline=deadline,
                                                        entry_limit=RETAINED_REFRESH_MAX_ENTRIES)
            if active_runs:
                return {**current,'schema':'omc-retained-refresh/1','status':'INCOMPLETE','reason':'ACTIVE_OWNER_RUN',
                        'retained_limit_bytes':p['max_retained_bytes'],'entries_scanned':run_entries,
                        'elapsed_seconds':round(time.monotonic()-started,3)}
            total=0
            entries=run_entries
            for path in retained_roots(p):
                remaining=RETAINED_REFRESH_MAX_ENTRIES-entries
                value,count=bounded_tree_bytes(path,deadline=deadline,entry_limit=remaining)
                total+=value;entries+=count
            refresh_tick(deadline)
            observed=time.time()
            save_retained_sample(root/'storage-accounting.json',
                                 {'bytes':total,'observed_at_epoch':observed,
                                  'policy_sha256':p['policy_sha256']},deadline)
            return {**current,'schema':'omc-retained-refresh/1','status':'REFRESHED','source':'OWNER_SCAN',
                    'retained_bytes':total,'retained_limit_bytes':p['max_retained_bytes'],
                    'observed_at_epoch':observed,'age_seconds':0,'entries_scanned':entries,
                    'elapsed_seconds':round(time.monotonic()-started,3)}
    except BlockingIOError:
        return {'schema':'omc-retained-refresh/1','status':'INCOMPLETE','reason':'OWNER_OR_STAGE_BUSY',
                'retained_limit_bytes':p['max_retained_bytes'],
                'elapsed_seconds':round(time.monotonic()-started,3)}
    except RetainedRefreshIncomplete as error:
        return {'schema':'omc-retained-refresh/1','status':'INCOMPLETE','reason':error.reason,
                'retained_limit_bytes':p['max_retained_bytes'],
                'elapsed_seconds':round(time.monotonic()-started,3)}
    except OSError:
        return {'schema':'omc-retained-refresh/1','status':'INCOMPLETE','reason':'STORAGE_READ_ERROR',
                'retained_limit_bytes':p['max_retained_bytes'],
                'elapsed_seconds':round(time.monotonic()-started,3)}


def census_approval(p, expected, approval):
    fields = {'schema','id','host_uid','policy_sha256','runner_sha256','python_sha256',
              'max_seconds','max_entries'}
    require(isinstance(approval, dict) and set(approval) == fields and
            approval['schema'] == 'omc-retained-census-approval/1' and
            isinstance(approval['id'], str) and approval['id'] in CENSUS_BUDGETS and
            (approval['max_seconds'], approval['max_entries']) == CENSUS_BUDGETS[approval['id']] and
            type(approval['max_seconds']) is int and type(approval['max_entries']) is int,
            'Census approval contract')
    observed = identity(p)
    current = {name: observed[name] for name in
               ('host_uid', 'policy_sha256', 'runner_sha256', 'python_sha256')}
    require(isinstance(expected, dict) and set(expected) == set(current) and
            all(expected[name] == current[name] == approval[name] for name in current),
            'Census owner identity changed')
    return current


def census_record_path(p, approval):
    root = Path(p['root'])
    return root / ('retained-census-' + approval['id'] + '.json')


def save_census_record(path, value):
    temporary = path.with_name('.' + path.name + '.' + str(os.getpid()) + '.writing')
    try:
        with temporary.open('x') as stream:
            os.chmod(temporary, 0o600)
            json.dump(value, stream, sort_keys=True)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        temporary.unlink(missing_ok=True)


def read_census_record(p, approval):
    path = census_record_path(p, approval)
    value, _ = read_accounting_record(path, CENSUS_MAX_RECORD_BYTES)
    require(value.get('schema') == CENSUS_SCHEMA and value.get('approval') == approval,
            'Census result belongs to another approval')
    return value


def census_retained(p, expected, approval):
    """Consume one approval and publish only a complete sample to the native cache."""
    current = census_approval(p, expected, approval)
    path = census_record_path(p, approval)
    started = time.monotonic()
    try:
        with Lock(Path(p['root']) / 'owner.lock', blocking=False), Lock(Path(p['root']) / 'stage.lock', blocking=False):
            if path.exists():
                return read_census_record(p, approval)
            if '_path' in p:
                require(sha(p['_path']) == p['policy_sha256'], 'Census owner policy changed')
            current = census_approval(p, expected, approval)
            record = {**current, 'schema': CENSUS_SCHEMA, 'approval': approval, 'status': 'START_INTENT',
                      'started_at_epoch': time.time()}
            save_census_record(path, record)
            deadline = started + approval['max_seconds']
            entry_limit = approval['max_entries']
            try:
                require_storage(p)
                active, entries = refresh_active_runs(p, deadline=deadline, entry_limit=entry_limit)
                if active:
                    result = {**record, 'status': 'INCOMPLETE', 'reason': 'ACTIVE_OWNER_RUN',
                              'entries_scanned': entries, 'elapsed_seconds': round(time.monotonic() - started, 3)}
                else:
                    total = 0
                    for root in retained_roots(p):
                        value, count = bounded_tree_bytes(root, deadline=deadline,
                                                          entry_limit=entry_limit - entries)
                        total += value
                        entries += count
                    refresh_tick(deadline)
                    observed = time.time()
                    save_retained_sample(Path(p['root']) / 'storage-accounting.json',
                                         {'bytes': total, 'observed_at_epoch': observed,
                                          'policy_sha256': p['policy_sha256']}, deadline)
                    result = {**record, 'status': 'COMPLETE', 'retained_bytes': total,
                              'retained_limit_bytes': p['max_retained_bytes'], 'entries_scanned': entries,
                              'observed_at_epoch': observed, 'finished_at_epoch': time.time(),
                              'elapsed_seconds': round(time.monotonic() - started, 3)}
            except RetainedRefreshIncomplete as error:
                result = {**record, 'status': 'INCOMPLETE', 'reason': error.reason,
                          'elapsed_seconds': round(time.monotonic() - started, 3)}
            except (OSError, ValueError, KeyError, TypeError):
                result = {**record, 'status': 'INCOMPLETE', 'reason': 'STORAGE_READ_ERROR',
                          'elapsed_seconds': round(time.monotonic() - started, 3)}
            save_census_record(path, result)
            return result
    except BlockingIOError:
        return {**current, 'schema': CENSUS_SCHEMA, 'approval': approval, 'status': 'INCOMPLETE',
                'reason': 'OWNER_OR_STAGE_BUSY', 'elapsed_seconds': round(time.monotonic() - started, 3)}


def show_retained_census(p, expected, approval):
    census_approval(p, expected, approval)
    return read_census_record(p, approval)


def check_mounts_below(target):
    """Do not cross a mounted filesystem when retiring a completed workspace."""
    if sys.platform == 'linux':
        for line in Path('/proc/self/mountinfo').read_text().splitlines():
            mount = Path(re.sub(r'\\([0-7]{3})', lambda m: chr(int(m[1],8)), line.split()[4]))
            require(mount != target and target not in mount.parents, 'Mounted path in workspace')
    else:
        for folder, _, _ in os.walk(target):
            require(not os.path.ismount(folder), 'Mounted path in workspace')


def retire_verified_workspace(p, file, row, work_root, before_retire=None, deadline=None):
    """Return retired logical bytes only after verifying the retained source and CI result."""
    if 'write_budget' in row and before_retire is not None:
        return None  # This run never owned a durable workspace at work_root/key.
    name = row['key']
    result_file=file.parent/'task-result.json'
    if before_retire is not None and result_file.is_file():
        task,_ = read_accounting_record(result_file,MIB)
    else:
        task=json.loads(result_file.read_text()) if result_file.is_file() else {}
    custom = (before_retire is not None and task.get('schema')=='omc-ci-result/1' and
              task.get('repository') in recovery_projects(p))
    if not ((custom or (task.get('schema') in CI_RESULT_SCHEMAS and task.get('repository') in DGX_CI_PROJECTS))
            and task.get('state')=='success'
            and task.get('group')==row['task'] and task.get('revision')==row['revision']
            and task.get('archiveSha256')==row['archive_sha256'] and task.get('steps')
            and all(s.get('status')=='passed' and s.get('exitCode')==0 for s in task['steps'])):
        return None
    require(all((file.parent/part).is_file() for part in ('request.json','stdout','stderr')),
            'Execution evidence must remain readable')
    archive=archive_path(p,row['archive_sha256'])
    require(archive.is_file() and not archive.is_symlink() and archive_identity(archive)[0]==row['archive_sha256'],
            'Verified source archive required before scratch retirement')
    if 'write_budget' in row:
        row.update(workspace_retired_at=time.time(), workspace_logical_bytes=0, retired_as='PRIVATE_TMPFS_RELEASED')
        save(file,row)
        return 0
    if custom:
        request,_ = read_accounting_record(file.parent/'request.json',MIB)
        require(all(request.get(k)==row[k] for k in ('key','task','revision','archive_sha256')),
                'Recovery request binding differs')
        metadata = None
        with tarfile.open(archive,'r|*') as stream:
            for member in stream:
                if member.name == 'cluster-input.json':
                    require(metadata is None and member.isfile() and member.size <= 8192, 'Invalid source metadata')
                    metadata = json.load(stream.extractfile(member))
        require(isinstance(metadata,dict) and metadata.get('repository')==task['repository'] and
                metadata.get('revision')==row['revision'], 'Recovery source metadata differs')
    workspace=work_root/name
    require(not workspace.is_symlink() and workspace.resolve()==workspace, 'Workspace binding changed')
    targets=[workspace/part for part in ('source','tmp')]
    require(all(not target.is_symlink() for target in targets), 'Scratch binding changed')
    present = [target for target in targets if target.exists()]
    released = 0
    for target in present:
        require(target.is_dir() and not os.path.ismount(target), 'Unexpected scratch object')
        if before_retire is None:
            released += tree_bytes(target)
        else:
            check_mounts_below(target)
            size,_ = bounded_tree_bytes(target,deadline=deadline,entry_limit=RETAINED_REFRESH_MAX_ENTRIES)
            released += size
    if before_retire is not None:
        if not present:
            return None
        before_retire()
    for target in present:
        shutil.rmtree(target)
    row.update(workspace_retired_at=time.time(),workspace_logical_bytes=released)
    save(file, row)
    return released


def maintenance(p):
    require_storage(p)
    """Retire reproducible CI scratch: verified successes, and failures the same
    repository and group later superseded with a verified success. Keep evidence.

    No age-only cleanup, unknown/active run deletion, cache-directory purge or
    service termination. A staged input has a ten-minute submission lease.
    """
    require(p.get('maintain_successful_ci') is True, 'CI maintenance is not enabled')
    root=Path(p['root']); work_root=Path(p.get('work_root',str(root/'runs')))
    require(root.resolve()==root and work_root.resolve()==work_root, 'Workspace root changed')
    answer={'cleaned':[], 'preserved':[], 'packages_removed':[], 'scratch_logical_bytes':0}
    with Lock(root/'owner.lock'), Lock(root/'stage.lock'):
        # Retiring derived bytes invalidates a previous usage sample.
        (root/'storage-accounting.json').unlink(missing_ok=True)
        rows=[]
        for file in sorted((root/'runs').glob('*/run.json')):
            row=json.loads(file.read_text());key(row['key'])
            require(file.parent.name==row['key'], 'Run directory identity differs')
            rows.append((file,row))
        for file,row in rows:
            name=row['key']
            if row['status']!='SUCCEEDED' or row['task'] not in REGENERABLE_TASKS:
                answer['preserved'].append(name);continue
            if row.get('workspace_retired_at'):continue
            released = retire_verified_workspace(p, file, row, work_root)
            if released is None:
                answer['preserved'].append(name);continue
            answer['cleaned'].append(name);answer['scratch_logical_bytes']+=released
        retire_superseded_failures(p,rows,work_root,answer)
        # Retain the latest two successful revisions per repository, all active,
        # failed, unverified, unknown and recently staged packages. Reproducible
        # old input bytes may be restaged by the normal immutable Git exporter.
        protected=set(); repositories={}; references={}
        for file,row in rows:
            digest_=row['archive_sha256'];references.setdefault(digest_,[]).append(row)
            if not row.get('workspace_retired_at'):
                protected.add(digest_);continue
            # A superseded failure keeps its evidence but never holds a retention slot.
            if row.get('retired_as')=='SUPERSEDED_FAILURE':continue
            task=json.loads((file.parent/'task-result.json').read_text())
            group=repositories.setdefault(task['repository'],{})
            group[digest_]=max(group.get(digest_,0),row['finished_at_epoch'])
        for revisions in repositories.values():
            protected.update(sorted(revisions,key=revisions.get,reverse=True)[:2])
        for digest_,users in references.items():
            archive=archive_path(p,digest_)
            if digest_ in protected or not archive.exists():continue
            if time.time()-archive.stat().st_mtime<600:continue
            require(not archive.is_symlink() and archive_identity(archive)[0]==digest_, 'Cached archive changed')
            archive.unlink();answer['packages_removed'].append(digest_)
            for file,row in rows:
                if row['archive_sha256']==digest_:
                    row['input_cache_retired_at']=time.time();save(file,row)
    return answer


def recovery_memory_ready(p, max_stall):
    if memory_available() < p['reserve_bytes'] + 128*MIB:
        return False
    if max_stall is None:
        return True
    require(type(max_stall) in (int,float) and 0 <= max_stall <= 100, 'Invalid memory stall threshold')
    try:
        lines = Path('/proc/pressure/memory').read_text().splitlines()
        full, = [line for line in lines if line.startswith('full ')]
        pressure = float(dict(field.split('=') for field in full.split()[1:])['avg10'])
    except (OSError,KeyError,ValueError):
        return False
    return 0 <= pressure <= max_stall


def recovery_records(root, deadline):
    runs = root/'runs'
    require(runs.resolve()==runs and runs.is_dir(), 'Recovery runs location changed')
    remaining = RETAINED_REFRESH_MAX_RECORD_BYTES
    records = []
    for index, directory in enumerate(runs.iterdir()):
        require(index < RETAINED_REFRESH_MAX_RUN_RECORDS and time.monotonic()<deadline, 'Recovery scan budget')
        file = directory/'run.json'
        require(directory.is_dir() and file.resolve()==file, 'Indirect recovery run record')
        row, size = read_accounting_record(file, min(remaining,MIB))
        remaining -= size
        require(directory.name == key(row['key']), 'Run directory identity differs')
        records.append((file,row))
    return sorted(records, key=lambda item:item[1]['key'])


def recovery_generation(records):
    # Only signals a change worth rechecking. The archive and result are
    # independently verified again before any bytes can be retired.
    return digest([(r['key'],r['revision'],r['archive_sha256']) for _,r in records
                   if r['status']=='SUCCEEDED' and r['task'] in REGENERABLE_TASKS
                   and 'write_budget' not in r and not r.get('workspace_retired_at')])


def storage_recovery(p, operation, guard=None):
    """One verified completed workspace per call. A lookup can never start maintenance."""
    require(isinstance(operation, str) and re.fullmatch('[0-9a-f]{32}',operation), 'Invalid recovery ID')
    root = Path(p['root'])
    receipt = root/'storage-recovery.json'
    def latest():
        if not receipt.exists():
            return {}
        require(receipt.is_file() and not receipt.is_symlink() and receipt.stat().st_size <= 8192,
                'Invalid recovery receipt')
        value = json.loads(receipt.read_bytes())
        require(isinstance(value,dict) and value.get('status') in
                {'INTENT','CLEANED','NO_CANDIDATE','DEFERRED'}, 'Unreadable recovery receipt')
        return value
    previous = latest()
    if guard is None:
        if previous.get('operation') != operation:
            return {'status':'UNKNOWN','operation':operation}
        if previous['status']=='NO_CANDIDATE':
            rows = recovery_records(root,time.monotonic()+RETAINED_REFRESH_MAX_SECONDS)
            return {**previous,'candidate_set_changed':recovery_generation(rows) != previous['generation']}
        return previous
    require_storage(p)
    with Lock(root/'owner.lock'), Lock(root/'stage.lock'):
        previous = latest()
        current = identity(p)
        pins = ('host_uid','python_sha256','runner_sha256','policy_sha256')
        require(p.get('maintain_successful_ci') is True and p.get('physical_pool_uuid')
                and guard.get('pool_uuid') == p['physical_pool_uuid']
                and all(guard.get(k) == current[k] for k in pins)
                and sha(p['_path']) == p['policy_sha256'], 'Storage recovery owner binding differs')
        require(set(guard) == {*pins,'pool_uuid','expires','max_memory_full_avg10'}, 'Recovery guard contract')
        if previous.get('operation') == operation:
            return previous
        require(previous.get('status') != 'INTENT', 'Prior storage recovery needs reconciliation')
        base = {'operation':operation, 'pool_uuid':p['physical_pool_uuid']}
        def record(status, **fields):
            value = {**base, 'status':status, **fields}
            save(receipt,value)
            fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
            try: os.fsync(fd)
            finally: os.close(fd)
            return value
        def permitted():
            return (0 < guard['expires'] - time.time() <= 300
                    and recovery_memory_ready(p, guard['max_memory_full_avg10']))
        if not permitted():
            return record('DEFERRED')
        deadline = time.monotonic() + min(RETAINED_REFRESH_MAX_SECONDS, guard['expires']-time.time())
        rows = recovery_records(root,deadline)
        if any(row['status'] not in TERMINAL for _,row in rows):
            return record('DEFERRED')
        work_root = Path(p.get('work_root',str(root/'runs')))
        require(root.resolve()==root and work_root.resolve()==work_root, 'Workspace root changed')
        def before_retire():
            require(time.monotonic() < deadline and permitted() and sha(p['_path']) == p['policy_sha256'], 'Recovery admission expired')
            record('INTENT')
            (root/'storage-accounting.json').unlink(missing_ok=True)
        for file,row in rows:
            if time.monotonic() >= deadline:
                return record('DEFERRED')
            if row['status']!='SUCCEEDED' or row['task'] not in REGENERABLE_TASKS or row.get('workspace_retired_at'):
                continue
            released = retire_verified_workspace(p, file, row, work_root, before_retire, deadline)
            if released is not None:
                return record('CLEANED',logical_bytes=released)
        return record('NO_CANDIDATE',generation=recovery_generation(rows))


def retire_superseded_failures(p, rows, work_root, answer):
    """Release scratch of a failed shard once the same repository and group later verified.

    Request, output and task result stay as evidence; the input archive becomes
    collectable like an old success. A failure without an identifiable shard
    result, or with no later verified success, is kept.
    """
    latest={}
    for file,row in rows:
        if row.get('workspace_retired_at') and row.get('retired_as')!='SUPERSEDED_FAILURE':
            task=json.loads((file.parent/'task-result.json').read_text())
            slot=(task['repository'],row['task'])
            latest[slot]=max(latest.get(slot,0),row['finished_at_epoch'])
    answer['superseded']=[]
    for file,row in rows:
        name=row['key']
        if 'write_budget' in row or row['status'] not in ('FAILED','CANCELLED') or row['task'] not in REGENERABLE_TASKS or row.get('workspace_retired_at'):
            continue
        result_file=file.parent/'task-result.json'
        task=json.loads(result_file.read_text()) if result_file.is_file() else {}
        if not (task.get('schema') in CI_RESULT_SCHEMAS and task.get('repository') in DGX_CI_PROJECTS
                and task.get('group')==row['task'] and task.get('archiveSha256')==row['archive_sha256']):
            continue
        newer=latest.get((task['repository'],row['task']));finished=row.get('finished_at_epoch')
        if newer is None or not isinstance(finished,(int,float)) or newer<=finished:continue
        require(all((file.parent/part).is_file() for part in ('request.json','stdout','stderr','task-result.json')),
                'Failure evidence must remain readable')
        workspace=work_root/name
        require(not workspace.is_symlink() and workspace.resolve()==workspace, 'Workspace binding changed')
        targets=[workspace/part for part in ('source','tmp')]
        require(all(not target.is_symlink() for target in targets), 'Scratch binding changed')
        released=0
        for target in targets:
            if target.exists():
                require(target.is_dir() and not os.path.ismount(target), 'Unexpected scratch object')
                released+=tree_bytes(target);shutil.rmtree(target)
        row.update(workspace_retired_at=time.time(),workspace_logical_bytes=released,
                   retired_as='SUPERSEDED_FAILURE',superseded_by_finished_at=newer)
        save(file,row);answer['superseded'].append(name);answer['scratch_logical_bytes']+=released
        if name in answer['preserved']:answer['preserved'].remove(name)


def maybe_maintain(p):
    if not p.get('maintain_successful_ci'):return None
    try:return maintenance(p)
    except (OSError,ValueError,KeyError) as error:
        # A cleanup fault must remain visible without changing a completed test
        # into a test failure or making an unverified deletion.
        return {'status':'ERROR','reason':str(error)}


def budget_helper(p):
    helper = Path(__file__).resolve().with_name('bounded_tmp.py')
    pin = p.get('bounded_tmp_sha256')
    if (sys.platform == 'linux' and pin and helper.is_file() and sha(helper) == pin
            and all(os.access('/usr/bin/'+name, os.X_OK) for name in ('unshare','mount','bwrap'))):
        return helper
    return None


def validate_write_budget(p, request):
    budget = request['write_budget']
    require(isinstance(budget,dict) and set(budget)=={'bytes','inodes','helper_sha256'}
            and type(budget['bytes']) is int and 0 < budget['bytes'] <= min(request['memory_bytes']//2,request['disk_bytes'])
            and type(budget['inodes']) is int and 2 <= budget['inodes'] <= 1048576
            and budget_helper(p) and budget['helper_sha256'] == p['bounded_tmp_sha256'],
            'Native payload write budget unavailable')
    return budget


def worker(p, directory, *, isolated=False):
    if not isolated:
        require_storage(p)
    request=json.loads((directory/'request.json').read_text())
    if sys.platform=='linux':
        cgroup=Path('/sys/fs/cgroup')/Path('/proc/self/cgroup').read_text().strip().split('::',1)[1].lstrip('/')
        require(int((cgroup/'memory.max').read_text())==request['memory_bytes'],'Kernel memory cap mismatch')
        require((cgroup/'memory.swap.max').read_text().strip()=='0','Kernel swap cap mismatch')
    if isolated or 'write_budget' in request:
        budget = validate_write_budget(p, request)
        if not isolated:
            import runpy
            module = runpy.run_path(str(budget_helper(p)))
            module['probe']()
            target = [p['python'],'-ISB',str(Path(__file__).resolve()),'--config',p['_path'],
                      'isolated-worker','--key',request['key']]
            args = module['command'](target,budget,result_file=directory/'task-result.json')
            os.execv(args[0],args)
        fs = os.statvfs('/tmp')
        require(os.statvfs(directory).f_flag & os.ST_RDONLY and fs.f_blocks*fs.f_frsize == budget['bytes']
                and fs.f_files == budget['inodes'], 'Isolated worker filesystems differ')
    workspace=Path('/tmp/work') if isolated else Path(p.get('work_root',p['root']+'/runs'))/request['key']
    workspace.mkdir(parents=True,exist_ok=True)
    source=workspace/'source'; source.mkdir()
    archive=archive_path(p,request['archive_sha256'])
    require(archive_identity(archive,p['max_archive_bytes'])[0]==request['archive_sha256'],'Archive changed')
    extract(archive,source,min(p['max_archive_bytes'],request.get('disk_bytes',p['max_run_bytes'])))
    task=p['tasks'][request['task']]
    special=(p.get('task_workers') or {}).get(request['task'])
    program=Path(special['path'] if special else p['worker'])
    require(sha(program)==(special['sha256'] if special else p['worker_sha256']),'Task worker changed')
    env={k:v for k,v in os.environ.items() if k in {'HOME','PATH','LANG','USER','LOGNAME','SYSTEMROOT'}}
    tmp=workspace/'tmp' if isolated else temporary_directory(p,request['key'],workspace)
    env.update(CI='true',TMPDIR=str(tmp),TMP=str(tmp),TEMP=str(tmp),
               OMC_CLUSTER_SOURCE=str(source),OMC_CLUSTER_RESULT=str(directory/'task-result.json'),
               OMC_CLUSTER_REQUEST=str(directory/'request.json'),OMC_CLUSTER_NODE=p['host_uid'],
               OMC_CLUSTER_TOOLS=json.dumps(p.get('tools',{})),OMC_CLUSTER_CACHE=p.get('cache_root',str(Path(p['root'])/'cache')))
    env['HOME']=p['home']
    if isolated:
        for var, child in [('HOME','home'),('OMC_CLUSTER_CACHE','cache')]:
            (workspace/child).mkdir()
            env[var]=str(workspace/child)
        env['OMC_CLUSTER_RESULT']='/tmp/omc-task-result.json'
    env['PATH']=str(Path(p['tools']['node']).parent)+':'+str(Path(p['tools']['uv']).parent)+':/usr/bin:/bin:/usr/sbin:/sbin'
    tmp.mkdir()
    if p.get('storage_binding') and not isolated:
        role = 'tmp_root' if p.get('tmp_root') else 'work_root'
        expected = p['storage_binding']['volumes'][role]['identity']
        require(volume_observation(tmp)['identity'] == expected, 'Worker temporary volume changed')
    os.execve(p['python'],[p['python'],str(program),task],env)


def temporary_directory(p, run_key, workspace=None):
    """Where a run's TMPDIR lives: under the owner's tmp_root when set, else in its workspace."""
    if p.get('tmp_root'):return Path(p['tmp_root'])/run_key
    return (workspace or Path(p.get('work_root',p['root']+'/runs'))/run_key)/'tmp'


def result(p, record, directory):
    value={**record,'current_owner':identity(p)}
    if record['status'] in TERMINAL:
        for name in ('stdout','stderr'):
            path=directory/name
            if not path.exists() and record.get('reason')=='HOST_REBOOT':
                value.setdefault('missing_output_files',[]).append(name);value[name]=''
            else:value[name]=path.read_text(errors='replace')[-8*MIB:]
        task=directory/'task-result.json'
        if task.exists():
            require(task.stat().st_size<=MIB,'Task result bound')
            value['task_result']=json.loads(task.read_text())
    return value


def systemd_state(unit):
    require(re.fullmatch('omc-ci-[a-f0-9]{24}',unit),'Bound native unit required')
    prefix=[] if os.getuid()==0 else ['/usr/bin/sudo','-n']
    fields='LoadState,ActiveState,SubState,MainPID,ControlGroup,InvocationID,Description'
    response=subprocess.run([*prefix,'/usr/bin/systemctl','show',unit,'--property='+fields,'--no-pager'],
                            capture_output=True,text=True,timeout=5)
    text=response.stdout.decode() if isinstance(response.stdout,bytes) else response.stdout
    require(len(text)<=8192,'Unit observation bound')
    values=dict(line.split('=',1) for line in text.splitlines() if '=' in line)
    require(values.get('LoadState')=='not-found' or (response.returncode==0 and values.get('LoadState')=='loaded'),
            'Native unit observation unavailable')
    return values


def remember_unit(value,observed):
    if observed.get('LoadState')=='not-found':return
    require(observed.get('Description')=='OMC request '+value['request_sha256'],'Native unit request mismatch')
    invocation=observed.get('InvocationID','')
    require(re.fullmatch('[a-f0-9]{32}',invocation),'Native invocation unavailable')
    previous=value.get('unit_identity')
    require(not previous or previous['invocation_id']==invocation,'Native unit invocation changed')
    group=observed.get('ControlGroup','') or (previous or {}).get('control_group','')
    require(group.startswith('/') and '..' not in Path(group).parts and
            Path(group).name==value['unit']+'.service','Native unit cgroup mismatch')
    value['unit_identity']={'invocation_id':invocation,'control_group':group,'description':observed['Description']}


def systemd_cgroup_empty(unit,identity):
    group=(identity or {}).get('control_group','/omc.slice/omc-ci.slice/'+unit+'.service')
    require(group.startswith('/') and '..' not in Path(group).parts and Path(group).name==unit+'.service','Native cgroup binding')
    path=Path('/sys/fs/cgroup')/group.lstrip('/')
    if not path.exists():return True
    values=dict(line.split() for line in (path/'cgroup.events').read_text().splitlines())
    return values.get('populated')=='0'


def termination_observation(value):
    observed=systemd_state(value['unit']);remember_unit(value,observed)
    empty=systemd_cgroup_empty(value['unit'],value.get('unit_identity'))
    if observed.get('LoadState')=='not-found':
        confirmed=empty and bool(value.get('unit_identity') or value.get('client_wait_completed'))
    else:
        confirmed=empty and observed.get('ActiveState') in {'inactive','failed'} and observed.get('MainPID')=='0'
    return {'confirmed':confirmed,'observed_at':time.time(),'unit':observed,'cgroup_empty':empty}


def boot_id():
    value=Path('/proc/sys/kernel/random/boot_id').read_text().strip()
    require(re.fullmatch('[a-f0-9]{8}(-[a-f0-9]{4}){3}-[a-f0-9]{12}',value),'Native boot identity unavailable')
    return value


def process_start(pid):
    require(type(pid) is int and pid>0,'Native supervisor identity unavailable')
    try:return Path('/proc/'+str(pid)+'/stat').read_text().rsplit(')',1)[1].split()[19]
    except FileNotFoundError:return None


def recover_termination(p,directory):
    """Read the same unit after an uncertain stop; never starts another workload."""
    require_storage(p)
    with Lock(Path(p['root'])/'owner.lock'):
        path=directory/'run.json';value=json.loads(path.read_text())
        if value['status'] not in {'START_INTENT','RUNNING','UNKNOWN'} or value.get('enforcement')!='SYSTEMD_CGROUP':return value
        require(all(value.get(k)==v for k,v in identity(p).items()),'Original native execution owner changed')
        if value.get('boot_id'):
            previous=value['boot_id'];current=boot_id()
            require(re.fullmatch('[a-f0-9]{8}(-[a-f0-9]{4}){3}-[a-f0-9]{12}',previous),'Recorded boot identity invalid')
            if previous!=current:
                # A reboot proves the old execution ended, not what external
                # effects it completed. Do not signal an old PID or rerun it.
                unit=value.get('unit') or 'omc-ci-'+hashlib.sha256(value['key'].encode()).hexdigest()[:24]
                observed=systemd_state(unit)
                require(observed.get('LoadState')=='not-found' and systemd_cgroup_empty(unit,None),
                        'A native unit exists after reboot; inspect before releasing the old reservation')
                value.update(status='FAILED',reason='HOST_REBOOT',effect_status='UNKNOWN',
                    finished_at_epoch=time.time(),recovered_at_epoch=time.time(),
                    termination={'confirmed':True,'method':'BOOT_CHANGED_AND_UNIT_ABSENT',
                                 'previous_boot_id':previous,'current_boot_id':current,'unit':observed})
                require_storage(p);save(path,value);return value
        if value['status']!='UNKNOWN':
            # Legacy rows lack enough identity. Age or a missing numeric PID
            # alone never frees their reservation.
            if not value.get('boot_id') or not value.get('supervisor_start_ticks') or not value.get('unit_identity'):return value
            if process_start(value['supervisor_pid'])==value['supervisor_start_ticks']:return value
            value.update(terminal_candidate='FAILED',stop_reason='SUPERVISOR_LOST')
        try:observation=termination_observation(value)
        except (OSError,ValueError,subprocess.SubprocessError) as error:
            observation={'confirmed':False,'error':str(error)[:400],'observed_at':time.time()}
        value['termination']=observation
        if observation['confirmed']:
            candidate=value.get('terminal_candidate','FAILED')
            require(candidate in TERMINAL,'Invalid terminal candidate')
            if candidate=='SUCCEEDED':require(value.get('client_wait_completed') and value.get('returncode')==0,'No successful native wait acknowledgement')
            value.update(status=candidate,reason=value.get('stop_reason'),finished_at_epoch=time.time(),recovered_at_epoch=time.time())
        require_storage(p);save(path,value);return value


@contextmanager
def captured_process(command, directory, limit):
    """Cap the combined on-disk logs even when a writer bursts between owner samples."""
    with (directory/'stdout').open('xb') as stdout, (directory/'stderr').open('xb') as stderr:
        process=subprocess.Popen(command,stdout=subprocess.PIPE,stderr=subprocess.PIPE,
                                 stdin=subprocess.DEVNULL,start_new_session=True)
        stop=threading.Event()
        fault=[]
        def drain():
            remaining=limit
            try:
                with selectors.DefaultSelector() as selector:
                    for source,dest in ((process.stdout,stdout),(process.stderr,stderr)):
                        selector.register(source,selectors.EVENT_READ,dest)
                    while selector.get_map():
                        events=selector.select(0.1)
                        if not events and stop.is_set():break
                        for key,_ in events:
                            block=os.read(key.fd,65536)
                            if not block:
                                selector.unregister(key.fileobj)
                                continue
                            count=min(remaining,len(block))
                            if count:
                                key.data.write(block[:count]);remaining-=count
                            if count<len(block) and not fault:fault.append('OUTPUT_LIMIT')
                        if stop.is_set() and fault:break
            except OSError:
                fault.append('OUTPUT_STORAGE_ERROR')
        reader=threading.Thread(target=drain)
        reader.start()
        try:
            yield process,fault
        finally:
            stop.set();reader.join()
            process.stdout.close();process.stderr.close()


def run(p, request):
    fields={'key','task','archive_sha256','revision','memory_bytes','timeout_seconds','input_sha256','policy_sha256','runner_sha256'}
    binding=request.get('settlement_binding')
    extras=({'disk_bytes'} if 'disk_bytes' in request else set()) | ({'settlement_binding'} if binding is not None else set())
    if 'rollout_scope_sha256' in request:
        require(isinstance(request['rollout_scope_sha256'], str) and
                re.fullmatch('[0-9a-f]{64}', request['rollout_scope_sha256']), 'Invalid rollout ledger scope')
        extras.add('rollout_scope_sha256')
    if 'write_budget' in request:
        extras.add('write_budget')
    require(set(request)==fields|extras,'Request fields')
    key(request['key']); require(request['task'] in p['tasks'],'Task not installed')
    if binding is not None:
        require(request['task']=='feedback-browser' and isinstance(binding,dict) and
                set(binding)=={'schema','job_id','terms_digest'} and binding['schema']=='mhc-hoh-test-credit-binding/1' and
                binding['job_id']==request['key'] and isinstance(binding['terms_digest'],str) and
                re.fullmatch(r'[a-f0-9]{64}',binding['terms_digest']),'TEST_CREDIT binding')
    require(re.fullmatch('[a-f0-9]{40}',request['revision']),'Exact revision required')
    require(request['policy_sha256']==p['policy_sha256'] and request['runner_sha256']==sha(__file__),'Owner changed')
    require(128*MIB<=request['memory_bytes']<=p['max_memory_bytes'],'Memory request')
    require(1<=request['timeout_seconds']<=p['max_seconds'],'Time request')
    root=Path(p['root']); directory=root/'runs'/request['key']; record=directory/'run.json'
    require_storage(p)
    if 'rollout_scope_sha256' in request:
        require(rollout_scope(p) == request['rollout_scope_sha256'], 'Rollout ledger or admission limits changed')
    cleanup=maybe_maintain(p)
    with Lock(root/'owner.lock'):
        if 'rollout_scope_sha256' in request:
            require(rollout_scope(p) == request['rollout_scope_sha256'], 'Rollout ledger or admission limits changed')
        if record.exists():
            old=json.loads(record.read_text()); require(old['request_sha256']==digest(request),'Run key changed')
            return result(p,old,directory)
        if 'write_budget' in request:
            validate_write_budget(p,request)
        disk_budget=request.get('disk_bytes',p['max_run_bytes'])
        if 'disk_bytes' in request:
            require(type(disk_budget) is int and 16*MIB<=disk_budget<=p['max_run_bytes'],
                    'Disk request exceeds owner cap or is below 16 MiB')
        require(not directory.exists(),'Uncertain prior run')
        require(archive_path(p,request['archive_sha256']).is_file(),'Archive not staged')
        source_metadata(archive_path(p,request['archive_sha256']),p,request)
        state=status(p,disk_budget)
        require(state['active']<p['max_parallel'],'OWNER_BUSY')
        require(state['available_bytes']>=request['memory_bytes']+p['reserve_bytes']+state['reserved_bytes'],'MEMORY_RESERVE')
        require(state['room_bytes']>=request['memory_bytes'],'OWNER_BUSY')
        require(not state['admission_blockers'],state['admission_blockers'][0] if state['admission_blockers'] else '')
        work_root=Path(p.get('work_root',p['root']+'/runs'))
        try:
            retained=retained_bytes(p)
        except RetainedAdmissionUnavailable:
            # No request directory or accounting sample exists yet. The
            # coordinator may preserve its ID as WAITING and recheck later.
            return retained_measurement_refusal(p, request)
        save(root/'storage-accounting.json',{'bytes':retained,'observed_at_epoch':time.time(),
                                           'policy_sha256':p['policy_sha256']})
        require(retained+state.get('reserved_disk_bytes',0)+disk_budget<=p['max_retained_bytes'],'Retained owner storage budget')
        require(sha(p['_path'])==p['policy_sha256'],'Policy changed before admission')
        directory.mkdir(); save(directory/'request.json',request)
        if sys.platform=='linux' and os.getuid()==0:
            owner=pwd.getpwnam(p['user'])
            os.chown(directory,owner.pw_uid,owner.pw_gid)
            os.chown(directory/'request.json',owner.pw_uid,owner.pw_gid)
        value={'schema':'omc-cluster-run/1',**identity(p),**request,'request_sha256':digest(request),
               'status':'START_INTENT','started_at_epoch':time.time(),'enforcement':state['enforcement'],
               'maintenance_before_admission':cleanup}
        if sys.platform=='linux':
            value.update(boot_id=boot_id(),supervisor_pid=os.getpid(),supervisor_start_ticks=process_start(os.getpid()))
        save(record,value)
    command=[p['python'],str(Path(__file__).resolve()),'--config',p['_path'],'worker','--key',request['key']]
    unit='omc-ci-'+hashlib.sha256(request['key'].encode()).hexdigest()[:24]
    if sys.platform=='linux':
        command=['/usr/bin/systemd-run','--quiet','--wait','--pipe','--collect','--service-type=exec',
            '--unit='+unit,'--description=OMC request '+value['request_sha256'],'--slice=omc-ci.slice','-p','User='+p['user'],'-p','WorkingDirectory='+str(directory),
            '-p','MemoryMax='+str(request['memory_bytes']),'-p','MemorySwapMax=0',
            '-p','CPUQuota='+str(p['cpu_cores']*100)+'%','-p','TasksMax=256',
            '-p','RuntimeMaxSec='+str(request['timeout_seconds']),'-p','KillMode=control-group',
            '-p','NoNewPrivileges=yes','-p','UMask=0077',*command]
        if p['host_uid']=='host:inspect-eval-01':
            command[1:1]=['-p','OOMScoreAdjust=1000','-p','ProtectHome=yes']
        if p['host_uid']=='host:dgx':
            command[1:1]=['-p','OOMScoreAdjust=1000','-p','ProtectHome=yes','-p','ProtectSystem=strict',
                          '-p','PrivateTmp=yes','-p','PrivateDevices=yes','-p','ReadWritePaths='+p['root'],
                          '-p','InaccessiblePaths=-/data -/srv -/opt']
            if p.get('dns'):command[1:1]=['-p','BindReadOnlyPaths='+p['dns']['path']+':/etc/resolv.conf']
        if os.getuid()!=0: command=['/usr/bin/sudo','-n',*command]
    started=time.monotonic(); reason=None; peak=None;client_forced=False;stop_error=None;capture_attempts=0
    with captured_process(command,directory,8*MIB) as (process,log_fault):
        value.update(status='RUNNING',supervisor_pid=os.getpid(),child_pid=process.pid,unit=unit);save(record,value)
        try:
            while process.poll() is None:
                if sys.platform=='linux' and not value.get('unit_identity') and capture_attempts<3:
                    capture_attempts+=1
                    try:remember_unit(value,systemd_state(unit));save(record,value)
                    except (OSError,ValueError,subprocess.SubprocessError) as error:stop_error=str(error)[:400]
                if (directory/'cancel').exists(): reason='CANCELLED'
                elif time.monotonic()-started>request['timeout_seconds']+10: reason='TIMEOUT'
                elif log_fault: reason=log_fault[0]
                if sys.platform=='darwin':
                    peak=max(peak or 0,group_memory(process.pid))
                    if peak>request['memory_bytes']: reason='MEMORY_LIMIT'
                else:
                    measured=kernel_memory_peak(unit)
                    if measured is not None:peak=max(peak or 0,measured)
                if 'write_budget' not in request and int(time.monotonic()-started)%15==0:
                    work=work_root/request['key']
                    used=tree_bytes(directory)+(tree_bytes(work) if work!=directory else 0)
                    if p.get('tmp_root'):used+=tree_bytes(temporary_directory(p,request['key']))
                    if used>disk_budget:reason='DISK_LIMIT'
                if reason: break
                time.sleep(1)
        finally:
            if sys.platform=='linux':
                prefix=[] if os.getuid()==0 else ['/usr/bin/sudo','-n']
                try:
                    observed=systemd_state(unit);remember_unit(value,observed)
                    if observed.get('LoadState')!='not-found':
                        response=subprocess.run([*prefix,'/usr/bin/systemctl','stop',unit],capture_output=True,timeout=20)
                        if response.returncode:stop_error='Native stop returned '+str(response.returncode)
                except (OSError,ValueError,subprocess.SubprocessError) as error:stop_error=str(error)[:400]
            else:
                try: os.killpg(process.pid,signal.SIGTERM)
                except ProcessLookupError: pass
            try: process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                client_forced=True
                os.killpg(process.pid,signal.SIGKILL);process.wait(timeout=10)
            if sys.platform=='darwin':
                try: os.killpg(process.pid,signal.SIGKILL)
                except ProcessLookupError: pass
    reason=reason or (log_fault[0] if log_fault else None)
    terminal='CANCELLED' if reason=='CANCELLED' else ('SUCCEEDED' if process.returncode==0 and reason is None else 'FAILED')
    value.update(status=terminal,
                 returncode=process.returncode,reason=reason,finished_at_epoch=time.time(),peak_sampled_bytes=peak,
                 peak_memory_method='CGROUP_MEMORY_PEAK_WHILE_RUNNING' if sys.platform=='linux' else 'SAMPLED_PROCESS_GROUP_RSS',
                 elapsed_seconds=round(time.monotonic()-started,3))
    if sys.platform=='linux':
        value.update(client_wait_completed=not client_forced and process.returncode==0,terminal_candidate=terminal,stop_reason=reason)
        try:value['termination']=termination_observation(value)
        except (OSError,ValueError,subprocess.SubprocessError) as error:value['termination']={'confirmed':False,'error':str(error)[:400]}
        if stop_error:value['termination']['stop_error']=stop_error
        if not value['termination']['confirmed']:
            value.update(status='UNKNOWN',reason='TERMINATION_UNCONFIRMED');value.pop('finished_at_epoch',None)
    save(record,value)
    # An unconfirmed termination may still hold files open; keep its temporary tree.
    if value['status']=='UNKNOWN':return result(p,value,directory)
    if p.get('tmp_root') and 'write_budget' not in request:shutil.rmtree(temporary_directory(p,request['key']),ignore_errors=True)
    cleanup=maybe_maintain(p)
    value=json.loads(record.read_text())
    value['maintenance_after_run']=cleanup;save(record,value)
    return result(p,value,directory)


def cancel(p,run_key,expected):
    """A cancellation flag is written only under the original owner/run binding."""
    run_key=key(run_key)
    fields={'host_uid','policy_sha256','runner_sha256','python_sha256','input_sha256','request_sha256'}
    require(isinstance(expected,dict) and set(expected)==fields,'Exact cancellation guard required')
    for name in fields-{'host_uid'}:
        require(isinstance(expected[name],str) and re.fullmatch('[a-f0-9]{64}',expected[name]),
                'Invalid cancellation digest')
    current=identity(p)
    require(all(current.get(name)==expected[name] for name in
                ('host_uid','policy_sha256','runner_sha256','python_sha256')),'Cancellation owner changed')
    root=Path(p['root']);directory=root/'runs'/run_key
    require(root.resolve()==root and directory.resolve()==directory and not directory.is_symlink(),
            'Cancellation run path changed')
    with Lock(root/'owner.lock'):
        record=directory/'run.json'
        require(record.is_file() and not record.is_symlink() and record.stat().st_size<=MIB,
                'Cancellation record unavailable')
        old=json.loads(record.read_text())
        require(old.get('key')==run_key and all(old.get(name)==expected[name] for name in fields),
                'Cancellation execution binding changed')
        require(sha(p['_path'])==p['policy_sha256'],'Policy changed before cancellation')
        require(old['status'] in TERMINAL|{'START_INTENT','RUNNING'},'Unknown cancellation state')
        if old['status'] not in TERMINAL:
            marker=directory/'cancel'
            require(not marker.is_symlink(),'Cancellation marker changed')
            fd=os.open(marker,os.O_WRONLY|os.O_CREAT|getattr(os,'O_NOFOLLOW',0),0o600)
            os.close(fd)
        return result(p,old,directory)


def main():
    ap=argparse.ArgumentParser(description=__doc__);ap.add_argument('--config',required=True)
    ap.add_argument('action',choices=['status','stage','run','show','cancel','worker','isolated-worker','maintain','compact','repair-empty-stage','refresh-retained','recover-storage','storage-recovery-result']);ap.add_argument('--sha256');ap.add_argument('--key');ap.add_argument('--expected-bytes',type=int)
    ap.add_argument('--expected',help='Exact owner/input/request binding for cancellation')
    a=ap.parse_args()
    try:
        p=config(a.config)
        if a.action=='status': value=status(p)
        elif a.action=='refresh-retained':
            require(isinstance(a.expected,str) and len(a.expected)<=2048,'Retained refresh guard required')
            value={**identity(p),**refresh_retained(p,json.loads(a.expected))}
        elif a.action in ('recover-storage','storage-recovery-result'):
            guard = None
            if a.action == 'recover-storage':
                require(isinstance(a.expected,str) and len(a.expected)<=2048, 'Expected recovery guard')
                guard=json.loads(a.expected)
            value={**identity(p),**storage_recovery(p,a.key,guard)}
        elif a.action=='maintain': value={**identity(p),**maintenance(p)}
        elif a.action=='compact': value={**identity(p),**compact_archive(p,a.sha256)}
        elif a.action=='repair-empty-stage': value={**identity(p),**repair_empty_stage(p,a.sha256)}
        elif a.action=='stage': value=stage(p,a.sha256,sys.stdin.buffer,a.expected_bytes)
        elif a.action=='run':
            raw=sys.stdin.buffer.read(MIB+1);require(len(raw)<=MIB,'Request bound');value=run(p,json.loads(raw))
        elif a.action in ('worker','isolated-worker'):
            worker(p,Path(p['root'])/'runs'/key(a.key),isolated=a.action=='isolated-worker');return
        elif a.action=='cancel':
            require(isinstance(a.expected,str) and len(a.expected)<=2048,'Cancellation guard required')
            value=cancel(p,a.key,json.loads(a.expected))
        else:
            directory=Path(p['root'])/'runs'/key(a.key);old=json.loads((directory/'run.json').read_text())
            if old.get('status') in {'START_INTENT','RUNNING','UNKNOWN'}:old=recover_termination(p,directory)
            value=result(p,old,directory)
        print(json.dumps(value));return 0
    except Exception as error:
        print(json.dumps({'status':'REJECTED','reason':str(error)}));return 2


if __name__=='__main__': sys.exit(main())
