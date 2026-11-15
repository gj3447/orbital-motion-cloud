#!/usr/bin/env python3
"""Bounded live tests: small OOM canaries and one <=640MiB adoption canary.

Uses the installed managed runner. Each workload gets its own cgroup; admission
refusal is a failed test, never a reason to run outside the runner.
"""
import json
from pathlib import Path
import subprocess
import sys
import uuid


def managed(label, code, ram=256 * 1024**2):
    result = subprocess.run(['proxmox-scratch', 'run', label, '--timeout', '60',
                             '--max-bytes', '1048576', '--ram-bytes', str(ram),
                             '--', sys.executable, '-B', '-c', code],
                            capture_output=True, text=True, timeout=120)
    receipts = []
    for line in result.stderr.splitlines():
        try: value = json.loads(line)
        except ValueError: continue
        if value.get('schema') == 'storage-job-receipt/v1': receipts.append(value)
    if not receipts:
        raise RuntimeError('Managed admission/execution failed: ' + result.stderr[-1000:])
    receipt = receipts[-1]
    assert receipt['ram_limit_bytes'] == ram and receipt['swap_limit_bytes'] == 0
    return result, receipt


def main():
    before = Path('/proc/self/cgroup').read_text()
    result, receipt = managed('omc-ram-overrun-canary',
        'import sys; print("CANARY_STARTED", flush=True); x=bytearray(256*1024**2)', 128*1024**2)
    assert 'CANARY_STARTED' in result.stdout and result.returncode != 0
    assert receipt['reason'] == 'command completed', receipt
    print(json.dumps({'test':'managed-overrun','status':'PASS','exit':result.returncode,
                      'job_id':receipt['id'],'scope':receipt['scope_unit']}), flush=True)
    unit = 'orca-daemon-' + str(uuid.uuid4()) + '.scope'
    parent = '''import subprocess,sys,json
from pathlib import Path
c=Path('/sys/fs/cgroup')/Path('/proc/self/cgroup').read_text().strip().split('::',1)[1].lstrip('/')
child=subprocess.run([sys.executable,'-c','x=bytearray(192*1024**2)'])
events=dict(line.split() for line in (c/'memory.events').read_text().splitlines())
assert child.returncode==-9 and int(events['oom_kill'])>=1,(child.returncode,events)
print('SIBLING_SURVIVED',json.dumps(events),flush=True)
'''
    command = ['systemd-run','--user','--scope','--quiet','--unit='+unit,
               '--description=OMC isolated OOM sibling canary',
               '--property=MemoryMax=96M','--property=MemorySwapMax=0',
               '--property=RuntimeMaxSec=20','--',sys.executable,'-B','-c',parent]
    wrapper = 'import subprocess,sys; sys.exit(subprocess.run(' + repr(command) + ').returncode)'
    result, receipt = managed('omc-session-survival-canary',wrapper)
    assert result.returncode == 0 and 'SIBLING_SURVIVED' in result.stdout,(result.stdout,result.stderr)
    assert Path('/proc/self/cgroup').read_text() == before
    print(json.dumps({'test':'oom-sibling-survival','status':'PASS','job_id':receipt['id'],
                      'canary_scope':unit,'result':result.stdout.strip()}), flush=True)
    # Synthetic process names exercise the installed agent-tree selector without
    # starting another agent or writing into any real terminal/session.
    agent = '''import ctypes,subprocess,sys,time,json
from pathlib import Path
assert ctypes.CDLL(None).prctl(15,b'codex',0,0,0)==0
child=subprocess.Popen([sys.executable,'-c','import time; x=bytearray(600*1024**2); time.sleep(20)'])
try:
 deadline=time.monotonic()+12
 while time.monotonic()<deadline:
  path=Path('/proc')/str(child.pid)/'cgroup'
  cg=path.read_text().strip().split('::',1)[1]
  if '/omc-jobcap-' in cg:
   root=Path('/sys/fs/cgroup')/cg.lstrip('/')
   maximum=(root/'memory.max').read_text().strip()
   assert maximum==str(8*1024**3)
   assert (root/'memory.swap.max').read_text().strip()=='0'
   print('JOB_ADOPTED',json.dumps({'cgroup':cg,'memory_max':maximum}),flush=True)
   break
  time.sleep(.25)
 else: raise RuntimeError('Installed watcher did not adopt synthetic job')
finally:
 child.terminate();child.wait(timeout=5)
'''
    unit='orca-daemon-'+str(uuid.uuid4())+'.scope'
    command=['systemd-run','--user','--scope','--quiet','--unit='+unit,
             '--description=OMC synthetic agent job adoption canary',
             '--property=MemoryMax=768M','--property=MemorySwapMax=0',
             '--property=RuntimeMaxSec=25','--',sys.executable,'-B','-c',agent]
    wrapper='import subprocess,sys; sys.exit(subprocess.run('+repr(command)+').returncode)'
    result,receipt=managed('omc-job-adoption-canary',wrapper,1024**3)
    assert result.returncode==0 and 'JOB_ADOPTED' in result.stdout,(result.stdout,result.stderr)
    print(json.dumps({'test':'unmanaged-job-adoption','status':'PASS','job_id':receipt['id'],
                      'result':result.stdout.strip()}),flush=True)


if __name__ == '__main__': main()
