#!/usr/bin/python3 -I
"""Installed root entry: a fixed sandbox launcher, not a root shell API."""
import base64
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import resource
import selectors
import signal
import subprocess
import sys
import threading
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
from dw_protocol import CONFIG, call, canonical, require, sealed, cgroup
from dw_seccomp import namespace_filter


def execution_lock(fn):
    def invoke(*args, **kwargs):
        require(os.geteuid()==0,'Installed root entry required')
        fd=os.open('/etc/omc/dw-authority.deploy.lock',os.O_RDWR|os.O_CREAT|os.O_NOFOLLOW,0o600)
        try:
            require(os.fstat(fd).st_uid==0 and os.fstat(fd).st_mode&0o077==0,'Deployment lock ownership')
            fcntl.flock(fd,fcntl.LOCK_SH|fcntl.LOCK_NB)
            return fn(*args,**kwargs)
        finally:os.close(fd)
    return invoke


def proc_start(pid):
    return Path('/proc/'+str(pid)+'/stat').read_text().rsplit(')', 1)[1].split()[19]


def managed_scope():
    group = cgroup()
    require(re.search(r'/omc-managed-[a-f0-9]{32}\.scope$', group), 'Run through proxmox-scratch; no unmanaged fallback')
    base = Path('/sys/fs/cgroup')/group.lstrip('/')
    memory = (base/'memory.max').read_text().strip()
    require(memory.isdigit() and 128*1024**2 <= int(memory) <= 512*1024**2
            and (base/'memory.swap.max').read_text().strip() == '0'
            and int((base/'pids.max').read_text()) <= 512, 'Managed kernel budget missing or exceeds private profile')
    return group


def limits():
    # Applied before setpriv; the fixed worker uid then has no way to raise them.
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    resource.setrlimit(resource.RLIMIT_FSIZE, (16*1024**2, 16*1024**2))
    resource.setrlimit(resource.RLIMIT_NOFILE, (64, 64))
    resource.setrlimit(resource.RLIMIT_NPROC, (32, 32))


def sandbox_command(config, job, data_fd, code_fd, grant_fd, seccomp_fd):
    actor = config['workers'][job['spec']['slot']]
    runtime = str(Path(__file__).resolve().parent)
    return ['/usr/bin/setpriv', '--reuid='+str(actor['uid']), '--regid='+str(actor['gid']),
            '--clear-groups', '--no-new-privs', '--', '/usr/bin/bwrap',
            '--unshare-all', '--unshare-user', '--seccomp', str(seccomp_fd), '--die-with-parent', '--new-session', '--cap-drop', 'ALL',
            '--clearenv', '--setenv', 'PATH', '/usr/bin:/bin', '--setenv', 'LANG', 'C.UTF-8',
            '--ro-bind', '/usr', '/usr', '--ro-bind', '/lib', '/lib', '--ro-bind', '/lib64', '/lib64',
            '--symlink', 'usr/bin', '/bin', '--symlink', 'usr/sbin', '/sbin',
            '--proc', '/proc', '--dev', '/dev', '--size', str(16*1024**2), '--tmpfs', '/tmp',
            '--dir', '/runtime', '--ro-bind', runtime+'/dw_worker.py', '/runtime/dw_worker.py',
            '--ro-bind', runtime+'/dw_protocol.py', '/runtime/dw_protocol.py',
            '--ro-bind', config['socket'], '/authority.sock',
            '--ro-bind-data', str(data_fd), '/input', '--ro-bind-data', str(code_fd), '/program.py',
            '--ro-bind-data', str(grant_fd), '/grant.json', '--chdir', '/tmp',
            '--', '/usr/bin/python3', '-I', '/runtime/dw_worker.py']


def terminate(proc):
    if proc.poll() is None:
        os.killpg(proc.pid, signal.SIGTERM)
        try: proc.wait(timeout=2)
        except subprocess.TimeoutExpired: os.killpg(proc.pid, signal.SIGKILL); proc.wait(timeout=2)


