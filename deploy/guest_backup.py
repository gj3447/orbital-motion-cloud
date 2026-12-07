"""Read the enrolled guest's PVE lock and bind a running vzdump to that guest."""
import contextlib
import json
import os
from pathlib import Path
import re
import selectors
import shlex
import socket
import stat
import subprocess
import sys

SSH = ['ssh','-T','-o','BatchMode=yes','-o','StrictHostKeyChecking=yes','-o','ConnectTimeout=8',
       '-o','ServerAliveInterval=10','-o','ServerAliveCountMax=3']
CT307 = ('ct',307,'rootfs','local-lvm:vm-307-disk-0')


class GuestHeld(ValueError):
    def __init__(self, evidence):
        self.evidence=evidence
        super().__init__(evidence['status'])


def binding(kind, guest, slot, volume):
    if (type(guest) is not int or guest < 100 or
        not ((kind=='ct' and slot=='rootfs') or (kind=='vm' and re.fullmatch(r'(scsi|virtio|sata)[0-9]+',slot))) or
        not re.fullmatch(r'[\w.-]+:[\w./-]+',volume)):
        raise ValueError('Invalid guest disk registration')
    return {'kind':kind,'guest':guest,'slot':slot,'volume':volume}


def matched_worker(task, node, guest, kind, proc=Path('/proc')):
    # Multi-guest jobs have an empty task ID. The running worker holds the current guest's log open.
    try:
        pid, start = task['pid'], task['pstart']
        parts=task['upid'].split(':')
        if (type(pid) is not int or type(start) is not int or pid<=0 or start<=0 or len(parts)!=9
                or parts[:2]!=['UPID',node] or parts[5]!='vzdump' or task.get('type')!='vzdump'
                or task.get('node')!=node or int(parts[2],16)!=pid or int(parts[3],16)!=start):
            return False
        root=proc/str(pid)
        def same_process():
            return int((root/'stat').read_text().rsplit(')',1)[1].split()[19])==start
        log='/var/log/vzdump/'+('lxc' if kind=='ct' else 'qemu')+'-'+str(guest)+'.log'
        if not same_process():return False
        for fd in (root/'fd').iterdir():
            try:
                if os.readlink(fd)==log:return same_process()
            except FileNotFoundError:continue
    except (FileNotFoundError,ProcessLookupError,ValueError,IndexError,KeyError):
        return False
    return False


def observe(kind, guest, slot, volume):
    result=binding(kind,guest,slot,volume)
    def config():
        raw=subprocess.check_output(['pct' if kind=='ct' else 'qm','config',str(guest),'--current','1'],
                                    text=True,timeout=10)
        return dict(line.split(': ',1) for line in raw.splitlines() if ': ' in line)
    settings=config()
    if settings.get(slot,'').split(',')[0]!=volume:
        return {**result,'status':'GUEST_UNAVAILABLE','reason':'VOLUME_BINDING_CHANGED'}
    lock=settings.get('lock')
    if lock not in (None,'backup'):
        return {**result,'lock':lock,'status':'GUEST_UNAVAILABLE','reason':'OTHER_GUEST_LOCK'}
    node=socket.gethostname().split('.')[0]
    tasks=json.loads(subprocess.check_output(['pvesh','get','/nodes/'+node+'/tasks','--source','active',
                      '--typefilter','vzdump','--limit','256','--output-format','json'],text=True,timeout=12))
    for task in tasks:
        if matched_worker(task,node,guest,kind):
            evidence={**result,'lock':lock,'upid':task['upid'],
                    'status':'WAIT_FOR_BACKUP' if lock else 'GUEST_UNAVAILABLE',
                    'reason':'ACTIVE_GUEST_BACKUP' if lock else 'BACKUP_WORKER_STILL_ACTIVE'}
            if kind=='ct' and lock=='backup':
                issue=backup_staging_issue(task,guest)
                if issue:evidence['backup_issue']=issue
            return evidence
    if len(tasks)>=256:return {**result,'status':'GUEST_UNAVAILABLE','reason':'INCOMPLETE_BACKUP_TASK_LIST'}
    if lock:return {**result,'lock':lock,'status':'GUEST_UNAVAILABLE','reason':'UNCONFIRMED_BACKUP'}
    return {**result,'status':'CLEAR'}


