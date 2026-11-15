#!/usr/bin/env python3
"""Owner-local, exact-scope snapshot query policy. Standard library only.

DW-local reference policy writer; never deploy this source to METAHUMO.
Remote checks require the native binary and a DW signature.
Run grant/revoke as the policy writer. Run check under an authenticated Unix
login (e.g. SSH); requester identity is the OS uid, never a request field.
This CLI is not a canonical HSWM Permit or a generic execution authorizer.
"""
import argparse
import base64
from contextlib import contextmanager
import fcntl
import hashlib
import json
import math
import os
from pathlib import Path
import re
import stat
import sys
import tempfile
import time

SCOPE = 'OMC_RESEARCH_SNAPSHOT_QUERY'
POLICY = 'omc-snapshot-owner-policy/1'
REQUEST = 'omc-snapshot-use-request/2'
DECISION = 'omc-snapshot-use-decision/1'
PIN_FIELDS = {'archive_sha256', 'size_bytes', 'model_sha256', 'peer_id'}
LIMIT = 16384


def require(ok, message):
    if not ok:
        raise ValueError(message)


def encoded(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def pins(value):
    require(type(value) is dict and set(value) == PIN_FIELDS, 'Snapshot pin fields')
    for name in ('archive_sha256', 'model_sha256'):
        require(type(value[name]) is str and re.fullmatch('[0-9a-f]{64}', value[name]), 'Snapshot SHA invalid')
    require(type(value['size_bytes']) is int and 0 < value['size_bytes'] <= 4 << 20, 'Snapshot size invalid')
    require(type(value['peer_id']) is str and re.fullmatch('[A-Za-z0-9]{1,128}', value['peer_id']), 'Peer invalid')


def revision(value):
    require(type(value) is int and 0 <= value < 2**53 - 1, 'Policy revision invalid')


def validate(policy):
    require(type(policy) is dict and set(policy) == {'schema', 'scope', 'revision', 'enabled', 'requester_uid',
            'snapshot', 'questions', 'not_before', 'expires_at'} and policy['schema'] == POLICY and
            policy['scope'] == SCOPE, 'Owner policy schema')
    revision(policy['revision'])
    require(policy['revision'] > 0 and type(policy['enabled']) is bool, 'Policy state invalid')
    require(type(policy['requester_uid']) is int and 0 <= policy['requester_uid'] < 2**32, 'Requester uid invalid')
    pins(policy['snapshot'])
    questions = policy['questions']
    require(type(questions) is list and 1 <= len(questions) <= 32 and
            all(type(x) is str and 0 < len(x) <= 256 for x in questions) and
            len(set(questions)) == len(questions), 'Explicit unique question IDs required')
    require(type(policy['not_before']) is int and type(policy['expires_at']) is int and
            0 < policy['not_before'] < policy['expires_at'] <= policy['not_before'] + 3600, 'Policy lifetime invalid')
    return policy


def _file(path, owner_uid, *, directory=False):
    require(path.is_absolute() and path.resolve() == path and not path.is_symlink(), 'Direct owner path required')
    info = path.stat()
    require((stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode)) and
            info.st_uid == owner_uid and info.st_mode & 0o022 == 0, 'Owner path permissions invalid')
    if not directory:
        require(info.st_nlink == 1, 'Owner policy hard links forbidden')
    return info


def _read(path, owner_uid):
    _file(path, owner_uid)
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        before = os.fstat(fd)
        require(before.st_size <= LIMIT and stat.S_ISREG(before.st_mode), 'Owner policy file bound')
        raw = os.read(fd, LIMIT + 1)
        fields = ('st_dev', 'st_ino', 'st_size', 'st_mtime_ns', 'st_ctime_ns')
        require(len(raw) <= LIMIT and all(getattr(info, key) == getattr(before, key)
                for info in (os.fstat(fd), path.stat()) for key in fields), 'Owner policy changed during read')
        return raw, validate(json.loads(raw))
    finally:
        os.close(fd)


