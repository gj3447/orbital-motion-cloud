#!/usr/bin/env python3
"""Host-owner maintenance: move one stopped rollback CT to existing 20TB NFS.

Run on the Proxmox host. Copy with the native owner, retain the source until a
read-only checksum/metadata comparison succeeds, then remove that exact unused
duplicate through pct. Never operate on active guests or snapshot-bearing CTs.
"""
import argparse
import fcntl
import json
import os
from pathlib import Path
import re
import subprocess
import time

ALLOWED = (301, 302, 303, 304, 305, 306, 308, 310)
BASE = Path('/var/lib/omc-consolidation/20261027-storage')
STORAGE = 'data20tb-backup'
MOUNT = Path('/mnt/pve/data20tb-backup')
SOURCE = '192.168.0.25:/srv/expansion20tb/backups/proxmox'
def rsync_check_command(source, directory, vmid):
    import shlex
    remote = ['/usr/bin/ssh', '-o', 'BatchMode=yes', '-o', 'IdentitiesOnly=yes',
              '-o', 'StrictHostKeyChecking=yes', '-o', f'UserKnownHostsFile={BASE}/verify_known_hosts',
              '-i', str(BASE/'verify-ssh-key')]
    rsync = ['rsync', '-aHAXxnc', '--checksum-choice=sha1', '--numeric-ids', '--delete',
             '--itemize-changes', '-e', shlex.join(remote), str(directory)+'/',
             f'root@192.168.0.25:/run/omc-rollback-verify/{vmid}/target/']
    shell = ('set -euo pipefail\nmount --make-rprivate /\nmkdir -p -- "$2"\n'
             'mount -o ro,noload "$1" "$2"\ntrap \'umount "$2"\' EXIT\n'
             + shlex.join(rsync) + '\n')
    return ['unshare', '--mount', '/bin/bash', '-c', shell, 'verify', str(source), str(directory)]


def call(*args, timeout=30):
    return subprocess.run(args, check=True, text=True, capture_output=True, timeout=timeout).stdout


def save(path, value):
    pending = path.with_suffix('.pending')
    with pending.open('w') as stream:
        os.chmod(pending, 0o600)
        json.dump(value, stream, indent=2)
        stream.flush(); os.fsync(stream.fileno())
    pending.replace(path)
    directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


