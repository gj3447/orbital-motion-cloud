#!/usr/bin/env python3
"""DW-only ARM build using verified distribution binaries in managed scratch.

Invoke through proxmox-scratch. No toolchain, source, Git tree or signing key is
sent to the target host. The stripped ELF is the only retained build output.
"""
import hashlib
import os
from pathlib import Path
import subprocess


def run(*args, **kwargs):
    return subprocess.run(list(map(str, args)), check=True, timeout=600, **kwargs)


def main():
    root = Path(__file__).resolve().parents[1]
    reuse = os.environ.get('OMC_CROSS_TOOLCHAIN')
    work = Path(reuse) if reuse else Path(os.environ['TMPDIR']) / 'omc-arm-toolchain'
    assert os.environ.get('CARGO_TARGET_DIR') and os.environ.get('STORAGE_ARTIFACT_DIR')
    if not reuse: work.mkdir(mode=0o700)
    compiler = work / 'compiler'
    std = work / 'sysroot'
    if not reuse: compiler.mkdir(); std.mkdir()
    version = subprocess.check_output(['rustc', '--version'], text=True).split()[1]
    assert all(c.isdigit() or c == '.' for c in version)
    name = f'rust-std-{version}-aarch64-unknown-linux-gnu.tar.xz'
    base = 'https://static.rust-lang.org/dist/'
    for suffix in (() if reuse else ('', '.sha256')):
        run('curl', '--fail', '--silent', '--show-error', '--location', '--proto', '=https', '--max-time', '120',
            '--output', work / (name + suffix), base + name + suffix)
    expected = (work / (name + '.sha256')).read_text().split()[0]
    assert hashlib.sha256((work / name).read_bytes()).hexdigest() == expected, 'Rust component SHA mismatch'
    if not reuse:
        run('tar', '--extract', '--xz', '--no-same-owner', '--file', work / name, '--directory', std,
            '--strip-components=2', name.removesuffix('.tar.xz') + '/rust-std-aarch64-unknown-linux-gnu/lib')
    packages = ['gcc-14-aarch64-linux-gnu', 'cpp-14-aarch64-linux-gnu', 'binutils-aarch64-linux-gnu',
                'libgcc-14-dev-arm64-cross', 'libgcc-s1-arm64-cross', 'libc6-dev-arm64-cross',
                'libc6-arm64-cross', 'linux-libc-dev-arm64-cross']
    # apt uses the locally authenticated package index and verifies downloads.
    if not reuse:
        run('apt-get', 'download', *packages, cwd=work)
        for package in sorted(work.glob('*.deb')):
            run('dpkg-deb', '--extract', package, compiler)
    target = 'aarch64-unknown-linux-gnu'
    env = os.environ | {'CARGO_TARGET_AARCH64_UNKNOWN_LINUX_GNU_LINKER': str(compiler / 'usr/bin/aarch64-linux-gnu-gcc-14'),
        'CC_aarch64_unknown_linux_gnu': str(compiler / 'usr/bin/aarch64-linux-gnu-gcc-14'),
        'AR_aarch64_unknown_linux_gnu': str(compiler / 'usr/bin/aarch64-linux-gnu-ar'),
        'CFLAGS_aarch64_unknown_linux_gnu': f'--sysroot={compiler}',
        'LD_LIBRARY_PATH': str(compiler / 'usr/lib/x86_64-linux-gnu'),
        'CARGO_TARGET_AARCH64_UNKNOWN_LINUX_GNU_RUSTFLAGS': f'--sysroot={std} -C link-arg=--sysroot={compiler} -C link-arg=-L{compiler}/usr/aarch64-linux-gnu/lib',
        'PATH': str(compiler / 'usr/bin') + ':' + os.environ['PATH']}
    run('cargo', 'build', '--locked', '--offline', '--manifest-path', root / 'native/p2p-transfer/Cargo.toml',
        '--target', target, '--bin', 'omc-resource-endpoint', '-j2', env=env, cwd=root)
    binary = Path(os.environ['CARGO_TARGET_DIR']) / target / 'debug/omc-resource-endpoint'
    run(compiler / 'usr/bin/aarch64-linux-gnu-strip', binary, env=env)
    result = run('readelf', '--version-info', binary, capture_output=True, text=True)
    import re
    versions = sorted({tuple(map(int, v.split('.'))) for v in re.findall(r'GLIBC_([0-9.]+)', result.stdout)})
    assert max(versions) <= (2, 39), 'Artifact needs newer glibc than the observed DGX host'
    run('install', '-D', '-m755', binary, root / '.local/bin/aarch64/omc-resource-endpoint')
    # The immutable model image has glibc 2.35 while the host admits 2.39.
    # A tiny static entry needs neither host glibc nor the full RPC runtime.
    entry = Path(os.environ['TMPDIR']) / 'omc-kv-entry'
    entry_source_sha = hashlib.sha256((root / 'native/kv_server_entry.c').read_bytes()).hexdigest()
    run(compiler / 'usr/bin/aarch64-linux-gnu-gcc-14', f'--sysroot={compiler}',
        '-static', '-Os', '-Wall', '-Wextra', '-Werror', '-Wl,--build-id=none',
        f'-L{compiler}/usr/aarch64-linux-gnu/lib', root / 'native/kv_server_entry.c', '-o', entry, env=env)
    run(compiler / 'usr/bin/aarch64-linux-gnu-strip', entry, env=env)
    headers = run('readelf', '--program-headers', entry, capture_output=True, text=True).stdout
    assert 'INTERP' not in headers, 'Model entry must not depend on an image ELF interpreter'
    dynamic = run('readelf', '--dynamic', entry, capture_output=True, text=True).stdout
    assert '(NEEDED)' not in dynamic, 'Model entry must not require image glibc'
    assert hashlib.sha256((root / 'native/kv_server_entry.c').read_bytes()).hexdigest() == entry_source_sha, 'Entry source changed during build'
    run('install', '-D', '-m755', entry, root / '.local/bin/aarch64/omc-kv-entry')
    print({'artifact': str(root / '.local/bin/aarch64/omc-resource-endpoint'),
           'sha256': hashlib.sha256(binary.read_bytes()).hexdigest(), 'glibc_max': versions[-1],
           'rust_std_sha256': expected, 'entry_sha256':hashlib.sha256(entry.read_bytes()).hexdigest(),
           'entry_static':True, 'entry_source_sha256':entry_source_sha, 'source_transferred': False}, flush=True)


if __name__ == '__main__':
    main()