@contextmanager
def locked(directory, owner_uid, *, write=False):
    root = Path(directory).absolute()
    _file(root, owner_uid, directory=True)
    lock = root / '.lock'
    if write:
        require(os.getuid() == owner_uid, 'Only the policy owner may write')
        fd = os.open(lock, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o644)
    else:
        fd = os.open(lock, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        _file(lock, owner_uid)
        try:
            fcntl.flock(fd, (fcntl.LOCK_EX if write else fcntl.LOCK_SH) | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise ValueError('Owner policy busy') from error
        yield root / 'policy.json'
    finally:
        os.close(fd)


def _publish(path, value):
    fd, temporary = tempfile.mkstemp(prefix='.policy-', dir=path.parent)
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(encoded(value) + b'\n')
            stream.flush()
            os.fchmod(stream.fileno(), 0o644)
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        Path(temporary).unlink(missing_ok=True)


def grant(directory, expected_revision, snapshot, questions, requester_uid, ttl_seconds=900, *, clock=time.time):
    revision(expected_revision)
    require(type(ttl_seconds) is int and 1 <= ttl_seconds <= 3600, 'TTL must be 1..3600')
    root = Path(directory).absolute()
    require(root.resolve() == root and not root.is_symlink(), 'Direct policy directory required')
    root.mkdir(mode=0o755, exist_ok=True)
    now = int(clock())
    value = validate({'schema': POLICY, 'scope': SCOPE, 'revision': expected_revision + 1, 'enabled': True,
                      'requester_uid': requester_uid, 'snapshot': snapshot, 'questions': questions,
                      'not_before': now, 'expires_at': now + ttl_seconds})
    with locked(root, os.getuid(), write=True) as path:
        current = _read(path, os.getuid())[1]['revision'] if path.exists() or path.is_symlink() else 0
        require(current == expected_revision, 'Owner policy revision changed')
        _publish(path, value)
    return value


def revoke(directory, expected_revision):
    revision(expected_revision)
    with locked(directory, os.getuid(), write=True) as path:
        value = _read(path, os.getuid())[1]
        require(value['revision'] == expected_revision, 'Owner policy revision changed')
        value.update(enabled=False, revision=expected_revision + 1)
        _publish(path, validate(value))
    return value


def check(directory, owner_uid, request, *, clock=time.time):
    require(type(request) is dict and set(request) == {'schema', 'scope', 'snapshot', 'question', 'nonce', 'phase', 'issued_at', 'expires_at'} and
            request['schema'] == REQUEST and request['scope'] == SCOPE and
            request['phase'] in ('BEFORE_READ', 'BEFORE_RELEASE') and
            type(request['nonce']) is str and re.fullmatch('[0-9a-f]{64}', request['nonce']), 'Use request schema')
    pins(request['snapshot'])
    require(type(request['question']) is str and 0 < len(request['question']) <= 256, 'Question invalid')
    with locked(directory, owner_uid) as path:
        raw, policy = _read(path, owner_uid)
        now = clock()
        require(type(now) in (int, float) and math.isfinite(now), 'Owner clock invalid')
        require(type(request['issued_at']) is int and type(request['expires_at']) is int and
                0 < request['expires_at'] - request['issued_at'] <= 30 and
                request['issued_at'] <= now + 5 and now < request['expires_at'], 'DW request expired or invalid time')
        reason = ('REVOKED' if not policy['enabled'] else
                  'PRINCIPAL_MISMATCH' if os.getuid() != policy['requester_uid'] else
                  'NOT_CURRENT' if not policy['not_before'] <= now < policy['expires_at'] else
                  'SNAPSHOT_MISMATCH' if request['snapshot'] != policy['snapshot'] else
                  'QUESTION_DENIED' if request['question'] not in policy['questions'] else None)
        return {'schema': DECISION, 'scope': SCOPE, 'status': 'DENY' if reason else 'ALLOW', 'reason': reason,
                'request_sha256': sha(encoded(request)), 'nonce': request['nonce'], 'phase': request['phase'],
                'policy_sha256': sha(raw), 'policy_revision': policy['revision'], 'owner_uid': owner_uid,
                'requester_uid': os.getuid(), 'checked_at': now, 'expires_at': policy['expires_at'],
                'execution_authority': 'NOT_GRANTED'}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='command', required=True)
    for name in ('grant', 'revoke', 'check'):
        p = sub.add_parser(name)
        p.add_argument('--directory', required=True)
        if name == 'check':
            p.add_argument('--owner-uid', type=int, required=True)
            p.add_argument('--request-base64', required=True)
        else:
            p.add_argument('--expected-revision', type=int, required=True)
        if name == 'grant':
            p.add_argument('--requester-uid', type=int, required=True)
            p.add_argument('--ttl-seconds', type=int, default=900)
            p.add_argument('--question', action='append', required=True)
            for field in ('archive-sha256', 'model-sha256', 'peer-id'):
                p.add_argument('--' + field, required=True)
            p.add_argument('--size-bytes', type=int, required=True)
    a = parser.parse_args(argv)
    try:
        if a.command == 'grant':
            result = grant(a.directory, a.expected_revision, {k: getattr(a, k) for k in PIN_FIELDS},
                           a.question, a.requester_uid, a.ttl_seconds)
        elif a.command == 'revoke':
            result = revoke(a.directory, a.expected_revision)
        else:
            require(len(a.request_base64) <= LIMIT, 'Request bound')
            result = check(a.directory, a.owner_uid, json.loads(base64.b64decode(a.request_base64, validate=True)))
        print(json.dumps(result, allow_nan=False))
        return 0
    except (OSError, ValueError, KeyError, TypeError) as error:
        print(json.dumps({'status': 'DENY', 'reason': str(error)}))
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
