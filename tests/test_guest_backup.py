from pathlib import Path
from io import BytesIO
import tempfile
import unittest
from unittest.mock import patch
from deploy import guest_backup as guest


class BackupEvidenceTests(unittest.TestCase):
    def test_repeated_nfs_staging_errors_are_scoped_and_bounded(self):
        header=(b'INFO: backup mode: suspend\n'
                b'INFO: temporary directory is on NFS, disabling xattr and acl support\n')
        error=b'ERROR: rsync: [receiver] chown "/private/path" failed: Operation not permitted (1)\n'
        def inspect(data):return guest.classify_staging_log(BytesIO(data),len(data))
        issue=inspect(header+b'x'*65536+b'\n'+error*2)
        self.assertEqual(issue['code'],'NFS_STAGING_OWNERSHIP_ERRORS')
        self.assertEqual(issue['sampled_chown_errors'],2)
        self.assertNotIn('/private',str(issue))
        for data in (header+error,error*3,header+error*2+b'x'*65536):
            self.assertIsNone(inspect(data))

    def test_group_job_needs_same_process_and_guest_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            proc=Path(tmp);p=proc/'17';(p/'fd').mkdir(parents=True)
            (p/'stat').write_text('17 (task) S '+'0 '*18+'33 0')
            task={'node':'pve','type':'vzdump','pid':17,'pstart':33,'upid':'UPID:pve:11:21:AB:vzdump::root@pam:'}
            (p/'fd/9').symlink_to('/var/log/vzdump/lxc-308.log')
            self.assertFalse(guest.matched_worker(task,'pve',307,'ct',proc))
            (p/'fd/10').symlink_to('/var/log/vzdump/lxc-307.log')
            self.assertTrue(guest.matched_worker(task,'pve',307,'ct',proc))
            (p/'stat').write_text('17 (other) S '+'0 '*18+'34 0')
            self.assertFalse(guest.matched_worker(task,'pve',307,'ct',proc))

    def test_either_signal_alone_cannot_resume_or_confirm_a_backup(self):
        for lock,active,expected in [('backup',True,'WAIT_FOR_BACKUP'),('backup',False,'GUEST_UNAVAILABLE'),
                                     (None,True,'GUEST_UNAVAILABLE'),('migrate',True,'GUEST_UNAVAILABLE'),(None,False,'CLEAR')]:
            config='rootfs: local-lvm:vm-307-disk-0,size=208G\n'+('lock: '+lock if lock else '')
            with self.subTest(lock=lock,active=active), patch.object(guest.subprocess,'check_output',side_effect=[config,'[{"upid":"job"}]']), \
                 patch.object(guest,'matched_worker',return_value=active):
                self.assertEqual(guest.observe(*guest.CT307)['status'],expected)
