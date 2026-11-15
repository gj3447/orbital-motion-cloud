#!/usr/bin/env python3
"""Retire only known OMC resource Python copies after native broker verification.

Exact source/bytecode bytes are retained on DW before deletion. Run records and
other owners' files remain in place. No remote source interpreter is invoked.
"""
import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from datetime import datetime, timezone

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from deploy.install_resource_native import Admin, HOSTS, OWNER, ROOT
from scripts.p2p_release import require
sys.path.insert(0, str(OWNER / 'scripts'))
import resource_native

COMMON = {'resource_runner.py', 'resource_remote_controller.py', 'resource_remote_worker.py',
          'resource_remote_proposal.py', 'resource_remote_corpus_worker.py'}
DELL = {'resource_remote_dell_controller.py', 'resource_remote_dell_worker.py'}


def retire(alias, jobs, apply=False):
    host, _, templates, _ = HOSTS[alias]
    entry, registration_sha = resource_native.registration(OWNER, host, alias)
    verified = {j['spec']['template'] for j in jobs if j.get('state') == 'SUCCEEDED' and not j.get('reservation_active')
        and j.get('allocation', {}).get('code_digest_kind') == 'FILE_BYTES'
        and j.get('spec', {}).get('code_sha256') == entry['binary_sha256']}
    require(set(templates) <= verified, 'All native templates must pass the real broker before source retirement')
    admin = Admin(alias)
    uid = int(admin.remote('/usr/bin/id', '-u'))
    user = admin.remote('/usr/bin/id', '-un').decode().strip()
    home = admin.remote('/usr/bin/getent', 'passwd', user).decode().strip().split(':')[5]
    require(home == ('/data/kjra' if alias == 'delltower' else '/home/metahumotonic27'), 'Unexpected legacy owner home')
    directory = home + '/.cache/metahumotonic-resource'
    require(admin.root('/usr/bin/stat', '-c', '%u', directory).decode().strip() == str(uid), 'Legacy state owner changed')
    live = admin.root('/usr/bin/pgrep', '-f', '[.]cache/metahumotonic-resource/[^ ]+[.]py', allowed=(0, 1))
    require(not live.strip(), 'Legacy resource process is still running')
    records = admin.root('/usr/bin/find', directory, '-maxdepth', '1', '-type', 'f', '-name', '*.json').decode().splitlines()
    require(len(records) <= 256, 'Legacy record inventory bound')
    for path in records:
        require(str(Path(path).parent) == directory, 'Unexpected legacy record path')
        raw = admin.root('/usr/bin/jq', '-c', 'select(.schema=="metahumotonic-resource-run/2") | [.run_id,.status,.state,.termination_confirmed]', path)
        if raw:
            row = json.loads(raw)
            require(row[1] in {'SUCCEEDED','FAILED','CANCELLED'} and row[3] is True, 'Unreconciled legacy run: ' + str(row[0]))
    names = COMMON | (DELL if alias == 'delltower' else set())
    backup = 'omc-dell-owner-backup-latest' if alias == 'delltower' else 'omc-proposer-backup-latest'
    # Include symlinks/directories in discovery so an unexpected source-shaped
    # entry is rejected before any deletion, rather than silently omitted.
    paths = admin.root('/usr/bin/find', directory, '-maxdepth', '2', '(', '-name', '*.py', '-o', '-name', '*.pyc', ')').decode().splitlines()
    require(len(paths) <= 64, 'Legacy source inventory bound')
    archive = ROOT / '.cache/native-resource' / alias / 'retired-sources'
    archive.mkdir(mode=0o700, exist_ok=True)
    items = []
    for remote in paths:
        path = Path(remote); relative = path.relative_to(directory)
        if path.suffix == '.py':
            require((len(relative.parts) == 1 or len(relative.parts) == 2 and relative.parts[0] == backup)
                    and path.name in names, 'Unregistered source copy requires review: ' + str(relative))
        else:
            require(len(relative.parts) == 2 and relative.parts[0] == '__pycache__' and
                    any(re.fullmatch(re.escape(Path(name).stem) + r'\.cpython-[0-9]+(?:\.opt-[0-9]+)?\.pyc', path.name) for name in names),
                    'Unregistered bytecode copy requires review: ' + str(relative))
        require(admin.root('/usr/bin/readlink', '-f', '--', remote).decode().strip() == remote, 'Legacy source path must be direct')
        meta = admin.root('/usr/bin/stat', '-c', '%F:%h:%u:%s', remote).decode().strip().split(':')
        require(meta[0] == 'regular file' and meta[1] == '1' and int(meta[2]) == uid and 0 < int(meta[3]) <= 65536,
                'Legacy source file identity or bound changed')
        raw = admin.root('/usr/bin/dd', 'if=' + remote, 'iflag=nofollow', 'bs=65537', 'count=1', 'status=none')
        require(len(raw) == int(meta[3]) and len(raw) <= 65536, 'Legacy source changed during bounded read')
        sha = hashlib.sha256(raw).hexdigest()
        target = archive / sha; target.mkdir(mode=0o700, exist_ok=True)
        local = target / path.name
        if local.exists(): require(local.read_bytes() == raw, 'DW retirement archive collision')
        else:
            fd = os.open(local, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, 'wb') as stream: stream.write(raw); stream.flush(); os.fsync(stream.fileno())
        items.append({'remote_path': remote, 'sha256': sha, 'size_bytes': len(raw), 'dw_archive': str(local)})
    if apply:
        require(resource_native.registration(OWNER, host, alias) == (entry, registration_sha), 'Native registration changed')
        require(not admin.root('/usr/bin/pgrep', '-f', '[.]cache/metahumotonic-resource/[^ ]+[.]py', allowed=(0, 1)).strip(), 'Legacy process appeared')
        for item in items:
            require(Path(item['dw_archive']).read_bytes() and hashlib.sha256(Path(item['dw_archive']).read_bytes()).hexdigest() == item['sha256'], 'DW retirement archive changed')
            require(admin.root('/usr/bin/readlink', '-f', '--', item['remote_path']).decode().strip() == item['remote_path'], 'Legacy path changed before removal')
            require(admin.root('/usr/bin/sha256sum', '--', item['remote_path']).decode().split()[0] == item['sha256'], 'Legacy source changed before removal')
            admin.root('/usr/bin/rm', '--', item['remote_path'])
        remaining = admin.root('/usr/bin/find', directory, '-maxdepth', '2', '(', '-name', '*.py', '-o', '-name', '*.pyc', ')').decode().splitlines()
        require(not remaining, 'Legacy source/bytecode still present')
    receipt = dict(schema='omc-native-source-retirement/1', observed_at=datetime.now(timezone.utc).isoformat(),
        host_uid=host, status='RETIRED' if apply else 'REVIEWED_NOT_REMOVED', native_artifact_sha256=entry['binary_sha256'],
        native_templates_verified=templates, files=items, source_files=sum(i['remote_path'].endswith('.py') for i in items),
        bytecode_files=sum(i['remote_path'].endswith('.pyc') for i in items), preserved_run_records=len(records))
    destination = ROOT / '.cache/native-resource' / alias / ('retirement.json' if apply else 'retirement-plan.json')
    destination.write_text(json.dumps(receipt, indent=2) + '\n')
    return {k:receipt[k] for k in ('host_uid','status','source_files','bytecode_files','preserved_run_records')}


def main():
    parser = argparse.ArgumentParser(description=__doc__); parser.add_argument('alias', choices=sorted(HOSTS)); parser.add_argument('--apply', action='store_true')
    args = parser.parse_args()
    with (OWNER / '.cache/resource-broker/execution.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        result = subprocess.run([sys.executable, str(OWNER / 'scripts/resource_broker.py'), 'status'], check=True, capture_output=True, timeout=15)
        jobs = json.loads(result.stdout)['jobs']; require(not any(j.get('reservation_active') for j in jobs), 'Active broker reservation')
        print(json.dumps(retire(args.alias, jobs, args.apply)), flush=True)


if __name__ == '__main__': main()