def backup_staging_issue(task,guest):
    # Read only the current worker's guest log. Multi-guest task logs can
    # contain errors for a different guest and file paths are private.
    try:
        name='/var/log/vzdump/lxc-'+str(guest)+'.log'
        for fd in (Path('/proc')/str(task['pid'])/'fd').iterdir():
            try:
                if os.readlink(fd)!=name:continue
            except FileNotFoundError:continue
            with fd.open('rb') as stream:
                info=os.fstat(stream.fileno())
                if not stat.S_ISREG(info.st_mode) or info.st_uid!=0:return None
                return classify_staging_log(stream,info.st_size)
    except (OSError,KeyError):pass
    return None


def classify_staging_log(stream,size):
    header=stream.read(16384)
    if (b'INFO: backup mode: suspend' not in header or
            b'INFO: temporary directory is on NFS, disabling xattr and acl support' not in header):
        return None
    stream.seek(max(0,size-32768))
    errors=sum(b'ERROR: rsync: ' in line and b'] chown "' in line and
               line.endswith(b'failed: Operation not permitted (1)') for line in stream.read(32768).splitlines())
    if errors>=2:
        return {'code':'NFS_STAGING_OWNERSHIP_ERRORS','mode':'suspend','sampled_chown_errors':errors,
                'next_action':'CHECK_POSIX_STAGING_CAPACITY_AND_OWNERSHIP'}
    return None


def probe(host, kind, guest, slot, volume):
    expected=binding(kind,guest,slot,volume)
    argv=['/usr/bin/python3','-ISB','-c',Path(__file__).read_text(),kind,str(guest),slot,volume]
    try:
        evidence=json.loads(subprocess.check_output([*SSH,host,shlex.join(argv)],stderr=subprocess.PIPE,timeout=30))
        if (any(evidence[k]!=v for k,v in expected.items()) or
                evidence['status'] not in ('CLEAR','WAIT_FOR_BACKUP','GUEST_UNAVAILABLE')):
            raise ValueError('Guest readback differs')
        return evidence
    except (KeyError,ValueError,OSError,subprocess.SubprocessError) as error:
        return {**expected,'status':'GUEST_UNAVAILABLE','reason':'GUEST_OBSERVATION_FAILED','error':type(error).__name__}


def require_clear(host, *target):
    observed=probe(host,*target)
    if observed['status']!='CLEAR':raise GuestHeld(observed)


# PVE backup takes the exclusive config mutex to set its persistent guest lock.
# Hold the shared side only for the source mutation; streaming and hashing stay outside.
GUARD = r'''
use strict; use warnings;
use PVE::LXC::Config; use PVE::QemuConfig;
my ($kind,$id,$slot,$volume)=@ARGV;
my $class=$kind eq 'ct' ? 'PVE::LXC::Config' : 'PVE::QemuConfig';
$class->lock_config_shared($id,2,sub {
    my $conf=$class->load_config($id);
    die "guest locked or disk changed" if $conf->{lock} || (split /,/,($conf->{$slot}//''))[0] ne $volume;
    $SIG{ALRM}=sub { die "configuration guard expired" };
    alarm 120; $|=1; print "GUARDED\n"; scalar <STDIN>; alarm 0;
});
'''


@contextlib.contextmanager
def mutation_guard(host, kind, guest, slot, volume):
    target=(kind,guest,slot,volume)
    require_clear(host,*target)
    args=['perl','-e',GUARD,'--',kind,str(guest),slot,volume]
    with subprocess.Popen([*SSH,host,shlex.join(args)],stdin=subprocess.PIPE,stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL) as worker:
        try:
            with selectors.DefaultSelector() as poll:
                poll.register(worker.stdout,selectors.EVENT_READ)
                acquired=poll.select(14) and worker.stdout.readline()==b'GUARDED\n'
            if not acquired:
                require_clear(host,*target)
                raise GuestHeld({**binding(*target),'status':'GUEST_UNAVAILABLE','reason':'CONFIG_GUARD_UNAVAILABLE'})
            yield
            lost=worker.poll() is not None
            worker.stdin.close()
            try:lost=worker.wait(timeout=5)!=0 or lost
            except subprocess.TimeoutExpired:lost=True
            if lost:raise GuestHeld({**binding(*target),'status':'GUEST_UNAVAILABLE','reason':'CONFIG_GUARD_LOST'})
        finally:
            if not worker.stdin.closed:worker.stdin.close()
            try: worker.wait(timeout=5)
            except subprocess.TimeoutExpired:worker.kill();worker.wait()


if __name__=='__main__':
    k,n,s,v=sys.argv[1:];print(json.dumps(observe(k,int(n),s,v)))