def configuration(vmid):
    return json.loads(call('pvesh', 'get', f'/nodes/metahumo/lxc/{vmid}/config', '--output-format', 'json'))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('vmid', type=int, choices=ALLOWED)
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args()
    assert os.geteuid() == 0, 'Host owner required'
    BASE.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (BASE/'migration.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        vmid = args.vmid
        assert call('pct', 'status', str(vmid)).strip() == 'status: stopped'
        conf = configuration(vmid)
        assert conf.get('onboot', 0) == 0 and not conf.get('lock')
        raw = Path(f'/etc/pve/lxc/{vmid}.conf').read_text()
        assert '\n[' not in raw, 'Snapshot-bearing CT requires a separate preservation plan'
        mount = json.loads(call('findmnt', '--json', '--mountpoint', str(MOUNT), '-o', 'SOURCE,FSTYPE'))['filesystems'][0]
        assert mount['source'] == SOURCE and mount['fstype'] == 'nfs4', 'Wrong destination mount'
        assert os.statvfs(MOUNT).f_bavail * os.statvfs(MOUNT).f_frsize > 500*1024**3
        record = BASE/f'{vmid}.json'
        state = json.loads(record.read_text()) if record.exists() else {
            'vmid': vmid, 'source': f'local-lvm:vm-{vmid}-disk-0', 'started_at': time.time(),
            'status': 'PLANNED', 'original_config': raw,
        }
        if state['status'] == 'COMPLETE':
            assert conf['rootfs'].split(',')[0] == state['target']
            assert Path(call('pvesm', 'path', state['target']).strip()).is_file(), 'Retained image missing'
            print(json.dumps({'vmid': vmid, 'status': 'COMPLETE', 'replayed': True})); return
        print(json.dumps({'vmid': vmid, 'status': state['status'], 'destination': STORAGE}), flush=True)
        if not args.apply: return
        storage_cfg = Path('/etc/pve/storage.cfg').read_text()
        before = BASE/'storage.cfg.before'
        if not before.exists():
            before.write_text(storage_cfg); before.chmod(0o600)
        storage = json.loads(call('pvesh', 'get', f'/storage/{STORAGE}', '--output-format', 'json'))
        assert storage['type'] == 'nfs' and storage['server'] == '192.168.0.25'
        assert storage['export'] == '/srv/expansion20tb/backups/proxmox'
        content = set(storage['content'].split(','))
        if 'rootdir' not in content:
            call('pvesm', 'set', STORAGE, '--content', ','.join(sorted(content | {'rootdir'})))
        old = state['source']
        if conf['rootfs'].split(',')[0] == old:
            assert not any(k.startswith('unused') for k in conf), 'Unexpected pre-existing unused disk'
            state['status'] = 'COPYING'; save(record, state)
            with (BASE/f'{vmid}.copy.log').open('w') as log:
                os.chmod(log.name, 0o600)
                subprocess.run(['pct', 'move-volume', str(vmid), 'rootfs', STORAGE, '--delete', '0',
                                '--bwlimit', '32768', '--digest', conf['digest']],
                               stdout=log, stderr=subprocess.STDOUT, check=True, timeout=5400)
            conf = configuration(vmid)
        new = conf['rootfs'].split(',')[0]
        assert new.startswith(f'{STORAGE}:{vmid}/')
        if (state['status'] == 'VERIFIED' and state.get('target') == new and old not in conf.values()
                and not Path(f'/dev/pve/vm-{vmid}-disk-0').exists()):
            # Recovery after duplicate removal succeeded but final receipt write
            # was interrupted. The durable verification precedes that removal.
            assert Path(call('pvesm', 'path', new).strip()).is_file()
            state.update(status='COMPLETE', completed_at=time.time(), recovered_after_retirement=True)
            save(record, state)
            print(json.dumps({'vmid': vmid, 'status': 'COMPLETE', 'recovered': True}), flush=True)
            return
        unused = [key for key, value in conf.items() if key.startswith('unused') and value == old]
        assert len(unused) == 1, 'Exact retained original must remain registered'
        source = Path(call('pvesm', 'path', old).strip())
        target = Path(call('pvesm', 'path', new).strip())
        assert source == Path(f'/dev/pve/vm-{vmid}-disk-0')
        assert target.is_relative_to(MOUNT/'images'/str(vmid)) and target.is_file()
        state.update(status='VERIFYING', target=new); save(record, state)
        # Native rsync computes file checksums beside each filesystem. Both
        # mounts are read-only. The temporary SSH key can invoke only a bounded
        # dry-run receiver for these exact rollback images.
        work = Path('/run/omc-rollback-verify')/str(vmid)
        comparison = subprocess.run(rsync_check_command(source, work/'source', vmid),
                                    text=True, capture_output=True, timeout=3600)
        save(BASE/f'{vmid}.verification.json', {'exit_code': comparison.returncode,
             'stdout': comparison.stdout[:1024**2], 'stderr': comparison.stderr[:1024**2],
             'stdout_characters':len(comparison.stdout), 'stderr_characters':len(comparison.stderr),
             'finished_at':time.time()})
        if comparison.returncode:
            raise RuntimeError(f'Native comparison failed ({comparison.returncode}); original retained: '
                               + comparison.stderr[-2048:])
        difference = comparison.stdout
        if difference.strip():
            report = BASE/f'{vmid}.difference.txt'
            report.write_text(difference); report.chmod(0o600)
            raise ValueError(f'Filesystem comparison differs; original retained; see {report}')
        state.update(status='VERIFIED', verified_at=time.time(),
                     verification='native rsync SHA-1 file checksums, ACL/xattr/owner/mode/link/mtime and extra-file comparison; read-only mounts')
        save(record, state)
        fresh = configuration(vmid)
        assert call('pct', 'status', str(vmid)).strip() == 'status: stopped'
        assert fresh.get('onboot', 0) == 0 and fresh['rootfs'] == conf['rootfs'] and fresh[unused[0]] == old
        # This removes only the verified duplicate; the full rollback CT remains.
        call('pct', 'set', str(vmid), '--delete', unused[0], '--digest', fresh['digest'], timeout=120)
        final = configuration(vmid)
        assert final['rootfs'].split(',')[0] == new and old not in final.values()
        state.update(status='COMPLETE', completed_at=time.time()); save(record, state)
        print(json.dumps({'vmid': vmid, 'status': 'COMPLETE', 'target': new}), flush=True)


if __name__ == '__main__':
    main()
