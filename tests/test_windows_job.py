import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
from types import SimpleNamespace
import stat
from contextlib import nullcontext

from scripts import windows_job as w

# These assert kernel/result correctness, not a startup-latency SLA. Under the
# native owner they run in a second, CPU-capped Job Object. A measured process
# had used only 31.25ms CPU and had not reached Python user code after 31.578s.
# Keep the separate 0.2s timeout test; do not enlarge deployed task deadlines.
NATIVE_CORRECTNESS_SECONDS = 90


class SystemDiskTests(unittest.TestCase):
    def test_system_volume_is_separate_from_work_volume(self):
        with patch.object(w,'windows_system_root',return_value='C:\\'),\
             patch.object(w.shutil,'disk_usage',return_value=SimpleNamespace(free=6*1024**2)) as usage:
            observed=w.system_disk({})
        self.assertFalse(observed['eligible']);usage.assert_called_once_with('C:\\')
        for reserve in (True,0,1024):
            with self.assertRaises(ValueError):w.system_disk({'system_disk_reserve_bytes':reserve})

    def test_low_system_disk_refuses_new_work_but_keeps_replay_readable(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);policy=root/'policy';policy.write_bytes(b'fixture')
            p={'state_root':str(root),'_path':str(policy),'policy_sha256':w.digest(b'fixture')}
            request={'key':'guarded','task':'python-version'}
            with patch.object(w,'read_request',return_value=(request,b'')),\
                 patch.object(w,'Lock',side_effect=lambda path:nullcontext()),\
                 patch.object(w,'system_disk',return_value={'eligible':False}),\
                 patch.object(w,'job') as execute:
                with self.assertRaisesRegex(ValueError,'SYSTEM_DISK_RESERVE'):w.run(p,b'')
                self.assertFalse((root/'guarded').exists());execute.assert_not_called()
                (root/'guarded').mkdir()
                (root/'guarded/run.json').write_text(json.dumps({'status':'SUCCEEDED','request_sha256':w.digest(w.encoded(request))}))
                self.assertEqual(w.run(p,b'')['status'],'SUCCEEDED');execute.assert_not_called()


class ProcessMembershipTests(unittest.TestCase):
    def test_exit_during_observation_is_not_a_timeout_candidate(self):
        states=iter([258,0]);observed=[]
        self.assertFalse(w.process_running(lambda ms:next(states),lambda:observed.append('queried')))
        self.assertEqual(observed,['queried'])

    def test_failed_wait_is_not_a_successful_exit(self):
        with self.assertRaisesRegex(ValueError,'Root process observation failed'):
            w.process_running(lambda ms:0xffffffff,lambda:None)

    def test_live_shrink_is_not_an_incomplete_buffer(self):
        self.assertEqual(w.complete_process_ids(lambda:{'ok':True,'assigned':1,'listed':2,'pids':[11,12]}),[11,12])

    def test_growth_retries_a_complete_query(self):
        rows=iter([{'ok':False,'assigned':3,'listed':2,'pids':[11,12]},
                   {'ok':True,'assigned':3,'listed':3,'pids':[11,12,13]}])
        pauses=[]
        self.assertEqual(w.complete_process_ids(lambda:next(rows),pause=pauses.append),[11,12,13])
        self.assertEqual(len(pauses),1)

    def test_incomplete_and_invalid_results_never_mean_no_processes(self):
        with self.assertRaisesRegex(ValueError,'bounded retry'):
            w.complete_process_ids(lambda:{'ok':True,'assigned':2,'listed':1,'pids':[11]},pause=lambda _:None)
        for row in ({'ok':True,'assigned':129,'listed':1,'pids':[11]},
                    {'ok':True,'assigned':2,'listed':2,'pids':[11,11]}):
            with self.assertRaises(ValueError):w.complete_process_ids(lambda:row)


