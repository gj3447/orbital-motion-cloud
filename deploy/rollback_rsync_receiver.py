#!/usr/bin/python3
"""Temporary forced SSH command: native dry-run rsync against a read-only CT image."""
import os
from pathlib import Path
import re
import shlex
import subprocess


def checked_command(original):
    args = shlex.split(original)
    if len(args) < 5 or args[:2] != ['rsync', '--server'] or args[-2] != '.':
        raise ValueError('Only rsync server comparison is allowed')
    match = re.fullmatch(r'/run/omc-rollback-verify/(301|302|303|304|305|306|308|310)/target/', args[-1])
    if not match:
        raise ValueError('Unknown rollback image')
    dry = False
    for arg in args[2:-2]:
        if re.fullmatch(r'-[a-zA-Z.]+', arg):
            dry |= 'n' in arg
        elif arg not in ('--numeric-ids', '--delete', '--delete-during', '--checksum-choice=sha1',
                         '--log-format=%i', '--log-format=%i:%n%L'):
            raise ValueError('Unexpected comparison flag: ' + arg)
    if not dry:
        raise ValueError('A dry-run is required')
    vmid = match[1]
    image = Path(f'/srv/expansion20tb/backups/proxmox/images/{vmid}/vm-{vmid}-disk-0.raw')
    return args, image


def main():
    args, image = checked_command(os.environ.get('SSH_ORIGINAL_COMMAND', ''))
    if not image.is_file() or image.is_symlink():
        raise ValueError('Missing regular image')
    destination = args[-1]
    # A separate mount namespace prevents a stale mount or a writable receiver.
    shell = ('set -euo pipefail\nmount --make-rprivate /\ntarget="$2"\nmkdir -p -- "$target"\n'
             'mount -o loop,ro,noload "$1" "$target"\ntrap \'umount "$target"\' EXIT\n'
             'shift 2\n"$@"\n')
    vmid = image.parent.name
    command = ['systemd-run', '--quiet', '--wait', '--pipe', '--collect',
               f'--unit=omc-rollback-rsync-{vmid}', '--property=MemoryMax=1G',
               '--property=MemorySwapMax=0', '--property=CPUQuota=50%',
               '--property=IOWeight=10', '--property=TasksMax=64', '--property=RuntimeMaxSec=3500',
               'unshare', '--mount', '/bin/bash', '-c', shell, 'verify', str(image), destination,
               '/usr/bin/rsync', *args[1:]]
    raise SystemExit(subprocess.call(command))


if __name__ == '__main__':
    main()
