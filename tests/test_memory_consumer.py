import errno
import os
from pathlib import Path
import signal
import tempfile
import unittest

from scripts import memory_consumer as consumer


class ConsumerRecoveryTests(unittest.TestCase):
    def test_sigkill_restarts_one_child_and_preserves_checkpoint(self):
        with tempfile.TemporaryDirectory() as tmp:
            checkpoint=Path(tmp)/'checkpoint';history=[]
            def operation(number):
                if number==1:
                    checkpoint.write_bytes(b'verified data')
                    os.kill(os.getpid(),signal.SIGKILL)
                self.assertEqual(checkpoint.read_bytes(),b'verified data')
                return {'status':'VERIFIED'}
            result=consumer.guarded_run(operation,lambda:{'native':'same','oom':0},lambda rows:history.append([dict(r) for r in rows]))
            self.assertEqual(result['status'],'VERIFIED');attempts=result['consumer_recovery']['attempts']
            self.assertEqual([r['exit_code'] for r in attempts],[-signal.SIGKILL,0])
            self.assertNotEqual(attempts[0]['pid'],attempts[1]['pid'])
            self.assertEqual(history[0][0]['status'],'START_INTENT')

    def test_transient_io_recovers_once_and_stays_bounded(self):
        def transient(number):
            if number==1:raise OSError(errno.ESTALE,'controlled stale handle')
            return {'status':'VERIFIED'}
        result=consumer.guarded_run(transient,lambda:'same',lambda r:None)
        self.assertEqual(len(result['consumer_recovery']['attempts']),2)
        calls=[]
        def always(number):raise OSError(errno.EIO,'controlled unavailable storage')
        with self.assertRaises(RuntimeError):consumer.guarded_run(always,lambda:'same',lambda rows:calls.append(len(rows)))
        self.assertEqual(max(calls),2)

    def test_disk_full_integrity_and_explicit_stop_never_retry(self):
        def disk_full(n):raise OSError(errno.ENOSPC,'controlled full filesystem')
        def invalid(n):raise ValueError('source digest differs')
        def stopped(n):os.kill(os.getpid(),signal.SIGTERM)
        for operation in (disk_full,invalid,stopped):
            records=[]
            with self.assertRaises(RuntimeError):consumer.guarded_run(operation,lambda:'same',lambda rows:records.append(len(rows)))
            self.assertEqual(max(records),1)

    def test_kernel_oom_or_owner_change_blocks_retry(self):
        count=[0];records=[]
        def guard():
            count[0]+=1;return {'oom':0 if count[0]<=2 else 1}
        def killed(n):os.kill(os.getpid(),signal.SIGKILL)
        with self.assertRaises(ValueError):consumer.guarded_run(killed,guard,lambda rows:records.append([dict(r) for r in rows]))
        self.assertEqual(records[-1][0]['status'],'NATIVE_GUARD_CHANGED');self.assertEqual(len(records[-1]),1)


if __name__=='__main__':unittest.main()