class TerminationReadbackTests(unittest.TestCase):
    def clock(self):
        now=[0.0]
        return lambda:now[0],lambda seconds:now.__setitem__(0,now[0]+seconds)

    def test_delayed_parent_termination_remains_observed_past_five_seconds(self):
        clock,pause=self.clock()
        elapsed=w.termination_readback(lambda ms:0 if clock()>=6 else 258,
            lambda:0 if clock()>=6 else 1,clock=clock,pause=pause)
        self.assertGreaterEqual(elapsed,6)
        self.assertLess(elapsed,7)

    def test_parent_exit_does_not_hide_living_descendants(self):
        clock,pause=self.clock()
        elapsed=w.termination_readback(lambda ms:0,lambda:1 if clock()<2 else 0,
                                      clock=clock,pause=pause)
        self.assertGreaterEqual(elapsed,2)

    def test_unconfirmed_and_failed_observations_never_become_success(self):
        clock,pause=self.clock()
        with self.assertRaisesRegex(ValueError,'wait=258 active=1'):
            w.termination_readback(lambda ms:258,lambda:1,timeout=1,clock=clock,pause=pause)
        with self.assertRaisesRegex(ValueError,'observation failed'):
            w.termination_readback(lambda ms:0xffffffff,lambda:0)
        with self.assertRaisesRegex(ValueError,'accounting unavailable'):
            w.termination_readback(lambda ms:0,lambda:None)

