#!/usr/bin/env python3
"""Fresh SSH owner decisions for a pinned receiver registration; no cached ALLOW."""
import json
import math
import os
from pathlib import Path
import re
import secrets
import shlex
import time

try:
    from . import p2p_snapshot_owner as owner, p2p_release as release
    from .placement import require
    from .rebalance_corpus import read_bytes
    from .rebalance_canonical import _bounded_run
except ImportError:
    import p2p_snapshot_owner as owner
    import p2p_release as release
    from placement import require
    from rebalance_corpus import read_bytes
    from rebalance_canonical import _bounded_run

SCHEMA = 'omc-snapshot-owner-ssh/2'
FIELDS = {'schema', 'ssh_alias', 'binary_path', 'binary_sha256', 'policy_directory',
          'owner_uid', 'requester_uid', 'timeout_seconds', 'dw_public_key', 'signing_key'}


def registration(path):
    path = Path(path).absolute()
    raw = read_bytes(path, limit=8192)
    info = path.stat()
    require(info.st_uid == os.geteuid() and info.st_nlink == 1 and info.st_mode & 0o077 == 0,
            'Owner registration must be a private current-user file')
    value = json.loads(raw)
    require(type(value) is dict and set(value) == FIELDS and value['schema'] == SCHEMA, 'Owner registration schema')
    require(type(value['ssh_alias']) is str and re.fullmatch('[A-Za-z0-9][A-Za-z0-9._-]{0,127}', value['ssh_alias']),
            'Explicit SSH alias required')
    for key in ('binary_path', 'policy_directory', 'dw_public_key', 'signing_key'):
        item = value[key]
        require(type(item) is str and item.startswith('/') and len(item) <= 1024 and
                str(Path(item)) == item and '..' not in Path(item).parts and '\x00' not in item,
                'Direct absolute remote path required')
    require(type(value['binary_sha256']) is str and re.fullmatch('[0-9a-f]{64}', value['binary_sha256']), 'Owner binary pin')
    for key in ('owner_uid', 'requester_uid'):
        require(type(value[key]) is int and 0 <= value[key] < 2**32, 'Owner registration Unix uid')
    require(type(value['timeout_seconds']) is int and 1 <= value['timeout_seconds'] <= 15, 'Owner timeout bound')
    return {'path': str(path), 'sha256': owner.sha(raw)}, value


class Authority:
    def __init__(self, binding, *, runner=_bounded_run, clock=time.time):
        require(type(binding) is dict and set(binding) == {'path', 'sha256'}, 'Owner registration binding')
        self.binding, self.config = registration(binding['path'])
        require(self.binding == binding, 'Owner registration changed')
        self.runner, self.clock = runner, clock

    def unchanged(self):
        binding, value = registration(self.binding['path'])
        require(binding == self.binding and value == self.config, 'Owner registration changed')

    def check(self, selection, question, phase):
        self.unchanged()
        config = self.config
        request = {'schema': owner.REQUEST, 'scope': owner.SCOPE,
                   'snapshot': {key: selection[key] for key in owner.PIN_FIELDS},
                   'question': question, 'phase': phase, 'nonce': secrets.token_hex(32),
                   'issued_at': int(self.clock()), 'expires_at': int(self.clock()) + 30}
        raw = owner.encoded(request)
        require(len(raw) <= 4096, 'Owner request bound')
        signature = release.sign(raw, config['signing_key'])
        command = shlex.join([config['binary_path'], 'check', '--directory', config['policy_directory'],
                              '--owner-uid', str(config['owner_uid']), '--expected-sha256', config['binary_sha256'],
                              '--dw-public-key', config['dw_public_key'], '--signature-hex', signature.hex(),
                              '--request-hex', raw.hex()])
        argv = ['ssh', '-o', 'BatchMode=yes', '-o', 'StrictHostKeyChecking=yes', '-o', 'ConnectionAttempts=1',
                '-o', 'ConnectTimeout=5', '-o', 'ControlMaster=no', '-o', 'ControlPath=none',
                config['ssh_alias'], command]
        started = self.clock()
        result = self.runner(argv, cwd=Path(self.binding['path']).parent, timeout=config['timeout_seconds'], env=dict(os.environ))
        finished = self.clock()
        require(result.returncode == 0 and len(result.stdout) <= 16384, 'Owner unavailable or refused; no cache fallback')
        value = json.loads(result.stdout)
        expected = {'schema', 'scope', 'status', 'reason', 'request_sha256', 'nonce', 'phase', 'policy_sha256',
                    'policy_revision', 'owner_uid', 'requester_uid', 'checked_at', 'expires_at', 'execution_authority'}
        require(type(value) is dict and set(value) == expected and value['schema'] == owner.DECISION and
                value['scope'] == owner.SCOPE and value['execution_authority'] == 'NOT_GRANTED', 'Owner decision schema')
        require(value['status'] == 'ALLOW' and value['reason'] is None, 'Owner denied: ' + str(value.get('reason')))
        require(value['request_sha256'] == owner.sha(raw) and value['nonce'] == request['nonce'] and
                value['phase'] == phase, 'Owner decision request mismatch')
        require(value['owner_uid'] == config['owner_uid'] and value['requester_uid'] == config['requester_uid'],
                'Owner decision principal mismatch')
        require(type(value['policy_revision']) is int and 0 < value['policy_revision'] < 2**53 and
                type(value['policy_sha256']) is str and re.fullmatch('[0-9a-f]{64}', value['policy_sha256']), 'Owner policy identity')
        require(all(type(x) in (int, float) and math.isfinite(x) for x in
                    (started, finished, value['checked_at'], value['expires_at'])) and
                started <= finished and started - 5 <= value['checked_at'] <= finished + 5 and
                finished - started <= config['timeout_seconds'] + 1 and
                value['expires_at'] > max(value['checked_at'], finished + 5), 'Owner decision time invalid or near expiry')
        self.unchanged()
        return value

    @staticmethod
    def same_policy(before, after):
        require(all(before[key] == after[key] for key in ('policy_revision', 'policy_sha256', 'owner_uid', 'requester_uid')),
                'Owner policy changed during read')
