#!/usr/bin/env python3
"""Fetch and verify full source trees at the research graph's pinned commits.

The existing graph is the only revision lock. Checkouts are regenerable bulk
artifacts, not source files owned by OMC. No upstream setup/build code is run.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_ROOT = ROOT / '.local/opensource-validation/checkouts'


def git(path, *args):
    env = dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM='1',
               GIT_TERMINAL_PROMPT='0', GIT_LFS_SKIP_SMUDGE='1')
    # The managed NFS volume maps client-created files to its anonymous UID.
    # Trust only this explicitly selected checkout for this invocation; do not
    # change global Git configuration or trust unrelated repositories.
    command = ['git', '-c', 'safe.directory=' + str(Path(path).resolve()),
               '-c', 'core.hooksPath=' + os.devnull,
               '-c', 'protocol.file.allow=never', '-c', 'protocol.ext.allow=never',
               '-C', str(path), *args]
    result = subprocess.run(command, env=env, capture_output=True, timeout=240)
    if result.returncode:
        raise RuntimeError(f'git {args[0]} failed in {path}: {result.stderr.decode(errors="replace")}')
    return result.stdout.decode()


def sources():
    model = json.loads((ROOT / 'graph/opensource-validation.json').read_text())
    result = [n for n in model['nodes'] if n.get('origin') == 'EXTERNAL_PRIMARY']
    assert 0 < len(result) <= 16
    assert len({n['project'] for n in result}) == len(result)
    for source in result:
        assert re.fullmatch(r'[a-z0-9-]+', source['project'])
        assert re.fullmatch(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+', source['label'])
        assert re.fullmatch(r'[0-9a-f]{40}', source['commit'])
    return result


def verify(path, source):
    if not (path / '.git').exists():
        raise RuntimeError(f'NOT_HYDRATED: {path}')
    assert Path(git(path, 'rev-parse', '--show-toplevel').strip()).resolve() == path.resolve()
    assert git(path, 'rev-parse', 'HEAD').strip() == source['commit'], 'Checkout revision differs'
    assert git(path, 'remote', 'get-url', 'origin').strip() == f'https://github.com/{source["label"]}.git', 'Remote differs'
    assert not git(path, 'status', '--porcelain', '--untracked-files=all').strip(), 'Checkout has local changes; preserve and review them'
    git(path, 'fsck', '--full', '--no-reflogs')
    entries = git(path, 'ls-tree', '-r', '-z', 'HEAD').split('\0')
    tracked = [entry for entry in entries if entry]
    submodules = [entry.split('\t', 1)[1] for entry in tracked if entry.startswith('160000 ')]
    for pin in source['files']:
        candidate = (path / pin['upstreamPath']).resolve()
        assert candidate.is_relative_to(path.resolve()), 'Pinned source path escapes checkout'
        raw = candidate.read_bytes()
        assert len(raw) == pin['bytes'] and hashlib.sha256(raw).hexdigest() == pin['sha256'], f'Source pin differs: {pin["upstreamPath"]}'
    for line in git(path, 'submodule', 'status', '--recursive').splitlines():
        assert line.startswith(' '), f'Submodule missing or mismatched: {line}'
    lfs = []
    for entry in tracked:
        mode, _, _ = entry.split('\t', 1)[0].split(' ')
        if mode not in ('100644', '100755'):
            continue
        name = entry.split('\t', 1)[1]
        with (path / name).open('rb') as stream:
            if stream.read(43).startswith(b'version https://git-lfs.github.com/spec/v1'):
                lfs.append(name)
    assert not lfs, f'LFS content is not hydrated: {lfs}'
    return {'project': source['project'], 'sourceUid': source['uid'], 'commit': source['commit'],
            'tree': git(path, 'rev-parse', 'HEAD^{tree}').strip(), 'path': str(path.resolve()),
            'trackedFiles': len(tracked) - len(submodules), 'submodules': submodules,
            'checkedResearchPins': len(source['files']), 'status': 'VERIFIED',
            'history': 'SHALLOW_PINNED_COMMIT', 'execution': 'NOT_INSTALLED_OR_RUN'}


def fetch(root, source):
    destination = root / source['project']
    if destination.exists() or destination.is_symlink():
        return verify(destination, source)  # Never reset or replace local changes.
    temporary = Path(tempfile.mkdtemp(prefix='.' + source['project'] + '-', dir=root))
    git(temporary, 'init', '--quiet', '--template=')
    git(temporary, 'remote', 'add', 'origin', f'https://github.com/{source["label"]}.git')
    git(temporary, 'fetch', '--quiet', '--depth=1', '--no-tags', 'origin', source['commit'])
    git(temporary, 'checkout', '--quiet', '--detach', source['commit'])
    git(temporary, 'submodule', 'update', '--init', '--recursive', '--checkout', '--depth=1')
    result = verify(temporary, source)
    temporary.rename(destination)
    return dict(result, path=str(destination.resolve()))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['fetch', 'check'])
    parser.add_argument('--root', type=Path, default=DEFAULT_ROOT)
    parser.add_argument('--link', action='store_true', help='Publish the default local locator after every repository verifies')
    args = parser.parse_args()
    root = args.root.resolve()
    if args.link:
        if args.action != 'fetch':
            parser.error('--link requires fetch')
        if DEFAULT_ROOT.exists() or DEFAULT_ROOT.is_symlink():
            if DEFAULT_ROOT.resolve() != root:
                parser.error('Existing checkout locator differs; retain it and use check')
    if args.action == 'fetch':
        artifact = os.environ.get('STORAGE_ARTIFACT_DIR')
        if not artifact or not root.is_relative_to(Path(artifact).resolve()):
            parser.error('Fetch into STORAGE_ARTIFACT_DIR through proxmox-scratch; see the documentation')
        root.mkdir(parents=True, exist_ok=True)
    result = []
    for source in sources():
        print(f'{args.action}: {source["project"]}@{source["commit"][:12]}', flush=True)
        row = fetch(root, source) if args.action == 'fetch' else verify(root / source['project'], source)
        result.append(row)
        print(json.dumps(row, ensure_ascii=False), flush=True)
    if args.link and not DEFAULT_ROOT.is_symlink() and not DEFAULT_ROOT.exists():
        DEFAULT_ROOT.parent.mkdir(parents=True, exist_ok=True)
        DEFAULT_ROOT.symlink_to(root, target_is_directory=True)
    print(json.dumps({'status': 'PASS', 'repositories': len(result),
                      'trackedFiles': sum(row['trackedFiles'] for row in result)}))


if __name__ == '__main__':
    try:
        main()
    except (AssertionError, OSError, RuntimeError, subprocess.TimeoutExpired) as error:
        print(json.dumps({'status': 'REJECTED', 'reason': str(error)}, ensure_ascii=False), file=sys.stderr)
        sys.exit(1)
