"""Linux node-side SQLite/WAL acceptance canary. No network or elevated privileges."""
import argparse
import json
import os
import sqlite3
import sys
import tempfile
from contextlib import closing
from pathlib import Path


def mount_id(fd):
    info = Path(f'/proc/self/fdinfo/{fd}').read_text().splitlines()
    return int(next(line.split()[1] for line in info if line.startswith('mnt_id:')))


def inspect_directory(directory, boot_id=None, expected_mount=None, reserve_bytes=0):
    if sys.platform != 'linux':
        raise ValueError('This descriptor and mount probe requires Linux or WSL Linux')
    directory = Path(directory)
    if not directory.is_absolute() or directory.resolve() != directory:
        raise ValueError('Use the exact absolute directory in the writer namespace')
    fd = os.open(directory, os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY)
    try:
        mid = mount_id(fd)
        boot = Path('/proc/sys/kernel/random/boot_id').read_text().strip()
        rows = Path('/proc/self/mountinfo').read_text().splitlines()
        fs = next(line.split(' - ', 1)[1].split()[0] for line in rows if line.split()[0] == str(mid))
        evidence = {'schema': 'omc-node-storage-probe/1', 'directory': str(directory), 'boot_id': boot,
                    'mount_id': mid, 'filesystem': fs, 'scope': 'CURRENT_PROCESS_MOUNT_NAMESPACE'}
        if boot_id is None and expected_mount is None:
            return {**evidence, 'status': 'OBSERVED', 'writes': False}
        if (boot_id, expected_mount) != (boot, mid):
            raise ValueError('Expected boot or mount changed before first write')
        if fs not in {'ext4', 'xfs', 'btrfs', 'tmpfs'}:
            raise ValueError('WAL canary requires a supported local filesystem')
        stats = os.fstatvfs(fd)
        if reserve_bytes < 0 or stats.f_bavail * stats.f_frsize < reserve_bytes + 1024**2:
            raise ValueError('Insufficient space for the reserve and 1 MiB canary budget')
        # Create and clean only our private child on this open mount.
        with tempfile.TemporaryDirectory(dir=f'/proc/self/fd/{fd}', prefix='.omc-wal-') as temp:
            db = Path(temp) / 'probe.sqlite'
            with closing(sqlite3.connect(db)) as connection:
                if connection.execute('PRAGMA journal_mode=WAL').fetchone() != ('wal',):
                    raise ValueError('SQLite WAL unavailable')
                connection.execute('CREATE TABLE probe (v INTEGER)')
                connection.execute('INSERT INTO probe VALUES (1)')
                connection.commit()
                expected = {}
                for role, suffix in [('db', ''), ('wal', '-wal'), ('shm', '-shm')]:
                    st = Path(str(db) + suffix).stat()
                    expected[(st.st_dev, st.st_ino)] = role
                opened = {}
                for entry in Path('/proc/self/fd').iterdir():
                    try:
                        st = os.fstat(int(entry.name))
                        role = expected.get((st.st_dev, st.st_ino))
                        if role:
                            opened[role] = mount_id(int(entry.name))
                    except OSError:
                        continue
                if opened != dict.fromkeys(('db', 'wal', 'shm'), mid):
                    raise ValueError('SQLite descriptors did not match the expected mount')
            with closing(sqlite3.connect(db.as_uri() + '?mode=ro', uri=True)) as reader:
                if reader.execute('SELECT v FROM probe').fetchall() != [(1,)]:
                    raise ValueError('Committed canary row unavailable on reopen')
        return {**evidence, 'status': 'VERIFIED', 'opened_mount_ids': opened, 'reopened_rows': 1}
    finally:
        os.close(fd)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--directory', type=Path, required=True)
    parser.add_argument('--boot-id')
    parser.add_argument('--mount-id', type=int)
    parser.add_argument('--reserve-bytes', type=int, default=0)
    args = parser.parse_args(argv)
    try:
        result = inspect_directory(args.directory, args.boot_id, args.mount_id, args.reserve_bytes)
    except (OSError, ValueError, StopIteration, sqlite3.Error) as error:
        print(json.dumps({'status': 'BLOCKED', 'reason': str(error)}))
        return 2
    print(json.dumps(result))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
