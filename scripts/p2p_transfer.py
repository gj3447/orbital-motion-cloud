#!/usr/bin/env python3
"""Stage immutable blobs over libp2p, then use the existing workload owner gates.

The declaration and peer ID must come from a trusted channel. SHA-256 detects
changed bytes; neither this transport nor a bundle digest grants job admission.
"""
import argparse
import copy
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile

try:
    from .resource_judgment import verdict
    from .placement import Refused, canonical, digest, require
    from .rebalance_corpus import MAX_BYTES, read_bytes
    from .rebalance_workload_evidence import validate_bundle
    from . import rebalance_workload
except ImportError:
    from resource_judgment import verdict
    from placement import Refused, canonical, digest, require
    from rebalance_corpus import MAX_BYTES, read_bytes
    from rebalance_workload_evidence import validate_bundle
    import rebalance_workload

DEFAULT_BINARY = Path(__file__).resolve().parents[1] / '.local/bin/omc-p2p'


def pin(sha256, size):
    require(isinstance(sha256, str) and re.fullmatch(r'[0-9a-f]{64}', sha256), 'Invalid blob SHA-256')
    require(type(size) is int and 0 < size <= MAX_BYTES, 'Blob must be 1..4 MiB')


def verify(raw, sha256, size):
    pin(sha256, size)
    length_matches = len(raw) == size
    require(verdict('p2p', {'length_matches': length_matches,
                            'hash_matches': length_matches and hashlib.sha256(raw).hexdigest() == sha256}) == 'VERIFIED',
            'Received blob pin mismatch')


def destination(path):
    path = Path(path).absolute()
    require(path.resolve() == path and not path.is_symlink(), 'Direct non-symlink destination required')
    require(path.parent.is_dir(), 'Destination parent must already exist')
    return path


def publish(path, raw):
    """Publish complete verified bytes without replacing a conflicting file."""
    path = destination(path)
    require(0 < len(raw) <= MAX_BYTES, 'Publication exceeds byte bound')
    if path.exists():
        require(read_bytes(path) == raw, 'Immutable destination collision')
        return
    fd, temporary = tempfile.mkstemp(prefix='.' + path.name + '.', dir=path.parent)
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        try:
            os.link(temporary, path, follow_symlinks=False)
        except FileExistsError:
            require(read_bytes(path) == raw, 'Immutable destination collision')
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        os.unlink(temporary)


def executable(binary):
    path = Path(binary).absolute()
    require(path.resolve() == path and path.is_file() and os.access(path, os.X_OK),
            'Build the native omc-p2p executable first; direct executable path required')
    return str(path)


def fetch(*, binary, identity, peer, address, sha256, size, output, timeout=30):
    pin(sha256, size)
    require(type(timeout) is int and 1 <= timeout <= 300, 'Fetch timeout must be 1..300 seconds')
    path = destination(output)
    receipt = {'schema': 'omc-p2p-transfer/1', 'transport': 'libp2p-tcp-noise-yamux',
               'sha256': sha256, 'size_bytes': size, 'path': str(path),
               'requested_peer': peer, 'requested_address': address}
    if path.exists():
        verify(read_bytes(path), sha256, size)
        return {**receipt, 'status': 'CACHE_VERIFIED', 'peer_authenticated_this_call': False}
    result = subprocess.run([
        executable(binary), 'fetch', '--identity', str(Path(identity).absolute()),
        '--peer', peer, '--address', address, '--sha256', sha256, '--size', str(size),
        '--timeout', str(timeout),
    ], input=b'', stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout + 3, check=False)
    require(result.returncode == 0, 'P2P fetch failed: ' + result.stderr[:2048].decode('utf-8', errors='replace'))
    verify(result.stdout, sha256, size)
    publish(path, result.stdout)
    return {**receipt, 'status': 'RECEIVED_VERIFIED', 'peer_authenticated_this_call': True}


