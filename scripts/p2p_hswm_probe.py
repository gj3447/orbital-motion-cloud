#!/usr/bin/env python3
"""Bounded experiment: transport an existing native HSWM research snapshot.

The receiver reads sources only from a fresh directory, while trusting its local
HSWM runtime and OMC validator. Each offered archive is independently hash pinned
to distinguish transport integrity from source, journal and content validation.
"""
import argparse
import base64
import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import platform
import selectors
import stat
import subprocess
import tempfile
import time
import zipfile

try:
    from .p2p_transfer import fetch, publish
    from .rebalance_corpus import read_bytes
    from .placement import Refused, require
except ImportError:
    from p2p_transfer import fetch, publish
    from rebalance_corpus import read_bytes
    from placement import Refused, require

ROOT = Path(__file__).resolve().parents[1]
BUNDLE = {'content.json', 'schema.json', 'state.json', 'genesis.json', 'tail.json',
          'envelopes.json', 'native.nq', 'native-projection.json', 'content-view.nq'}
MAX_ARCHIVE = 4 << 20
MAX_EXPANDED = 8 << 20


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def encoded(value):
    # Match the existing JavaScript content digest (insertion order, no spaces).
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'), allow_nan=False).encode()


def safe_name(name):
    require(isinstance(name, str) and name and '\\' not in name and '\x00' not in name,
            'Invalid archive path')
    path = PurePosixPath(name)
    require(not path.is_absolute() and str(path) == name and all(p not in ('.', '..', '') for p in path.parts),
            'Archive path escapes root')
    return name


def source_paths(model):
    require(model.get('schema') == 'omc-agent-cloud-research/1', 'Unknown content model')
    require(isinstance(model.get('nodes'), list) and 0 < len(model['nodes']) <= 64, 'Model node bound')
    paths = set()
    for node in model['nodes']:
        if node['type'] == 'SOURCE':
            paths.add(safe_name(node['path']))
            for item in node.get('files', []):
                paths.add(safe_name(item['path']))
    require(len(paths) <= 100, 'Source inventory bound')
    return paths


def pack(files):
    """Standard ZIP, deterministic member metadata; no executable archive hooks."""
    require(len(files) <= 128 and sum(map(len, files.values())) <= MAX_EXPANDED, 'Archive budget')
    out = io.BytesIO()
    with zipfile.ZipFile(out, 'w', compression=zipfile.ZIP_DEFLATED) as archive:
        for name, raw in sorted(files.items()):
            safe_name(name)
            require(len(raw) <= MAX_ARCHIVE, 'Member exceeds bound')
            info = zipfile.ZipInfo(name, date_time=(2026, 10, 18, 0, 0, 0))
            info.external_attr = (stat.S_IFREG | 0o600) << 16
            info.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(info, raw)
    require(len(out.getvalue()) <= MAX_ARCHIVE, 'Archive exceeds transport bound')
    return out.getvalue()


def unpack(raw, destination, expected_model):
    """Validate the complete inventory before writing into a new isolated root."""
    require(len(raw) <= MAX_ARCHIVE, 'Archive exceeds transport bound')
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        infos = archive.infolist()
        require(0 < len(infos) <= 128, 'Archive member count')
        require(sum(i.file_size for i in infos) <= MAX_EXPANDED, 'Expanded archive budget')
        names = [safe_name(i.filename) for i in infos]
        require(len(set(names)) == len(names), 'Duplicate archive member')
        for info in infos:
            require(not info.is_dir() and not info.flag_bits & 1 and
                    stat.S_IFMT(info.external_attr >> 16) in (0, stat.S_IFREG) and
                    info.compress_type in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED) and
                    0 <= info.file_size <= MAX_ARCHIVE, 'Unsupported archive member')
        require('bundle/content.json' in names, 'Missing content model')
        model_bytes = archive.read('bundle/content.json')
        require(sha(model_bytes) == expected_model, 'Selected model digest mismatch')
        model = json.loads(model_bytes)
        expected = {'bundle/' + n for n in BUNDLE} | {'sources/' + n for n in source_paths(model)}
        require(set(names) == expected, 'Archive source/bundle inventory mismatch')
        files = {info.filename: archive.read(info) for info in infos}
    target = Path(destination).absolute()
    require(target.resolve() == target, 'Direct receiver root required')
    target.mkdir(mode=0o700)  # No existing directory or symlink may be overwritten.
    for name, data in files.items():
        path = target / name
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        with path.open('xb') as stream:
            os.chmod(path, 0o600)
            stream.write(data)
    return model