class WindowsOwnerTests(unittest.TestCase):
    @unittest.skipUnless(os.name=='nt','Native Windows Job Object required')
    def test_native_parent_exit_waits_for_its_observed_child(self):
        import ctypes as ct
        from ctypes import wintypes as wt
        with tempfile.TemporaryDirectory(dir=Path.cwd()) as directory:
            root=Path(directory);(root/'input').write_bytes(b'')
            code=('import subprocess,sys,time\n'
                  'p=subprocess.Popen([sys.executable,"-c","import time;time.sleep(90)"])\n'
                  'print(p.pid,flush=True)\ntime.sleep(1)\n')
            result=w.job([sys.executable,'-c',code],root,128*w.MIB,2500,NATIVE_CORRECTNESS_SECONDS,65536,4*w.MIB)
            self.assertEqual(result['returncode'],0)
            self.assertEqual(result['termination_witness_scope'],'ROOT_AND_OBSERVED_JOB_MEMBERS')
            self.assertGreaterEqual(result['observed_processes'],2)
            self.assertGreaterEqual(result['accounted_total_processes'],2)
            k=ct.WinDLL('kernel32',use_last_error=True)
            k.OpenProcess.argtypes=[wt.DWORD,wt.BOOL,wt.DWORD];k.OpenProcess.restype=wt.HANDLE
            k.WaitForSingleObject.argtypes=[wt.HANDLE,wt.DWORD];k.WaitForSingleObject.restype=wt.DWORD
            k.CloseHandle.argtypes=[wt.HANDLE]
            handle=k.OpenProcess(0x100000,False,int((root/'stdout').read_text().strip()))
            if handle:
                try:self.assertEqual(k.WaitForSingleObject(handle,0),0)
                finally:k.CloseHandle(handle)
            else:self.assertEqual(ct.get_last_error(),87)
    def test_disk_sample_allows_a_discovered_file_to_disappear(self):
        def observed(path):
            if path.name == 'replaced.pyc':
                raise FileNotFoundError(path)
            return SimpleNamespace(st_mode=stat.S_IFREG, st_size=17)
        with patch.object(w.os, 'walk', return_value=[('root', [], ['kept', 'replaced.pyc'])]), \
                patch.object(Path, 'stat', observed):
            self.assertEqual(w.sampled_tree_bytes('root'), 17)

    def test_disk_sample_propagates_permission_and_io_failures(self):
        for error in (PermissionError('denied'), OSError('device error')):
            with self.subTest(error=type(error).__name__):
                with patch.object(w.os, 'walk', return_value=[('root', [], ['file'])]), \
                        patch.object(Path, 'stat', side_effect=error):
                    with self.assertRaises(type(error)):
                        w.sampled_tree_bytes('root')

    def test_disk_sample_handles_only_missing_directory_during_traversal(self):
        def missing(root, onerror):
            onerror(FileNotFoundError('removed directory'))
            return []
        with patch.object(w.os, 'walk', missing):
            self.assertEqual(w.sampled_tree_bytes('root'), 0)
        def denied(root, onerror):
            onerror(PermissionError('denied directory'))
            return []
        with patch.object(w.os, 'walk', denied):
            with self.assertRaises(PermissionError):
                w.sampled_tree_bytes('root')

    def test_bundle_rejects_paths_and_invalid_tests(self):
        for path in ('../outside.py', '/absolute.py', 'C:/drive.py', 'a\\path.py', 'x.txt'):
            with self.assertRaises(ValueError):
                w.bundle_files(json.dumps({'schema':'omc-python-test-bundle/1','files':{path:'pass'},'tests':['test_a']}))
        with self.assertRaises(ValueError):
            w.bundle_files(json.dumps({'schema':'omc-python-test-bundle/1','files':{'a.py':'pass'},'tests':['a;bad']}))

    @unittest.skipUnless(os.name=='nt','Native Windows Job Object required')
    def test_native_process_starts_inside_limits_and_returns(self):
        with tempfile.TemporaryDirectory(dir=Path.cwd()) as directory:
            root=Path(directory); (root/'input').write_bytes(b'')
            result=w.job([sys.executable,'-c','print("native-worker-ok")'],root,128*w.MIB,2500,NATIVE_CORRECTNESS_SECONDS,65536,4*w.MIB)
            self.assertEqual(result['returncode'],0,result); self.assertIsNone(result['reason'],result)
            self.assertEqual(result['active_processes_after'],0)
            self.assertEqual(result['memory_limit_bytes'],128*w.MIB)
            self.assertEqual(result['cpu_rate'],2500)
            self.assertEqual((root/'stdout').read_text().strip(),'native-worker-ok')

    @unittest.skipUnless(os.name=='nt','Native Windows Job Object required')
    def test_native_timeout_ends_process_tree(self):
        with tempfile.TemporaryDirectory(dir=Path.cwd()) as directory:
            root=Path(directory); (root/'input').write_bytes(b'')
            result=w.job([sys.executable,'-c','import time; time.sleep(30)'],root,128*w.MIB,2500,.2,65536,4*w.MIB)
            self.assertEqual(result['reason'],'TIMEOUT'); self.assertEqual(result['active_processes_after'],0)

    @unittest.skipUnless(os.name=='nt','Native Windows Job Object required')
    def test_native_memory_denies_large_allocation(self):
        with tempfile.TemporaryDirectory(dir=Path.cwd()) as directory:
            root=Path(directory); (root/'input').write_bytes(b'')
            code='try:\n a=bytearray(512*1024**2)\nexcept MemoryError:\n print("bounded")\nelse:\n raise SystemExit(9)'
            result=w.job([sys.executable,'-c',code],root,128*w.MIB,2500,NATIVE_CORRECTNESS_SECONDS,65536,4*w.MIB)
            self.assertEqual(result['returncode'],0)
            self.assertEqual((root/'stdout').read_text().strip(),'bounded')
            self.assertEqual(result['active_processes_after'],0)

    @unittest.skipUnless(os.name=='nt','Native Windows Job Object required')
    def test_native_cancel_marker_only_ends_this_job(self):
        with tempfile.TemporaryDirectory(dir=Path.cwd()) as directory:
            root=Path(directory); (root/'input').write_bytes(b''); (root/'cancel').touch()
            result=w.job([sys.executable,'-c','import time; time.sleep(30)'],root,128*w.MIB,2500,10,65536,4*w.MIB)
            self.assertEqual(result['reason'],'CANCELLED'); self.assertEqual(result['active_processes_after'],0)

    @unittest.skipUnless(os.name=='nt','Native Windows Job Object required')
    def test_native_temporary_file_churn_does_not_abort_job(self):
        with tempfile.TemporaryDirectory(dir=Path.cwd()) as directory:
            root=Path(directory); (root/'input').write_bytes(b'')
            code=('from pathlib import Path\nimport time\n'
                  'p=Path("changing");p.mkdir()\nend=time.monotonic()+1.5\n'
                  'while time.monotonic()<end:\n'
                  ' for i in range(32):\n'
                  '  x=p/(str(i)+".pyc.tmp");x.write_bytes(b"x"*256);x.unlink()\n'
                  'print("churn-ok")')
            result=w.job([sys.executable,'-c',code],root,128*w.MIB,2500,NATIVE_CORRECTNESS_SECONDS,65536,4*w.MIB)
            self.assertEqual(result['returncode'],0); self.assertIsNone(result['reason'])
            self.assertEqual(result['active_processes_after'],0)
            self.assertEqual((root/'stdout').read_text().strip(),'churn-ok')


if __name__=='__main__': unittest.main()
