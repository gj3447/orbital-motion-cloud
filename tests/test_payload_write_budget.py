import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

from scripts import bounded_tmp, cluster_job, program_launch as launch
from tests.test_program_launch import catalog, probe


CHILD = r"""
import errno, json, os, pathlib, sys, tempfile
root = pathlib.Path(tempfile.gettempdir())
fs = os.statvfs(root)
assert root == pathlib.Path('/tmp') and fs.f_files == 24
assert os.statvfs(sys.argv[1]).f_flag & os.ST_RDONLY
try:
    with open(sys.argv[1], 'ab') as stream:
        stream.write(b'changed')
except OSError as error:
    assert error.errno == errno.EROFS
else:
    raise AssertionError('Writable host file')
# Freeing the pathname does not release the blocks until the FD closes.
p = root/'held'
with p.open('wb') as held, (root/'other').open('wb') as other:
    os.posix_fallocate(held.fileno(), 0, fs.f_blocks*fs.f_frsize)
    p.unlink()
    try:
        os.write(other.fileno(), b'x')
    except OSError as error:
        assert error.errno == errno.ENOSPC
    else:
        raise AssertionError('Unlinked, open blocks escaped budget')
names=[]
try:
    for i in range(25):
        f=root/str(i); f.touch(); names.append(f)
except OSError as error:
    assert error.errno == errno.ENOSPC
else:
    raise AssertionError('Empty files escaped inode budget')
for f in names: f.unlink()
print(json.dumps([fs.f_blocks*fs.f_frsize,fs.f_files,len(names)]))
"""


class PayloadBudgets(unittest.TestCase):
    def test_native_log_burst_is_bounded_before_the_next_owner_sample(self):
        with tempfile.TemporaryDirectory() as name:
            directory=Path(name)
            cmd=[sys.executable,'-ISB','-c',"import os;os.write(1,b'x'*65536);os.write(2,b'y'*65536)"]
            with cluster_job.captured_process(cmd,directory,4096) as (proc,fault):
                proc.wait(timeout=5)
            self.assertIn('OUTPUT_LIMIT',fault)
            self.assertEqual(sum(p.stat().st_size for p in directory.iterdir()),4096)

    def test_two_jobs_hit_separate_kernel_limits_and_keep_the_host_read_only(self):
        if (sys.platform != 'linux' or os.getuid()==0 or not Path('/usr/bin/bwrap').is_file()
                or not shutil.which('unshare') or subprocess.run(
                    ['/usr/bin/unshare','-Ur','true'],capture_output=True).returncode):
            self.skipTest('Unprivileged Linux user namespaces and bubblewrap required')
        with tempfile.TemporaryDirectory(dir=Path.cwd()) as folder:
            original=Path(folder)/'outside'; original.write_bytes(b'original')
            budget=bounded_tmp.limits(1024**2,128*1024**2,24)
            cmd=bounded_tmp.command([sys.executable,'-ISB','-c',CHILD,str(original)],budget)
            with subprocess.Popen(cmd,stdout=subprocess.PIPE,stderr=subprocess.PIPE) as a:
                b=subprocess.run(cmd,capture_output=True,timeout=10)
                out,err=a.communicate(timeout=10)
            for status, stdout, stderr in [(a.returncode,out,err),(b.returncode,b.stdout,b.stderr)]:
                self.assertEqual(status,0,stderr)
                size,count,created=json.loads(stdout)
                self.assertEqual((size,count),(1024**2,24))
                self.assertTrue(0<created<count)
            self.assertEqual(original.read_bytes(),b'original')
            output=Path(folder)/'receipt'
            target=[sys.executable,'-ISB','-c',"open('/tmp/omc-task-result.json','w').write('[42]')"]
            subprocess.run(bounded_tmp.command(target,budget,result_file=output),check=True,timeout=10)
            self.assertEqual(json.loads(output.read_bytes()),[42])

    def test_unregistered_invocations_require_owner_enforcement_and_cannot_fall_back(self):
        c,name=launch.prepare_invocation(catalog(),['/usr/bin/printf','test'],'/',replicas=['dtd=/home/kjra'],
                                         pinner=lambda *_:'b'*64)
        p=c['programs'][name]
        self.assertEqual(p['write_policy'],'BOUNDED_TEMPORARY')
        result=launch.plan(c,name,on='dtd',probe=probe,pinner=lambda *_:'b'*64)
        self.assertEqual(result['status'],'WAITING')
        self.assertEqual(result['candidates'][0]['reason'],'NATIVE_WRITE_LIMIT_UNVERIFIED')
        local=p['profiles']['dev-01']
        cmd=launch.command(c['nodes']['dev-01'],p,local,'budget',p['memory_bytes'])
        self.assertIn('/usr/bin/unshare',cmd)
        self.assertEqual(cmd[-2:],local['argv'])

    def test_native_budget_cannot_exceed_the_owner_reservation(self):
        from unittest.mock import patch
        p={'bounded_tmp_sha256':'a'*64}
        req={'disk_bytes':1024**2,'memory_bytes':128*1024**2,
             'write_budget':{'helper_sha256':'a'*64,'bytes':1024**2,'inodes':24}}
        with patch.object(cluster_job,'budget_helper',return_value=Path('/registered')):
            self.assertEqual(cluster_job.validate_write_budget(p,req)['inodes'],24)
            for field,value in [('bytes',1024**2+1),('helper_sha256','b'*64),('inodes',0)]:
                with self.subTest(field=field),self.assertRaises(ValueError):
                    cluster_job.validate_write_budget(p,{**req,'write_budget':{**req['write_budget'],field:value}})
