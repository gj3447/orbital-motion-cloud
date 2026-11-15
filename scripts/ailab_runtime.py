"""Distinguish retained content from fresh automation and observe native admission."""
import datetime as dt
import os
from pathlib import Path
import signal
import subprocess
import sys
import time
import uuid

from scripts.ailab_import import atomic, now, read

# Six-hour refresh + one-hour admission + two-hour execution + timer jitter.
MAX_SUCCESS_AGE = 6*3600 + 3600 + 7200 + 16*60
SUCCESS_STATES = {'COLLECTION_READY', 'COMPLETED_WITH_VISIBLE_GAPS'}


def epoch(value):
    try:
        parsed=dt.datetime.fromisoformat(value)
        return parsed.timestamp() if parsed.tzinfo else None
    except (TypeError, ValueError, OverflowError):
        return None


def process_identity(pid):
    try:
        fields=Path(f'/proc/{int(pid)}/stat').read_text().rsplit(')',1)[1].split()
        if fields[0]=='Z':return None
        return {'pid':int(pid),'start_ticks':fields[19],
                'boot_id':Path('/proc/sys/kernel/random/boot_id').read_text().strip()}
    except (OSError,ValueError,IndexError):return None


def control_state(config):
    path=config.get('automation_control')
    return read(path,{}) if path else {}


def failure_count(admission):
    count=admission.get('consecutive_failures',0)
    identity=admission.get('process')
    if admission.get('status') in ('WAITING','RUNNING') and (not identity or process_identity(identity['pid'])!=identity):
        count+=1
    return count


def automation_health(config, *, cycle=None, admission=None, at=None):
    at=time.time() if at is None else at
    cycle=read(Path(config['store'])/'automation.json',{}) if cycle is None else cycle
    admission=control_state(config) if admission is None else admission
    success=cycle.get('last_success_at')
    if not success and cycle.get('status') in SUCCESS_STATES:success=cycle.get('finished_at')
    finished=epoch(success);age=at-finished if finished is not None else None
    result={'healthy':False,'status':'NOT_RUN','last_success_at':success,
            'last_success_age_seconds':age,'max_success_age_seconds':MAX_SUCCESS_AGE,
            'cycle_status':cycle.get('status'),'admission_status':admission.get('status'),'admission_live':False}
    observed=epoch(admission.get('finished_at') or admission.get('started_at'))
    relevant=observed is not None and (finished is None or observed>finished)
    if relevant and admission.get('status') in ('FAILED','INTERRUPTED'):
        result.update(status='ADMISSION_FAILED' if not admission.get('admitted') else 'EXECUTION_FAILED',
                      reason=admission.get('reason'),consecutive_failures=admission.get('consecutive_failures',0))
        return result
    if admission.get('status') in ('WAITING','RUNNING'):
        identity=admission.get('process')
        if not identity or process_identity(identity['pid'])!=identity:
            result.update(status='INTERRUPTED',reason='Recorded supervisor is no longer running')
            return result
        began=epoch(admission.get('started_at'))
        if began is None or began>at:
            result.update(status='INVALID_ADMISSION_TIME');return result
        result.update(status=admission['status'],reason=admission.get('reason'),admission_live=True)
        if finished is not None and finished>=began:
            result.update(status='FINALIZING',reason='Child completed; native runner final accounting has not acknowledged success')
            return result
    if finished is None:return result
    if age<0:
        result.update(status='INVALID_SUCCESS_TIME');return result
    if age>MAX_SUCCESS_AGE:
        result.update(status='STALE',reason=result.get('reason') or 'No successful refresh within the bounded refresh window')
        return result
    if cycle.get('status')=='FAILED':
        result.update(status='EXECUTION_FAILED',reason=cycle.get('error_detail'));return result
    result.update(healthy=True,status=result['status'] if result['status'] in ('WAITING','RUNNING') else 'FRESH')
    return result