def stage(bundle, *, input_out, bundle_out, **transport):
    """Receive and rebind a trusted declaration without needing the sender path."""
    require(isinstance(bundle, dict), 'Workload declaration required')
    require(len(canonical(bundle)) <= MAX_BYTES, 'Workload declaration exceeds bound')
    require(bundle.get('bundle_digest') == digest({k: v for k, v in bundle.items() if k != 'bundle_digest'}),
            'Original workload declaration digest mismatch')
    source = bundle.get('input')
    require(isinstance(source, dict), 'Input pin required')
    require(destination(input_out) != destination(bundle_out), 'Input and bundle destinations must differ')
    transfer = fetch(sha256=source.get('sha256'), size=source.get('size_bytes'), output=input_out, **transport)
    # Validate the original declaration, including expected results and source
    # identities, against the received bytes BEFORE rebinding its path/digest.
    validate_bundle(bundle, input_path=transfer['path'])
    bound = copy.deepcopy(bundle)
    bound['input']['path'] = transfer['path']
    bound.pop('bundle_digest')
    bound['bundle_digest'] = digest(bound)
    validate_bundle(bound)
    publish(bundle_out, canonical(bound) + b'\n')
    return bound, transfer


def run(bundle, *, owner, operation, key, input_out, bundle_out, **transport):
    bound, transfer = stage(bundle, input_out=input_out, bundle_out=bundle_out, **transport)
    result = rebalance_workload.run(owner, operation, bound, key)
    return {'schema': 'omc-p2p-workload-run/1', 'transfer': transfer,
            'bundle_path': str(Path(bundle_out).absolute()), 'bundle_digest': bound['bundle_digest'],
            'workload': result}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--binary', default=str(DEFAULT_BINARY))
    sub = parser.add_subparsers(dest='command', required=True)
    for command in ('keygen', 'peer-id'):
        p = sub.add_parser(command)
        p.add_argument('--identity', required=True)
    p = sub.add_parser('serve', help='Serve one explicitly selected file to an allowlisted peer')
    for name in ('identity', 'allow-peer', 'input'):
        p.add_argument('--' + name, required=True)
    p.add_argument('--listen', default='/ip4/127.0.0.1/tcp/0')
    p.add_argument('--timeout', type=int, default=60)
    p.add_argument('--max-transfers', type=int, default=1)
    for command in ('fetch', 'stage', 'run'):
        p = sub.add_parser(command)
        for name in ('identity', 'peer', 'address'):
            p.add_argument('--' + name, required=True)
        p.add_argument('--timeout', type=int, default=30)
        if command == 'fetch':
            p.add_argument('--sha256', required=True)
            p.add_argument('--size', type=int, required=True)
            p.add_argument('--out', required=True)
        else:
            for name in ('bundle', 'input-out', 'bundle-out'):
                p.add_argument('--' + name, required=True)
        if command == 'run':
            for name in ('owner', 'operation', 'key'):
                p.add_argument('--' + name, required=True)
    args = parser.parse_args(argv)
    try:
        if args.command in ('keygen', 'peer-id'):
            return subprocess.run([executable(args.binary), args.command, '--identity',
                                   str(Path(args.identity).absolute())], timeout=5, check=False).returncode
        if args.command == 'serve':
            require(1 <= args.timeout <= 3600 and 1 <= args.max_transfers <= 32, 'Provider lifetime/request limit invalid')
            raw = read_bytes(args.input)
            require(raw, 'Empty blob')
            return subprocess.run([
                executable(args.binary), 'serve', '--identity', str(Path(args.identity).absolute()),
                '--allow-peer', args.allow_peer, '--listen', args.listen,
                '--sha256', hashlib.sha256(raw).hexdigest(), '--size', str(len(raw)),
                '--timeout', str(args.timeout), '--max-transfers', str(args.max_transfers),
            ], input=raw, timeout=args.timeout + 3, check=False).returncode
        transport = dict(binary=args.binary, identity=args.identity, peer=args.peer,
                         address=args.address, timeout=args.timeout)
        if args.command == 'fetch':
            result = fetch(sha256=args.sha256, size=args.size, output=args.out, **transport)
        else:
            bundle = json.loads(read_bytes(args.bundle))
            if args.command == 'stage':
                bound, receipt = stage(bundle, input_out=args.input_out, bundle_out=args.bundle_out, **transport)
                result = {'bundle_path': str(Path(args.bundle_out).absolute()),
                          'bundle_digest': bound['bundle_digest'], 'transfer': receipt}
            else:
                result = run(bundle, owner=args.owner, operation=args.operation, key=args.key,
                             input_out=args.input_out, bundle_out=args.bundle_out, **transport)
        print(json.dumps(result, ensure_ascii=False, allow_nan=False))
        return 0
    except (Refused, OSError, ValueError, KeyError, TypeError, subprocess.TimeoutExpired) as error:
        print(json.dumps({'status': 'BLOCKED', 'reason': str(error)}, ensure_ascii=False))
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