def node(*args, check=True):
    result = subprocess.run(['node', '--max-old-space-size=512', str(ROOT / 'scripts/agent_cloud_research.mjs'), *map(str, args)],
                            capture_output=True, timeout=90, cwd=ROOT)
    if check:
        require(result.returncode == 0, (result.stderr + result.stdout)[:2000].decode(errors='replace'))
    return result


def native_pins():
    runtime = ROOT.parent / 'HSWM/src/hswm/effect-runtime'
    names = ['canonical-atom-v2-domain', 'canonical-atom-v2-state-journal', 'canonical-atom-v2-content',
             'canonical-atom-v2-content-bound', 'canonical-atom-v2-rdf-projection',
             'canonical-atom-v2-schema', 'native-kg-standards']
    return {str(Path('dist') / (name + '.js')): sha((runtime / 'dist' / (name + '.js')).read_bytes()) for name in names}


def trial(raw, work, binary, identities):
    provider = subprocess.Popen([
        str(binary), 'serve', '--identity', str(identities['server'][0]), '--allow-peer', identities['client'][1],
        '--sha256', sha(raw), '--size', str(len(raw)), '--timeout', '15',
    ], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    start = time.monotonic_ns()
    try:
        provider.stdin.write(raw)
        provider.stdin.close()
        with selectors.DefaultSelector() as ready:
            ready.register(provider.stdout, selectors.EVENT_READ)
            require(ready.select(5), 'Provider did not become ready')
            message = json.loads(provider.stdout.readline())
        receipt = fetch(binary=binary, identity=identities['client'][0], peer=identities['server'][1],
                        address=message['address'], sha256=sha(raw), size=len(raw), output=work / 'received.zip', timeout=10)
        require(provider.wait(timeout=5) == 0, 'Provider did not finish')
        require(receipt['status'] == 'RECEIVED_VERIFIED', 'Trial must use a fresh transfer')
        return read_bytes(work / 'received.zip'), (time.monotonic_ns() - start) / 1e6
    finally:
        if provider.poll() is None:
            provider.terminate()
        provider.wait(timeout=5)
        provider.stdout.close()
        provider.stderr.close()


def run(model_path, binary):
    require(Path(binary).is_file(), 'Build omc-p2p first')
    model_raw = read_bytes(model_path)
    model = json.loads(model_raw)
    files = {'sources/' + p: read_bytes(ROOT / p) for p in source_paths(model)}
    runtime = native_pins()
    compiler = ROOT / 'scripts/agent_cloud_research.mjs'
    compiler_sha = sha(compiler.read_bytes())
    with tempfile.TemporaryDirectory(prefix='omc-hswm-p2p-') as temporary:
        work = Path(temporary)
        exported = json.loads(node('export', '--model', model_path, '--output-dir', work / 'sender').stdout)
        files.update({'bundle/' + p: read_bytes(work / 'sender' / p) for p in BUNDLE})
        model_digest = sha(files['bundle/content.json'])
        identities = {}
        for name in ('server', 'client'):
            key = work / (name + '.key')
            result = subprocess.run([str(binary), 'keygen', '--identity', str(key)], capture_output=True, check=True, timeout=5)
            identities[name] = key, json.loads(result.stdout)['peer_id']
        source = {'project': 'omc-p2p-hswm', 'file': 'scripts/agent_cloud_research.mjs', 'sha256': compiler_sha}
        cases = []

        def add(identifier, mutate=None, expected='PASS', reason=None, pin_original=False):
            entries = dict(files)
            if mutate:
                mutate(entries)
            cases.append((identifier, entries, expected, reason, model_digest if pin_original else sha(entries['bundle/content.json'])))

        def edit_json(entries, path, change):
            value = json.loads(entries[path]); change(value); entries[path] = encoded(value)

        def bad_envelope(entries):
            values = json.loads(entries['bundle/envelopes.json'])
            body = json.loads(base64.urlsafe_b64decode(values[0] + '=' * (-len(values[0]) % 4)))
            body['responsibilityOwner'] = 'omcr:owner:forged'
            values[0] = base64.urlsafe_b64encode(encoded(body)).decode().rstrip('=')
            entries['bundle/envelopes.json'] = encoded(values)

        first_source = 'sources/' + sorted(source_paths(model))[0]
        add('intact-snapshot')
        add('source-mutated', lambda f: f.__setitem__(first_source, bytes([f[first_source][0] ^ 1]) + f[first_source][1:]), 'REJECTED', 'Source changed')
        add('source-omitted', lambda f: f.pop(first_source), 'REJECTED', 'inventory')
        add('journal-envelope-mutated', bad_envelope, 'REJECTED', 'ENVELOPE')
        add('ai-authority-promoted', lambda f: edit_json(f, 'bundle/content.json', lambda m: next(n for n in m['nodes'] if n['type'] == 'FINDING').update(authority='USER_PRIMARY')), 'REJECTED', 'authority')
        add('relation-roles-swapped', lambda f: edit_json(f, 'bundle/content.json', lambda m: next(n for n in m['nodes'] if n['type'] == 'RELATION')['participants'].reverse()), 'REJECTED', 'role')
        add('unselected-model', lambda f: edit_json(f, 'bundle/content.json', lambda m: m['nodes'][0].update(label='unselected revision')), 'REJECTED', 'Selected model', True)

        checks = []
        for identifier, entries, expected, reason, selection in cases:
            directory = work / identifier; directory.mkdir()
            archive = pack(entries)
            received, elapsed = trial(archive, directory, binary, identities)
            outcome, detail, native_result = 'PASS', '', None
            try:
                unpack(received, directory / 'receiver', selection)
                response = node('replay', '--output-dir', directory / 'receiver/bundle', '--source-root', directory / 'receiver/sources', check=False)
                native_result = json.loads(response.stdout or response.stderr)
                if response.returncode:
                    outcome, detail = 'REJECTED', native_result.get('reason', '')
                else:
                    require(native_result['persistedReplay'] == 'PASS' and native_result['atoms'] == exported['atoms'] and
                            native_result['questions'] == exported['questions'], 'Receiver answers differ')
            except Refused as error:
                outcome, detail = 'REJECTED', str(error)
            require(outcome == expected, identifier + ': unexpected ' + outcome)
            if reason:
                require(reason.lower() in detail.lower(), identifier + ': rejected for unexpected reason: ' + detail)
            checks.append({'id': identifier, 'result': 'PASS', 'observedOutcome': outcome,
                           'scope': 'LOCAL_TWO_PROCESS_SNAPSHOT_' + identifier.upper().replace('-', '_'),
                           'source': source, 'archiveSha256': sha(archive), 'archiveBytes': len(archive),
                           'transport': 'RECEIVED_VERIFIED', 'transferWallMs': elapsed,
                           'selectedModelSha256': selection, 'rejection': detail, 'nativeResult': native_result})
        require(native_pins() == runtime and sha(compiler.read_bytes()) == compiler_sha and read_bytes(model_path) == model_raw,
                'Runtime or input changed during probe')
        return {'schema': 'omc-p2p-hswm-probe/1', 'cloudEfficacy': 'NOT_EVALUATED',
                'recordedAt': __import__('datetime').datetime.now(__import__('datetime').timezone.utc).isoformat(),
                'runnerSha256': sha(Path(__file__).read_bytes()), 'sourceModel': str(Path(model_path).relative_to(ROOT)),
                'sourceModelFileSha256': sha(model_raw), 'sourceModelContentSha256': model_digest,
                'sourceFiles': len(source_paths(model)), 'sourceBytes': sum(len(v) for k, v in files.items() if k.startswith('sources/')),
                'nativeRuntime': {'checkoutCommit': subprocess.run(['git', '-C', str(ROOT.parent / 'HSWM'), 'rev-parse', 'HEAD'], capture_output=True, check=True).stdout.decode().strip(), 'modules': runtime},
                'environment': {'python': platform.python_version(), 'node': subprocess.run(['node', '--version'], capture_output=True, check=True).stdout.decode().strip(), 'platform': platform.platform(), 'transportBinarySha256': sha(Path(binary).read_bytes())},
                'checks': checks, 'limitations': ['One trial per case; loopback, separate processes, shared trusted runtime.',
                    'Each malformed offer has a newly pinned archive hash to isolate higher-layer rejection.',
                    'Malformed content cases also pin their proposed model; unselected-model retains the original model pin.',
                    'No WAN, multi-writer merge, revocation, live publication, LLM utility or learning evaluation.']}


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--model', default=str(ROOT / 'graph/opensource-validation.json'))
    p.add_argument('--binary', default=str(ROOT / '.local/bin/omc-p2p'))
    p.add_argument('--out', required=True)
    args = p.parse_args(argv)
    value = run(Path(args.model).absolute(), Path(args.binary).absolute())
    publish(args.out, encoded(value) + b'\n')
    print(json.dumps({'status': 'PASS', 'checks': len(value['checks']), 'observation': str(Path(args.out).absolute())}))


if __name__ == '__main__':
    main()
