#!/usr/bin/env python3
"""Prepare a bounded, byte-preserving OMC source audit for the shared owner.

Each source remains a separate record. This creates evaluation inputs, not new
canon or a placement change. Owner admission still occurs at dispatch time.
"""
import argparse
import copy
import hashlib
import json
import os
from pathlib import Path
import stat

try:
    from .placement import Refused, atomic, canonical, digest, load, require, safe_path
except ImportError:
    from placement import Refused, atomic, canonical, digest, load, require, safe_path

MAX_BYTES = 4 * 1024 * 1024
MAX_DOCUMENTS = 128


def read_bytes(path, limit=MAX_BYTES):
    path = Path(path).absolute()
    require(path.resolve() == path, 'Direct non-symlink input path required')
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        before = os.fstat(fd)
        require(stat.S_ISREG(before.st_mode) and before.st_size <= limit, 'Source exceeds regular file budget')
        with os.fdopen(fd, 'rb', closefd=False) as stream:
            raw = stream.read(limit + 1)
        after = os.fstat(fd)
        require(len(raw) <= limit, 'Source grew beyond budget')
        fields = ('st_dev', 'st_ino', 'st_size', 'st_mtime_ns', 'st_ctime_ns')
        require(all(getattr(before, k) == getattr(after, k) for k in fields), 'Source changed while reading')
        require(all(getattr(os.stat(path, follow_symlinks=False), k) == getattr(after, k) for k in fields),
                'Source path changed while reading')
        return raw
    finally:
        os.close(fd)


def build(root, sources):
    """Independently compute expected coverage; never import the owner's worker."""
    root = Path(root).absolute()
    require(isinstance(sources, list) and 0 < len(sources) <= MAX_DOCUMENTS, 'Source count budget')
    require(len(set(sources)) == len(sources), 'Duplicate source')
    rows, documents, coverage, distinct = [], [], hashlib.sha256(), set()
    chars = text_bytes = total = 0
    for source in sorted(sources):
        path = safe_path(root, source)
        raw = read_bytes(path)
        try:
            text = raw.decode('utf-8')
        except UnicodeDecodeError as error:
            raise Refused('Source must be UTF-8: ' + source) from error
        sha = hashlib.sha256(raw).hexdigest()
        uid, uri = 'omc:source:' + source, 'omc-source:/' + source
        require(len(uid) <= 512 and len(uri) <= 4096, 'Source identity budget')
        row = {'uid': uid, 'source_uri': uri, 'text': text, 'sha256': sha}
        encoded = canonical(row) + b'\n'
        total += len(encoded)
        require(total <= MAX_BYTES, 'Corpus exceeds 4 MiB budget')
        rows.append(encoded)
        documents.append({'uid': uid, 'source_uri': uri, 'sha256': sha, 'size_bytes': len(raw)})
        coverage.update(json.dumps([uid, uri, sha], ensure_ascii=False, separators=(',', ':')).encode() + b'\n')
        chars += len(text)
        text_bytes += len(raw)
        distinct.add(sha)
    expected = {'schema': 'research-corpus-audit/1', 'documents_verified': len(rows),
                'unique_source_digests': len(distinct), 'characters': chars, 'text_bytes': text_bytes,
                'coverage_sha256': coverage.hexdigest(),
                'scope': 'Pinned source byte integrity and corpus coverage, not semantic truth'}
    return b''.join(rows), documents, expected


def prepare(root, sources, semantic_context, input_path, data_mode='stream'):
    raw, documents, expected = build(root, sources)
    require(data_mode in ('stream', 'local', 'inline'), 'Unregistered data mode')
    require(data_mode != 'inline' or len(raw) <= 1 << 20, 'Remote corpus exceeds 1 MiB')
    require(isinstance(semantic_context, dict) and set(semantic_context) == {'usl_graph', 'hswm_read_set'},
            'Explicit semantic context required')
    require(semantic_context['usl_graph'].get('schema') == 'usl-resource-graph/v1', 'Native USL context required')
    path = Path(input_path).absolute()
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    require(path.resolve() == path, 'Direct corpus output required')
    if path.exists():
        require(read_bytes(path) == raw, 'Immutable corpus path collision')
    else:
        with path.open('xb') as stream:
            os.chmod(path, 0o600)
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    bundle = {'schema': 'omc-rebalance-workload-bundle/1', 'workload_uid': 'omc:workload:source-corpus-audit',
              'template': 'dgx-research-corpus-audit/v1' if data_mode == 'inline' else 'research-corpus-audit/v1', 'data_mode': data_mode,
              'input': {'path': str(path), 'sha256': hashlib.sha256(raw).hexdigest(), 'size_bytes': len(raw)},
              'semantic_context': copy.deepcopy(semantic_context), 'semantic_context_digest': digest(semantic_context),
              'source_documents': documents, 'expected_result': expected}
    bundle['bundle_digest'] = digest(bundle)
    return bundle


def bind(bundle, input_path, data_mode):
    """Bind a verified owner-approved copy, retaining original source identities."""
    try:
        from .rebalance_workload_evidence import validate_bundle
    except ImportError:
        from rebalance_workload_evidence import validate_bundle
    validate_bundle(bundle)
    require(data_mode in ('stream', 'local', 'inline'), 'Unregistered data mode')
    path = Path(input_path).absolute()
    raw = read_bytes(path)
    require(len(raw) == bundle['input']['size_bytes'] and hashlib.sha256(raw).hexdigest() == bundle['input']['sha256'],
            'Copied corpus differs from registered input')
    result = copy.deepcopy(bundle)
    result['input']['path'] = str(path)
    result['data_mode'] = data_mode
    result['template'] = 'dgx-research-corpus-audit/v1' if data_mode == 'inline' else 'research-corpus-audit/v1'
    result.pop('bundle_digest')
    result['bundle_digest'] = digest(result)
    validate_bundle(result)
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='command', required=True)
    p = sub.add_parser('prepare')
    p.add_argument('--root', required=True)
    p.add_argument('--source', action='append', required=True)
    p.add_argument('--state', required=True, help='Existing state with native semantic_context')
    p.add_argument('--input-out', required=True)
    p.add_argument('--out', required=True)
    p = sub.add_parser('bind')
    p.add_argument('--bundle', required=True)
    p.add_argument('--input', required=True)
    p.add_argument('--data-mode', choices=('stream', 'local', 'inline'), required=True)
    p.add_argument('--out', required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == 'prepare':
            result = prepare(args.root, args.source, load(args.state)['semantic_context'], args.input_out)
        else:
            result = bind(load(args.bundle), args.input, args.data_mode)
        atomic(args.out, result)
        print(json.dumps({'bundle_digest': result['bundle_digest'], 'input': result['input'],
                          'documents': len(result['source_documents']), 'data_mode': result['data_mode']}))
        return 0
    except (Refused, OSError, ValueError, KeyError) as error:
        parser.error(str(error))


if __name__ == '__main__':
    raise SystemExit(main())
