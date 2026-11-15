"""Bounded local files for one gateway host; no distributed lock claim."""
from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import time
import uuid

LIMIT = 1024 * 1024


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()


def digest(value):
    return hashlib.sha256(canonical(value)).hexdigest()


def identifier(value):
    require(isinstance(value, str) and re.fullmatch(r'[A-Za-z0-9_-]{1,80}', value), 'Invalid identifier')
    return value


def read(path):
    path = Path(path)
    require(not path.is_symlink(), 'Symlink state is not supported')
    with path.open('rb') as f:
        raw = f.read(LIMIT + 1)
    require(len(raw) <= LIMIT, 'State exceeds 1 MiB')
    return json.loads(raw)


def write(path, value):
    path = Path(path)
    raw = canonical(value)
    require(len(raw) <= LIMIT, 'State exceeds 1 MiB')
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    require(not path.is_symlink(), 'Symlink state is not supported')
    temp = path.with_name('.' + path.name + '.' + uuid.uuid4().hex)
    try:
        fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, 'wb') as f:
            f.write(raw); f.flush(); os.fsync(f.fileno())
        os.replace(temp, path)
        fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try: os.fsync(fd)
        finally: os.close(fd)
    finally:
        temp.unlink(missing_ok=True)


@contextmanager
def locked(path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with path.open('a') as f:
        try: fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError: raise ValueError('Another writer owns this run; retry later') from None
        try: yield
        finally: fcntl.flock(f, fcntl.LOCK_UN)


def admission(root):
    """Conservative admission for our own private store; not an FS hard quota."""
    root = Path(root)
    sizes = []
    for p in root.rglob('*'):
        if p.name.startswith('.'): continue
        try:
            if p.is_file(): sizes.append(p.stat().st_size)
        except FileNotFoundError:
            continue  # Another atomic writer may have just renamed a temporary file.
    require(len(sizes) < 4096 and sum(sizes) < 64 * 1024**2,
            'Agent state capacity reached; archive completed runs explicitly')


def receipt(request, result, agent, task_id, context_id, started):
    value = {'schema': 'omc-agent-receipt/1', 'agent': agent, 'request': request,
             'request_digest': digest(request), 'result': result, 'task_id': task_id,
             'context_id': context_id, 'started_at_epoch': started, 'finished_at_epoch': time.time(),
             'authority': 'LOCAL_OBSERVATION', 'scope': 'GATEWAY_READ_ONLY',
             'state': 'COMPLETE'}
    return {**value, 'sha256': digest(value)}


def verify_receipt(value):
    require(value.get('schema') == 'omc-agent-receipt/1', 'Receipt schema')
    require(value.get('sha256') == digest({k:v for k,v in value.items() if k != 'sha256'}), 'Receipt changed')
    require(value.get('request_digest') == digest(value['request']), 'Request changed')
    return value
