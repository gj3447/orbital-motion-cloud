"""User-facing private tool route using the existing managed resource admission."""
import argparse
import base64
import json
import os
from pathlib import Path
import re
import subprocess
import sys

from .resource_judgment import verdict
from .dw_protocol import call, sealed, read_sealed, digest, require, cgroup
from .rebalance_corpus import read_bytes

ROOT = Path(__file__).resolve().parents[1]


def response(request, fds=()):
    value, extra = call(request, fds)
    for fd in extra: os.close(fd)
    return value


def verify_receipt(job):
    if 'receipt' not in job:return
    public=Path('/etc/omc/dw-authority.pub')
    require(public.stat().st_uid==0 and public.stat().st_mode&0o022==0 and not public.is_symlink(),'Root-pinned public identity required')
    raw=read_bytes(public,limit=4096);receipt=job['receipt']
    require(verdict('private', {
        'identity_matches': receipt['public_key_sha256'] == digest(raw),
        'job_matches': receipt['body']['job_id'] == job['id'] and receipt['body']['state'] == job['state']
                       and receipt['body']['request_digest'] == job['request_digest'],
    }) == 'CHECK_SIGNATURE', 'Receipt scope mismatch')
    from .dw_protocol import canonical
    fds=[sealed(raw),sealed(canonical(receipt['body'])),sealed(base64.b64decode(receipt['signature'],validate=True))]
    try:
        r=subprocess.run(['/usr/bin/openssl','pkeyutl','-verify','-rawin','-pubin','-inkey','/proc/self/fd/'+str(fds[0]),
                          '-in','/proc/self/fd/'+str(fds[1]),'-sigfile','/proc/self/fd/'+str(fds[2])],
                          capture_output=True,timeout=5,pass_fds=fds)
        require(r.returncode==0,'Authority signature invalid')
    finally:
        for fd in fds:os.close(fd)


def prepare(key, slot, task, data, program=b'', ttl=60):
    fds = [sealed(data)]
    if task == 'python': fds.append(sealed(program))
    try:
        return response({'op': 'prepare', 'id': key, 'slot': slot, 'task': task, 'input_sha256': digest(data),
                         'program_sha256': digest(program), 'ttl': ttl, 'classification': 'DW_ONLY'}, fds)
    finally:
        for fd in fds: os.close(fd)


def execute(key, slot, task, data, program=b'', ttl=60):
    job = prepare(key, slot, task, data, program, ttl)
    if job['state'] in ('SUCCEEDED', 'FAILED', 'CANCELLED', 'EXPIRED'):
        verify_receipt(job);return job
    require(job['state'] == 'PREPARED', 'Run already claimed; inspect it, never launch a replacement')
    result = subprocess.run(['/usr/bin/sudo', '-n', '/usr/local/libexec/omc-dw-run', key],
                            capture_output=True, text=True, timeout=ttl+15)
    require(result.returncode == 0, result.stderr[-600:])
    value=json.loads(result.stdout);verify_receipt(value);return value


def fetch_output(key):
    job=response({'op':'show','id':key});verify_receipt(job)
    meta, fds = call({'op':'output','id':key})
    try:
        require(meta['classification']=='DW_ONLY' and len(fds)==2,'Private output contract')
        data=[read_sealed(fd,65536) for fd in fds]
        require(all(digest(raw)==job['receipt']['body'][name+'_sha256'] for name,raw in zip(('stdout','stderr'),data)), 'Signed output bytes differ')
        return data
    finally:
        for fd in fds:os.close(fd)


def save_private_output(path, raw):
    path=Path(path).absolute();parent=path.parent
    require(path==path.resolve() and parent.is_dir() and not parent.is_symlink(),'Direct existing output directory required')
    meta=parent.stat()
    require(meta.st_uid==os.getuid() and meta.st_mode&0o077==0,'DW output requires an owner-only directory')
    fs=subprocess.run(['/usr/bin/stat','-f','-c','%T',str(parent)],capture_output=True,text=True,check=True,timeout=5).stdout.strip()
    require(fs in ('ext2/ext3','xfs','btrfs','zfs','tmpfs','ramfs','overlayfs'),'DW_ONLY output cannot be written to shared/network storage')
    fd=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
    with os.fdopen(fd,'wb') as stream:stream.write(raw)


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest='action', required=True)
    sub.add_parser('status')
    for op in ('show', 'revoke', 'recover'):
        q = sub.add_parser(op); q.add_argument('id')
    q = sub.add_parser('run'); q.add_argument('task', choices=['sha256', 'gzip', 'python']); q.add_argument('--input', type=Path, required=True)
    q.add_argument('--script', type=Path); q.add_argument('--slot', choices=['a', 'b'], default='a'); q.add_argument('--id', required=True)
    q.add_argument('--ttl', type=int, default=60); q.add_argument('--wait-seconds', type=int, default=0)
    q.add_argument('--output', type=Path, help='Save private stdout to a new local file; bytes are not printed')
    a = p.parse_args(argv)
    if a.action == 'status': value = response({'op': 'status'})
    elif a.action in ('show', 'revoke'): value = response({'op': a.action, 'id': a.id})
    elif a.action == 'recover':
        r=subprocess.run(['/usr/bin/sudo','-n','/usr/local/libexec/omc-dw-run','recover',a.id],capture_output=True,text=True,timeout=15)
        require(r.returncode==0,r.stderr[-500:]);value=json.loads(r.stdout)
    else:
        require(re.fullmatch('[a-z0-9][a-z0-9-]{0,47}', a.id) and 1 <= a.ttl <= 120, 'Job ID/TTL invalid')
        if not re.search(r'/omc-managed-[a-f0-9]{32}\.scope$', cgroup()):
            args = list(argv or sys.argv[1:])
            label = 'omc-dw-'+digest(a.id.encode())[:20]
            command = ['proxmox-scratch', 'run', label, '--timeout', str(a.ttl+30), '--wait-seconds', str(a.wait_seconds),
                       '--max-bytes', str(32*1024**2), '--ram-bytes', str(256*1024**2), '--',
                       sys.executable, str(ROOT/'cli.py'), 'private', *args]
            return subprocess.run(command, cwd=ROOT, check=False).returncode
        require((a.task == 'python') == bool(a.script), 'Only python tasks require --script')
        data = read_bytes(a.input.absolute(), limit=1024**2)
        program = read_bytes(a.script.absolute(), limit=262144) if a.script else b''
        value = execute(a.id, a.slot, a.task, data, program, a.ttl)
        if a.output and value['state'] in ('SUCCEEDED','FAILED','CANCELLED','EXPIRED'):
            out, _ = fetch_output(a.id)
            save_private_output(a.output,out)
            value['saved_output']=str(a.output.absolute())
    print(json.dumps(value, ensure_ascii=False, indent=2)); return 0