def worker_processes(group, uid):
    path = Path('/sys/fs/cgroup')/group.lstrip('/')/'cgroup.procs'
    pids = [int(x) for x in path.read_text().split()]
    require(os.getpid() in pids, 'Scope readback does not contain launcher')
    found = []
    for pid in pids:
        try:
            lines = Path('/proc/'+str(pid)+'/status').read_text().splitlines()
            actual = next(line for line in lines if line.startswith('Uid:')).split()[1:]
            if str(uid) in actual: found.append(pid)
        except FileNotFoundError: pass
    return found


@execution_lock
def run(key):
    require(os.geteuid() == 0 and re.fullmatch('[a-z0-9][a-z0-9-]{0,47}', key), 'Installed root launcher and valid job required')
    policy = Path(CONFIG)
    require(policy.stat().st_uid == 0 and policy.stat().st_mode & 0o022 == 0 and not policy.is_symlink(), 'Root-owned policy required')
    config = json.loads(policy.read_bytes())
    binary=Path('/usr/bin/bwrap')
    require(binary.stat().st_uid==0 and binary.stat().st_mode&0o022==0 and not binary.is_symlink()
            and hashlib.sha256(binary.read_bytes()).hexdigest()==config['bwrap_sha256'],'Installed sandbox binary changed')
    require(os.environ.get('SUDO_UID', '0') in ('0', str(config['admin_uid'])), 'Controller principal mismatch')
    group = managed_scope()
    job, fds = call({'op': 'claim', 'id': key, 'cgroup': group, 'launcher_pid': os.getpid(), 'launcher_start': proc_start(os.getpid())})
    require(len(fds) == 2, 'Sealed input/program missing')
    grant_fd = sealed(canonical(job), 'omc-dw-grant'); seccomp_fd=sealed(namespace_filter(),'omc-dw-seccomp')
    proc = None; cancelled = threading.Event(); finished = threading.Event()
    watch_error = []
    namespace = {}
    def watch():
        revision = job['revision']
        while not finished.is_set():
            try:
                current, extra = call({'op': 'watch', 'id': key, 'revision': revision})
                for fd in extra: os.close(fd)
                revision = current['revision']
                if current['revoked'] or time.time() >= current['expires_at']: cancelled.set(); return
                if current.get('authorized_pid') and not current['start_permitted']:
                    peer_pid = current['authorized_pid']
                    require(proc_start(peer_pid) == current['authorized_start'], 'Worker PID reused')
                    values = Path('/proc/'+str(peer_pid)+'/status').read_text().splitlines()
                    ids = next(x for x in values if x.startswith('Uid:')).split()[1:]
                    require(ids == [str(job['worker_uid'])]*4, 'Actual host UID is not the isolated worker')
                    attrs=dict(x.split(':',1) for x in values if ':' in x)
                    require(attrs['NoNewPrivs'].strip()=='1' and attrs['Seccomp'].strip()=='2'
                            and int(attrs['CapEff'].strip(),16)==0,'Kernel privilege/filter state missing')
                    observed = {'host_worker_uid': job['worker_uid'], 'owner_uid': config['admin_uid'],
                                'peer_pid': peer_pid, 'peer_start': current['authorized_start'],
                                'worker_namespaces': {k: os.readlink('/proc/'+str(peer_pid)+'/ns/'+k) for k in ('mnt','net','pid','user')},
                                'controller_namespaces': {k: os.readlink('/proc/self/ns/'+k) for k in ('mnt','net','pid','user')},
                                'seccomp_sha256':hashlib.sha256(namespace_filter()).hexdigest(), 'no_new_privileges':True}
                    require(proc_start(peer_pid) == current['authorized_start'], 'Worker changed during observation')
                    namespace.update(observed)
                    response, extra = call({'op': 'admit', 'id': key, 'isolation': observed})
                    for fd in extra: os.close(fd)
            except (ValueError, OSError) as e:
                watch_error.append(type(e).__name__); cancelled.set(); return
    output = [bytearray(), bytearray()]
    try:
        proc = subprocess.Popen(sandbox_command(config, job, fds[0], fds[1], grant_fd, seccomp_fd),
            cwd='/', env={'PATH': '/usr/bin:/bin', 'LANG': 'C.UTF-8'}, stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, pass_fds=(*fds, grant_fd, seccomp_fd),
            start_new_session=True, preexec_fn=limits)
        monitor = threading.Thread(target=watch, daemon=True); monitor.start()
        with selectors.DefaultSelector() as selector:
            selector.register(proc.stdout, selectors.EVENT_READ, 0); selector.register(proc.stderr, selectors.EVENT_READ, 1)
            while selector.get_map():
                if cancelled.is_set() or time.time() >= job['expires_at']:
                    cancelled.set(); terminate(proc)
                for event, _ in selector.select(timeout=.1):
                    part = os.read(event.fileobj.fileno(), 65536)
                    if not part: selector.unregister(event.fileobj); continue
                    if sum(map(len, output))+len(part) > 65536:
                        cancelled.set(); terminate(proc); continue
                    output[event.data].extend(part)
        returncode = proc.wait(timeout=3)
        require(proc.poll() is not None, 'Sandbox termination unconfirmed')
        remaining = worker_processes(group, job['worker_uid'])
        require(not remaining, 'Worker processes remain in managed scope')
        result = {'returncode': returncode, 'stdout': base64.b64encode(output[0]).decode(),
                  'stderr': base64.b64encode(output[1]).decode(), 'cancelled': cancelled.is_set(),
                  'namespace': namespace, 'processes_remaining': 0}
        response, extra = call({'op': 'complete', 'id': key, 'result': result})
        for fd in extra: os.close(fd)
        return response
    finally:
        finished.set()
        if proc is not None:
            terminate(proc)
            proc.stdout.close(); proc.stderr.close()
        for fd in (*fds, grant_fd, seccomp_fd): os.close(fd)


