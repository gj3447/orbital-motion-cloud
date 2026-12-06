"""Checkpoint memory feedback against the last published digest, under the native loop lock."""
import hashlib
import json
import os
from pathlib import Path
import re
import stat

from .memory_tier import atomic, read_regular

LIMIT = 2 * 1024**2


class CheckpointUnavailable(OSError):
    pass


def paths(config, path):
    anchor = path.with_suffix(path.suffix + '.checkpoint')
    policy = config.get('memory_feedback_replica')
    if policy is None:
        return anchor, path.with_suffix(path.suffix + '.replica')
    if (not isinstance(policy, dict) or set(policy) != {'directory','fsid'}
            or not isinstance(policy['directory'], str) or type(policy['fsid']) is not int):
        raise ValueError('Invalid memory feedback replica policy')
    if str(path) != config['memory_loop'].get('state_path'):
        raise ValueError('Memory feedback checkpoint requires its registered state path')
    directory = Path(policy['directory'])
    if not directory.is_absolute() or directory.resolve() != directory:
        raise ValueError('Invalid memory feedback replica directory')
    info = directory.stat()
    if (not stat.S_ISDIR(info.st_mode) or info.st_mode & 0o077 or info.st_uid != os.geteuid()
            or os.statvfs(directory).f_fsid != policy['fsid'] or directory == path.parent):
        raise ValueError('Memory feedback replica storage identity or privacy differs')
    key = hashlib.sha256(os.fsencode(path)).hexdigest()
    return anchor, directory / (key + '.json')


def other_slot(mirror):
    return mirror.with_name(mirror.name + '.1')


def cursor(anchor):
    raw = read_regular(anchor, 66)
    if not re.fullmatch(b'[01]:[0-9a-f]{64}', raw):
        raise ValueError('Invalid memory feedback checkpoint cursor')
    return int(raw[:1]), raw[2:]


def read(config, path):
    from . import ops
    anchor, mirror = paths(config, path)
    if not os.path.lexists(anchor):
        if os.path.lexists(mirror) or os.path.lexists(other_slot(mirror)):
            raise ValueError('Uncommitted memory replica requires review')
        legacy = ops.read(path)
        if isinstance(legacy,dict) and legacy.get('schema') == 'omc-memory-feedback/2':
            raise ValueError('Missing cursor for a previously checkpointed memory session')
        return legacy
    slot, digest = cursor(anchor)
    # Validate the replica even if the primary parses. A stale, otherwise valid
    # primary must never authorize the same non-idempotent action a second time.
    if config.get('memory_feedback_replica') is None and not stat.S_ISREG(path.lstat().st_mode):
        raise ValueError('Local feedback path missing or redirected')
    for candidate in (other_slot(mirror) if slot else mirror,path):
        try:
            raw=read_regular(candidate,LIMIT)
        except (OSError,ValueError):
            continue
        if hashlib.sha256(raw).hexdigest().encode()==digest:
            return json.loads(raw)
    raise ValueError('Neither memory feedback copy matches the committed cursor')


def write(config, path, value):
    try:
        pair = paths(config, path)
    except (OSError, ValueError) as error:
        raise CheckpointUnavailable('Memory feedback replica changed before publication') from error
    anchor, mirror = pair
    value['schema']='omc-memory-feedback/2'
    raw = (json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + '\n').encode()
    if len(raw) > LIMIT:
        raise CheckpointUnavailable('Memory feedback checkpoint exceeds read limit')
    # No kernel action may begin until both payloads and the commit digest are
    # durable. If interrupted, the prior anchored intent stays spent or we hold.
    try:
        slot = 1 - cursor(anchor)[0] if os.path.lexists(anchor) else 0
        atomic(other_slot(mirror) if slot else mirror, raw)
        atomic(path, raw)
        atomic(anchor, f"{slot}:{hashlib.sha256(raw).hexdigest()}".encode())
    except (OSError,ValueError) as error:
        raise CheckpointUnavailable('Memory feedback checkpoint publication failed') from error


def claim_effect(config, path, state):
    """Never submit an already charged kernel request, even after a valid old cursor is restored."""
    _, mirror = paths(config, path)
    operation = state['intent']['operation_id']
    uid = hashlib.sha256(operation.encode()).hexdigest()
    marker = mirror.with_name(mirror.name + '.effect-' + uid)
    try:
        fd = os.open(marker, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    except FileExistsError as error:
        raise ValueError('Reclaim already charged; reconcile the operation and subsequent budget') from error
    with os.fdopen(fd,'wb') as stream:
        stream.write(json.dumps({'operation':operation,'actions':state['actions'],
                                 'requested_bytes':state['requested_bytes']}).encode())
        stream.flush()
        os.fsync(stream.fileno())
    directory = os.open(marker.parent,os.O_RDONLY|os.O_DIRECTORY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)