def supervise(command, config, *, resume=False):
    """Keep a tiny control receipt outside bulk so pre-admission failures survive.

    The native runner still performs every admission/resource check. This parent
    never starts acquisition directly or changes a quota, queue or reservation.
    """
    import json
    import fcntl
    path=Path(config['automation_control']);path.parent.mkdir(parents=True,exist_ok=True)
    with path.with_suffix('.lock').open('a') as mutex:
        try:fcntl.flock(mutex,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:raise ValueError('ADMISSION_SUPERVISOR_ALREADY_RUNNING')
        previous=read(path,{})
        record={'schema':'omc-ailab-admission/1','attempt_id':uuid.uuid4().hex,'started_at':now(),
                'status':'WAITING','admitted':False,'process':process_identity(os.getpid()),
                'consecutive_failures':0 if resume else failure_count(previous)}
        if config.get('admission_plan'):record['growth_budget_observation']=config['admission_plan']
        if previous.get('status') in ('FAILED','INTERRUPTED'):
            record['previous_failure']={k:previous.get(k) for k in ('attempt_id','finished_at','reason','exit_code')}
        atomic(path,record)
        proc=None;old_handler=None
        def interrupted(signum,frame):raise InterruptedError('SUPERVISOR_INTERRUPTED')
        try:
            old_handler=signal.signal(signal.SIGTERM,interrupted)
            proc=subprocess.Popen(command,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True,
                                  encoding='utf-8',errors='replace',bufsize=1)
            for line in iter(lambda:proc.stdout.readline(65536),''):
                sys.stdout.write(line);sys.stdout.flush()
                changed=False
                if line.startswith('proxmox-scratch: tier='):
                    record.update(status='RUNNING',admitted=True,reason=None);changed=True
                elif line.startswith('storage-guard: refused:'):
                    record['reason']=line.partition('refused:')[2].strip()[:400];changed=True
                else:
                    try:event=json.loads(line)
                    except (ValueError,TypeError):event={}
                    if isinstance(event,dict) and event.get('schema')=='storage-admission-wait/v1':
                        record.update(status='WAITING',reason=event.get('reason'),request_id=event.get('request_id'));changed=True
                    elif isinstance(event,dict) and event.get('schema')=='storage-job-receipt/v1':
                        record.update(native_receipt={k:event.get(k) for k in ('id','exit_code','reason','started_at','finished_at')},
                                      reason=event.get('reason'),admitted=bool(event.get('child_pid')) or record['admitted']);changed=True
                if changed:atomic(path,record)
            code=proc.wait()
            record.update(status='SUCCEEDED' if code==0 else 'FAILED',exit_code=code,finished_at=now(),
                          consecutive_failures=0 if code==0 else record['consecutive_failures']+1)
            if code and not record.get('reason'):record['reason']='NATIVE_RUNNER_EXIT_'+str(code)
            if code and record['admitted'] and record.get('reason')=='command completed':
                cycle=read(Path(config['store'])/'automation.json',{})
                if cycle.get('status')=='FAILED' and (epoch(cycle.get('finished_at')) or 0)>=(epoch(record['started_at']) or 0):
                    record['reason']=cycle.get('error_detail') or cycle.get('error') or record['reason']
            atomic(path,record)
            return code
        except (OSError,KeyboardInterrupt,InterruptedError) as exc:
            if proc is not None and proc.poll() is None:
                proc.terminate()
                try:proc.wait(timeout=20)
                except subprocess.TimeoutExpired:proc.kill();proc.wait(timeout=10)
            record.update(status='INTERRUPTED',finished_at=now(),reason=type(exc).__name__,
                          consecutive_failures=record['consecutive_failures']+1)
            atomic(path,record)
            return 130
        finally:
            if proc is not None and proc.stdout:proc.stdout.close()
            if old_handler is not None:signal.signal(signal.SIGTERM,old_handler)