def recover(key):
    require(os.geteuid() == 0, 'Installed root recovery required')
    job, fds = call({'op':'show','id':key})
    for fd in fds: os.close(fd)
    if job['state'] in ('SUCCEEDED','FAILED','CANCELLED','EXPIRED'): return job
    if job['state'] == 'PREPARED':
        value, fds = call({'op':'revoke','id':key})
        for fd in fds: os.close(fd)
        return value
    try: require(proc_start(job['launcher_pid']) != job['launcher_start'], 'Original launcher remains active')
    except FileNotFoundError: pass
    group = job['cgroup']; require(re.search(r'/omc-managed-[a-f0-9]{32}\.scope$',group), 'Stored scope identity')
    path = Path('/sys/fs/cgroup')/group.lstrip('/')
    if path.exists():
        for value in (path/'cgroup.procs').read_text().split():
            try:
                status=Path('/proc/'+value+'/status').read_text().splitlines()
                ids=next(x for x in status if x.startswith('Uid:')).split()[1:]
                require(str(job['worker_uid']) not in ids, 'Worker still present; keep reservation unknown')
            except FileNotFoundError: pass
    else:
        require(path.parent.is_dir() and path.name not in os.listdir(path.parent), 'Scope removal not observable')
    value, fds = call({'op':'recover','id':key,'launcher_start':job['launcher_start'],'processes_remaining':0})
    for fd in fds: os.close(fd)
    return value


if __name__ == '__main__':
    try:
        require(len(sys.argv) in (2,3), 'Usage: installed launcher [recover] JOB_ID')
        if len(sys.argv)==3:
            require(sys.argv[1]=='recover','Unknown root operation'); value=recover(sys.argv[2])
        else: value=run(sys.argv[1])
        print(json.dumps(value, ensure_ascii=False))
    except (ValueError, OSError, subprocess.SubprocessError) as e:
        print('DW launcher: '+str(e)[:400], file=sys.stderr); raise SystemExit(1)
