"""Build a bounded diagnostic bundle; do not dispatch or change the live owner."""
import argparse
import ast
import hashlib
import json
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]


def instrument(source):
    old_loop='while k.WaitForSingleObject(pi.process,100)==258:'
    new_loop='while process_running(root_wait,track_members):'
    if old_loop in source:
        source=source.replace(old_loop,'while (_diag_wait := k.WaitForSingleObject(pi.process,100))==258:',1)
        wait_name='_diag_wait'
    else:
        assert source.count(new_loop)==1,'Diagnostic wait contract changed'
        wait_name='last_root_wait'
    edits=[
        ("        cmd=ct.create_unicode_buffer(subprocess.list2cmdline(argv))",
         "        argv=list(argv)\n"
         "        if len(argv)==3 and argv[1]=='-c':\n"
         "            argv[2]='import time as _probe_time;from pathlib import Path as _ProbePath;_ProbePath(\"probe-entry\").write_text(str(_probe_time.monotonic()))\\n'+argv[2]\n"
         "        _diag_created=time.monotonic()\n"
         "        cmd=ct.create_unicode_buffer(subprocess.list2cmdline(argv))"),
        ('        track_members()\n        termination_witnesses=len(witnesses)',
         '        _diag_last_error=ct.get_last_error()\n        track_members()\n        termination_witnesses=len(witnesses)'),
        ('        checked(k.TerminateJobObject(handle,125))  # Only this job\'s remaining descendants.',
         "        _diag_code=wt.DWORD()\n"
         "        checked(k.GetExitCodeProcess(pi.process,ct.byref(_diag_code)))\n"
         "        _diag_times=[wt.FILETIME() for _ in range(4)]\n"
         "        checked(k.GetProcessTimes(pi.process,*(ct.byref(v) for v in _diag_times)))\n"
         "        _diag_cpu=sum((v.dwHighDateTime<<32)|v.dwLowDateTime for v in _diag_times[2:])/10000\n"
         "        _diag_entry=(cwd/'probe-entry')\n"
         "        try:_diag_entry_delay=float(_diag_entry.read_text())-_diag_created\n"
         "        except (OSError,ValueError):_diag_entry_delay=None\n"
         "        _diag={'root_wait':_diag_wait,'wait_last_error':_diag_last_error,\n"
         "               'pre_stop_exit_code':_diag_code.value,'stop_reason':reason,\n"
         "               'before_stop_seconds':round(time.monotonic()-started,3),\n"
         "               'root_pid':pi.pid,'stdout_bytes_before_stop':(cwd/'stdout').stat().st_size,\n"
         "               'process_cpu_ms':_diag_cpu,'entry_reached':_diag_entry_delay is not None,\n"
         "               'creation_to_user_code_seconds':_diag_entry_delay}\n"
         "        if reason=='TIMEOUT':\n"
         "            _script='$probeProcess=Get-Process -Id '+str(pi.pid)+'; [pscustomobject]@{Pid=$probeProcess.Id;Priority=$probeProcess.PriorityClass.ToString();CPU=$probeProcess.CPU;Threads=@($probeProcess.Threads | ForEach-Object { $why=\"-\";if($_.ThreadState -eq \"Wait\"){try{$why=$_.WaitReason.ToString()}catch{$why=\"Unavailable\"}};[pscustomobject]@{Id=$_.Id;State=$_.ThreadState.ToString();WaitReason=$why;CPUms=$_.TotalProcessorTime.TotalMilliseconds}})} | ConvertTo-Json -Compress -Depth 4'\n"
         "            try:\n"
         "                _thread_probe=subprocess.run(['powershell.exe','-NoProfile','-NonInteractive','-Command',_script],capture_output=True,text=True,timeout=5,creationflags=0x08000000)\n"
         "                _diag['thread_snapshot']=_thread_probe.stdout[-4096:];_diag['thread_probe_error']=_thread_probe.stderr[-512:]\n"
         "            except Exception as _error:_diag['thread_probe_error']=str(_error)\n"
         "        checked(k.TerminateJobObject(handle,125))  # Only this job's remaining descendants."),
        ("'termination_witness_scope':'ROOT_AND_OBSERVED_JOB_MEMBERS'}",
         "'termination_witness_scope':'ROOT_AND_OBSERVED_JOB_MEMBERS','diagnostic':_diag}")]
    for old,new in edits:
        assert source.count(old)==1,'Diagnostic source binding changed: '+old
        source=source.replace(old,new,1)
    source=source.replace("'root_wait':_diag_wait,","'root_wait':"+wait_name+",")
    ast.parse(source)
    return source


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--scenario',choices=['basic','mixed','suite','compare'],default='basic')
    args=parser.parse_args()
    raw=(ROOT/'scripts/windows_job.py').read_bytes()
    observed=instrument(raw.decode())
    test='''import hashlib,json,sys,tempfile,time,unittest
from pathlib import Path
import observed_owner as owner
class Observation(unittest.TestCase):
 def test_exit_status_before_and_after_cleanup(self):
  rows=[]
  for i,expected in enumerate((0,7,0,0)):
   with tempfile.TemporaryDirectory(dir=Path.cwd()) as folder:
    root=Path(folder);(root/'input').write_bytes(b'')
    before=owner.resources();start=time.monotonic()
    code='import sys;print("probe-'+str(i)+'",flush=True);sys.exit('+str(expected)+')'
    try:
     result=owner.job([sys.executable,'-c',code],root,128*owner.MIB,2500,30,65536,4*owner.MIB)
     row={'case':i,'expected':expected,'result':result,'stdout':(root/'stdout').read_text(),
          'stderr':(root/'stderr').read_text(),'before':before,'wall_seconds':time.monotonic()-start}
    except Exception as error:row={'case':i,'expected':expected,'error':str(error),'before':before}
    rows.append(row);print('LIFECYCLE_PROBE '+json.dumps(row),flush=True)
  self.assertTrue(all(r.get('result',{}).get('returncode')==r['expected'] and r.get('result',{}).get('reason') is None for r in rows),rows)
'''
    if args.scenario=='mixed':
        test=test.replace("for i,expected in enumerate((0,7,0,0)):","for i,expected in enumerate((0,0,0,0)):")
        original="    code='import sys;print(\"probe-'+str(i)+'\",flush=True);sys.exit('+str(expected)+')'"
        replacement="""    codes=[
     'try:\\n a=bytearray(512*1024**2)\\nexcept MemoryError:\\n print("bounded")\\nelse:\\n raise SystemExit(9)',
     'import subprocess,sys,time\\np=subprocess.Popen([sys.executable,"-c","import time;time.sleep(90)"])\\nprint(p.pid,flush=True)\\ntime.sleep(1)',
     'print("native-worker-ok")',
     'from pathlib import Path\\nimport time\\np=Path("changing");p.mkdir();end=time.monotonic()+1.5\\nwhile time.monotonic()<end:\\n for i in range(32):\\n  x=p/(str(i)+".tmp");x.write_bytes(b"x"*256);x.unlink()\\nprint("churn-ok")']
    code=codes[i]"""
        assert original in test;test=test.replace(original,replacement)
    ast.parse(test)
    files={'observed_owner.py':observed,'test_probe.py':test}
    if args.scenario=='compare':
        files['test_probe.py']='''import json,sys,tempfile,time,unittest,subprocess
from pathlib import Path
import observed_owner as owner
class Observation(unittest.TestCase):
 def test_direct_and_nested_startup(self):
  rows=[]
  for mode in ('direct','nested-25','nested-50','direct','nested-25','nested-50'):
   with tempfile.TemporaryDirectory(dir=Path.cwd()) as folder:
    root=Path(folder);(root/'input').write_bytes(b'');start=time.monotonic()
    argv=[sys.executable,'-c','print("startup-control",flush=True)']
    try:
     if mode=='direct':
      p=subprocess.run(argv,cwd=root,capture_output=True,text=True,timeout=30,creationflags=0x08000000)
      result={'returncode':p.returncode,'reason':None,'stdout':p.stdout}
     else:result=owner.job(argv,root,128*owner.MIB,2500 if mode=='nested-25' else 5000,30,65536,4*owner.MIB)
     row={'mode':mode,'seconds':time.monotonic()-start,'result':result}
    except Exception as error:row={'mode':mode,'seconds':time.monotonic()-start,'error':str(error)}
    rows.append(row);print('STARTUP_COMPARE '+json.dumps(row),flush=True)
  self.assertTrue(all(r.get('result',{}).get('returncode')==0 and r.get('result',{}).get('reason') is None for r in rows),rows)
'''
    if args.scenario=='suite':
        files['original_tests.py']=(ROOT/'tests/test_windows_job.py').read_text().replace(
            'from scripts import windows_job as w','import observed_owner as w')
        files['test_probe.py']='''import json,unittest
import observed_owner,original_tests
class Observation(unittest.TestCase):
 def test_original_native_suite_with_exit_diagnostics(self):
  real=observed_owner.job
  def logged(*a,**kw):
   try:r=real(*a,**kw)
   except Exception as error:
    print('LIFECYCLE_ERROR '+str(error),flush=True);raise
   print('LIFECYCLE_PROBE '+json.dumps({'argv':a[0],'result':r}),flush=True)
   return r
  observed_owner.job=logged
  result=unittest.TextTestRunner(verbosity=2).run(unittest.defaultTestLoader.loadTestsFromModule(original_tests))
  self.assertTrue(result.wasSuccessful())
'''
    value={'schema':'omc-python-test-bundle/1','files':files,
           'tests':['test_probe.Observation']}
    data=json.dumps(value).encode();assert len(data)<=1024**2
    out=ROOT/('.local/recovery-investigation/windows-lifecycle-'+args.scenario+'.json');out.parent.mkdir(parents=True,exist_ok=True)
    out.write_bytes(data)
    print(json.dumps({'path':str(out),'bytes':len(data),'production_source_sha256':hashlib.sha256(raw).hexdigest(),
                      'probe_source_sha256':hashlib.sha256(observed.encode()).hexdigest(),'execution':False}))


if __name__=='__main__':main()
