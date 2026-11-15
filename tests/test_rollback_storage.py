import sys
import os
import subprocess
import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch

from deploy import relocate_rollback_storage as move
from deploy.rollback_rsync_receiver import checked_command
from deploy import rollback_rsync_receiver as receiver
from deploy.relocate_eval_disk import require_unsnapshotted


class RollbackStorageTests(unittest.TestCase):
    def test_cloudinit_special_section_is_not_a_snapshot(self):
        require_unsnapshotted('protection: 1\n\n[special:cloudinit]\n', [{'name':'current'}])

    def test_real_snapshot_pending_unknown_or_missing_inventory_blocks_eval_move(self):
        for raw, snapshots in (
                ('[before-change]\n', [{'name':'current'}]),
                ('[PENDING]\n', [{'name':'current'}]),
                ('[special:unknown]\n', [{'name':'current'}]),
                ('[special:cloudinit]\n', [{'name':'current'},{'name':'baseline'}]),
                ('', [])):
            with self.subTest(raw=raw, snapshots=snapshots), self.assertRaises(AssertionError):
                require_unsnapshotted(raw, snapshots)

    def test_receiver_cleanup_preserves_mount_path_after_command_argument_shift(self):
        original = 'rsync --server -logDtprAXnc . /run/omc-rollback-verify/301/target/'
        with patch.dict(os.environ, {'SSH_ORIGINAL_COMMAND':original}), \
                patch.object(Path,'is_file',return_value=True), patch.object(Path,'is_symlink',return_value=False), \
                patch.object(receiver.subprocess,'call',return_value=0) as call:
            with self.assertRaises(SystemExit) as exited: receiver.main()
            self.assertEqual(exited.exception.code,0)
            command=call.call_args.args[0]
        body=command[command.index('/bin/bash')+2]
        with tempfile.TemporaryDirectory() as tmp:
            log=Path(tmp)/'unmounted'
            stubs='mount(){ :; }; mkdir(){ :; }; umount(){ printf "%s" "$1" > "$VERIFY_LOG"; };\n'
            subprocess.run(['/bin/bash','-c',stubs+body,'verify','image','/expected-mount','/bin/true','--server'],
                           env={**os.environ,'VERIFY_LOG':str(log)},check=True,timeout=5)
            self.assertEqual(log.read_text(),'/expected-mount')

    def test_receiver_accepts_only_registered_readonly_comparison(self):
        args, image = checked_command(
            'rsync --server -lHogDtpAXrcne.iLsfxCIvu --numeric-ids '
            '--checksum-choice=sha1 --delete --log-format=%i . '
            '/run/omc-rollback-verify/301/target/')
        self.assertEqual(args[1], '--server')
        self.assertEqual(str(image), '/srv/expansion20tb/backups/proxmox/images/301/vm-301-disk-0.raw')

    def test_receiver_rejects_shell_sender_writes_foreign_path_and_active_guest(self):
        good = 'rsync --server -logDtprAXnc --numeric-ids . /run/omc-rollback-verify/301/target/'
        for command in ('true', good.replace('--server', '--server --sender'),
                        good.replace('AXnc', 'AXc'), good.replace('301', '307'),
                        good.replace('/run/omc-rollback-verify/301/target/', '/etc/'),
                        good.replace('--numeric-ids', '--remove-source-files')):
            with self.subTest(command=command), self.assertRaises(ValueError):
                checked_command(command)

    def test_source_mount_and_destination_checksums_use_strict_known_host(self):
        command = move.rsync_check_command(Path('/dev/pve/vm-301-disk-0'), Path('/run/verify/source'), 301)
        body = command[4]
        self.assertIn('mount -o ro,noload', body)
        self.assertIn('trap', body)
        self.assertIn('--checksum-choice=sha1', body)
        self.assertIn('StrictHostKeyChecking=yes', body)
        self.assertIn('verify_known_hosts', body)
        self.assertIn('root@192.168.0.25:/run/omc-rollback-verify/301/target/', body)

    def test_running_guest_is_rejected_before_configuration_or_copy(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(move, 'BASE', Path(tmp)), \
                patch.object(move.os, 'geteuid', return_value=0), \
                patch.object(sys, 'argv', ['move', '301', '--apply']), \
                patch.object(move, 'call', return_value='status: running\n') as call, \
                patch.object(move, 'configuration') as config:
            with self.assertRaises(AssertionError): move.main()
            call.assert_called_once_with('pct', 'status', '301')
            config.assert_not_called()

    def test_bootable_or_locked_guest_is_rejected_before_copy(self):
        for config in ({'onboot': 1}, {'onboot': 0, 'lock': 'backup'}):
            with self.subTest(config=config), tempfile.TemporaryDirectory() as tmp, \
                    patch.object(move, 'BASE', Path(tmp)), patch.object(move.os, 'geteuid', return_value=0), \
                    patch.object(sys, 'argv', ['move', '301', '--apply']), \
                    patch.object(move, 'call', return_value='status: stopped\n') as call, \
                    patch.object(move, 'configuration', return_value=config):
                with self.assertRaises(AssertionError): move.main()
                call.assert_called_once_with('pct', 'status', '301')


if __name__ == '__main__':
    unittest.main()
