"""Verify original data inside native tar chunks without expanding thousands of NFS files."""
import hashlib
import json
from pathlib import Path, PurePosixPath
import subprocess
import tarfile

from scripts.ailab_import import allowed_path, atomic, digest, now, read, safe_error


def verify_archive(path, expected):
    verified, mismatches, seen = [], [], set()
    with tarfile.open(path, 'r:') as archive:
        for member in archive:
            name = PurePosixPath(member.name).as_posix()
            if not allowed_path(name) or name not in expected or name in seen or not member.isfile():
                raise ValueError('UNEXPECTED_DATA_ARCHIVE_MEMBER')
            seen.add(name)
            h = hashlib.sha256()
            with archive.extractfile(member) as f:
                for chunk in iter(lambda: f.read(1024 * 1024), b''):
                    h.update(chunk)
            actual = h.hexdigest()
            original = expected[name]
            if member.size == original['bytes'] and actual == original['sha256']:
                verified.append(name)
            else:
                mismatches.append({'path': name, 'expected_sha256': original['sha256'], 'actual_sha256': actual,
                                   'expected_bytes': original['bytes'], 'actual_bytes': member.size})
    return {'files': verified, 'mismatches': mismatches, 'missing': sorted(set(expected) - seen)}


def fetch_archive(importer, asset, root, selected, destination, timeout):
    from scripts.ailab_assets import through_host
    chunk_id = hashlib.sha256(json.dumps(selected, sort_keys=True).encode()).hexdigest()
    directory = destination / 'chunks'
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    target = directory / (chunk_id + '.tar')
    manifest = target.with_suffix('.json')
    prior = read(manifest, {})
    if prior.get('status') == 'VERIFIED' and target.is_file() and digest(target) == prior.get('sha256'):
        return prior
    remote_dir = '/var/tmp/kjra-scratch/omc-ailab-data/' + asset['key']
    listing = remote_dir + '/' + chunk_id + '.list'
    importer.remote.run(through_host(asset, ['install', '-d', '-m', '700', remote_dir]))
    importer.remote.run(through_host(asset, ['dd', 'of=' + listing, 'status=none']),
                        input=b''.join(name.encode() + b'\0' for name in selected))
    command = ['tar', '--create', '--file=-', '--format=pax', '--dereference', '--hard-dereference', '--no-recursion',
               '--null', '--verbatim-files-from', '--directory=' + str(root), '--files-from=' + listing]
    if not asset.get('ssh_via'):
        pressure = json.loads(importer.remote.run(['/data/kjra/.local/bin/ailab-rebalance', 'status', '--json']))
        if pressure['host']['available'] < 20 * 1024**3 or pressure['host']['memory']['some'] > 20:
            raise ValueError('DELL_OWNER_MEMORY_PRESSURE')
        command = ['/data/kjra/.local/bin/ailab-batch', '--mem', '1G', '--name', 'omc-data', '--', *command]
    temporary = target.with_suffix('.partial')
    h = hashlib.sha256()
    warning = None
    try:
        importer.remote.stream(through_host(asset, command), temporary,
                               limit=sum(x['bytes'] for x in selected.values()) + len(selected) * 8192 + 16 * 1024**2,
                               timeout=timeout, hasher=h, rate_limit=20 * 1024**2)
    except (subprocess.SubprocessError, ValueError) as exc:
        # A sender can warn about a changed/missing file while returning a
        # readable archive. Only exact per-file hashes can admit its members.
        warning = safe_error(exc)
    result = verify_archive(temporary, selected)
    temporary.chmod(0o400)
    temporary.replace(target)
    result.update(schema='omc-ailab-data-archive/1', chunk_id=chunk_id, path=str(target), sha256=h.hexdigest(),
                  archive_bytes=target.stat().st_size, source=str(root), source_host=asset['source_host'],
                  observed_at=now(), status='VERIFIED' if len(result['files']) == len(selected) else 'PARTIAL',
                  verification='PER_FILE_SOURCE_SHA256_AND_SIZE; original file bytes retained in tar')
    if warning:
        result['sender_warning'] = warning
    atomic(manifest, result)
    return result
