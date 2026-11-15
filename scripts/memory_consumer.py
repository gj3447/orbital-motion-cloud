"""One bounded consumer retry inside the same native storage allocation.

The parent survives a consumer process crash, verifies the unchanged lease and
OOM counters, then reuses only the artifact adapter's verified checkpoints.
This never creates a new reservation, increases RAM, or retries disk-full,
integrity errors, explicit SIGTERM, unknown exit codes, or kernel OOM.
"""
import errno
import json
import os
from pathlib import Path
import signal
import time

from . import memory_artifact as artifact,memory_tier as tier

RETRY_ERRNOS={errno.EIO,errno.ESTALE,errno.ETIMEDOUT,errno.ENOTCONN}
LIMIT=65536


def kernel():
    own=Path('/proc/self/cgroup').read_text().strip().removeprefix('0::')
    root=Path('/sys/fs/cgroup')/own.lstrip('/')
    events=dict(line.split() for line in (root/'memory.events').read_text().splitlines())
    return {'cgroup':own,'inode':root.stat().st_ino,'memory_max':(root/'memory.max').read_text().strip(),
            'swap_max':(root/'memory.swap.max').read_text().strip(),
            'oom':int(events['oom']),'oom_kill':int(events['oom_kill'])}


def guarded_run(operation,guard,record):
    """Fixed callable, at most two child processes; record before each fork."""
    before=guard();attempts=[];started=time.monotonic()
    for number in (1,2):
        tier.require(guard()==before,'Native allocation/limits/OOM identity changed before consumer')
        row={'number':number,'status':'START_INTENT'};attempts.append(row);record(attempts)
        reader,writer=os.pipe();pid=os.fork()
        if pid==0:
            os.close(reader)
            try:
                try:message={'status':'SUCCEEDED','result':operation(number)};code=0
                except OSError as error:
                    code=75 if error.errno in RETRY_ERRNOS else 1
                    message={'status':'TRANSIENT_IO' if code==75 else 'FAILED','errno':error.errno,'reason':str(error)[:500]}
                except Exception as error:
                    code=1;message={'status':'FAILED','reason':str(error)[:500]}
                raw=artifact.canonical(message)
                if len(raw)>LIMIT:raw=b'{"status":"FAILED","reason":"Consumer result bound"}';code=1
                with os.fdopen(writer,'wb') as stream:stream.write(raw);stream.flush()
            except BaseException:os._exit(1)
            os._exit(code)
        os.close(writer);row['pid']=pid
        try:
            with os.fdopen(reader,'rb') as stream:raw=stream.read(LIMIT+1)
        except BaseException:
            os.kill(pid,signal.SIGTERM);os.waitpid(pid,0);raise
        _,status=os.waitpid(pid,0);code=os.waitstatus_to_exitcode(status)
        tier.require(len(raw)<=LIMIT,'Consumer result bound')
        message=json.loads(raw) if raw else {}
        after=guard();row.update(status=message.get('status','PROCESS_EXIT'),exit_code=code,
                                reason=message.get('reason'),errno=message.get('errno'))
        if after!=before:
            row['status']='NATIVE_GUARD_CHANGED';record(attempts)
            raise ValueError('Native allocation/limits/OOM identity changed; no automatic retry')
        record(attempts)
        if code==0 and message.get('status')=='SUCCEEDED':
            elapsed=time.monotonic()-started;result=message['result']
            result['payload_elapsed_seconds']=result.get('elapsed_seconds')
            result['elapsed_seconds']=elapsed
            result['consumer_recovery']={'attempts':attempts,'same_native_allocation':True,
                'elapsed_seconds':elapsed,'max_attempts':2}
            return result
        retry=(code==75 and message.get('status')=='TRANSIENT_IO' and message.get('errno') in RETRY_ERRNOS or
               code in (-signal.SIGKILL,-signal.SIGSEGV) and not raw)
        if number==2 or not retry:raise RuntimeError('Consumer failed; attempts='+json.dumps(attempts,separators=(',',':')))
    raise AssertionError('Unreachable consumer retry state')


def consume_installed(install,tool,index=0,*,ram_bytes,block_bytes,expected_ram_bytes):
    store,artifacts,lease=tier.managed_store();initial_kernel=kernel()
    tier.require(initial_kernel['memory_max']==str(expected_ram_bytes) and initial_kernel['swap_max']=='0' and
                 initial_kernel['oom']==0 and initial_kernel['oom_kill']==0,'Consumer native RAM/OOM guard unavailable')
    def guard():
        current_store,current_artifacts,current=tier.managed_store()
        tier.require(current_store==store and current_artifacts==artifacts,'Native storage namespace changed')
        return {'lease':{k:current[k] for k in ('id','pid','start_ticks','boot_id','project','budget_bytes')},'kernel':kernel()}
    record_path=artifacts/'memory-consumer-attempts.json'
    tier.require(not record_path.exists(),'Consumer attempts already exist; reconcile the original native run')
    def record(attempts):
        tier.atomic(record_path,artifact.canonical({'schema':'omc-memory-consumer-attempts/1','native_id':lease['id'],
            'max_attempts':2,'attempts':attempts}))
    def operation(number):
        return artifact.consume_installed(install,tool,index,ram_bytes=ram_bytes,block_bytes=block_bytes,
                                           expected_ram_bytes=expected_ram_bytes,store=store)
    result=guarded_run(operation,guard,record)
    tier.atomic(artifacts/'memory-artifact-result.json',artifact.canonical(result)+b'\n')
    return result
