"""DW-local Ed25519 signing and strict native-only release envelopes."""
import hashlib
import json
import os
from pathlib import Path
import stat
import struct
import subprocess
import tempfile

MAX_BINARY = 64 * 1024 * 1024
FILES = {'omc-snapshot-owner', 'release.json', 'release.sig'}
ARTIFACT_SCOPES = {'omc-snapshot-owner': 'OMC_RESEARCH_SNAPSHOT_QUERY',
                   'omc-resource-endpoint': 'OMC_RESOURCE_EXECUTION',
                   'omc-kv-entry': 'OMC_FIXED_KV_MODEL_ENTRY'}


def artifact_files(artifact):
    require(isinstance(artifact, str) and artifact in ARTIFACT_SCOPES, 'Unregistered native artifact')
    return {artifact, 'release.json', 'release.sig'}


def require(ok, message):
    if not ok:
        raise ValueError(message)


def read(path, limit, *, private=False):
    path = Path(path).absolute()
    require(path.resolve() == path and not path.is_symlink(), 'Direct artifact/key path required')
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), 'rb') as stream:
        info = os.fstat(stream.fileno())
        require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_size <= limit,
                'Artifact/key file bound')
        require(info.st_uid == os.getuid() and info.st_mode & (0o077 if private else 0o022) == 0,
                'Artifact/key ownership or permissions invalid')
        data = stream.read(limit + 1)
        require(len(data) <= limit, 'Artifact/key bound')
        after = os.fstat(stream.fileno())
        require((info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns) ==
                (after.st_ino, after.st_size, after.st_mtime_ns, after.st_ctime_ns), 'Artifact/key changed')
        return data


def openssl(*args):
    result = subprocess.run(['openssl', *map(str, args)], capture_output=True, timeout=15)
    require(result.returncode == 0, 'Ed25519 operation failed')
    return result.stdout


def keygen(directory):
    directory = Path(directory).absolute()
    require(directory.resolve() == directory, 'Direct signing directory required')
    directory.mkdir(mode=0o700)
    key = directory / 'signing.pem'
    # openssl creates a private key with restrictive permissions; directory is private too.
    openssl('genpkey', '-algorithm', 'ED25519', '-out', key)
    key.chmod(0o600)
    public = openssl('pkey', '-in', key, '-pubout', '-outform', 'DER')
    (directory / 'signing.pub.der').write_bytes(public)
    (directory / 'signing.pub.der').chmod(0o644)
    return {'private_key': str(key), 'public_key': str(directory / 'signing.pub.der'),
            'public_key_sha256': hashlib.sha256(public).hexdigest()}


def sign(raw, key, *, limit=16384):
    require(len(raw) <= limit <= 4 * 1024 * 1024, 'Signing request bound')
    secret = read(key, 4096, private=True)
    with tempfile.TemporaryDirectory(prefix='omc-dw-sign-') as temp:
        root = Path(temp)
        (root / 'request').write_bytes(raw)
        # Work on the verified bytes, never reopen a mutable key path in openssl.
        fd = os.open(root / 'key', os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, 'wb') as stream:
            stream.write(secret)
        signature = openssl('pkeyutl', '-sign', '-rawin', '-inkey', root / 'key', '-in', root / 'request')
    require(len(signature) == 64, 'Ed25519 signature required')
    return signature


def verify(raw, signature, public_key):
    public = read(public_key, 44)
    require(len(public) == 44 and public[:12].hex() == '302a300506032b6570032100' and len(signature) == 64,
            'Ed25519 public key/signature required')
    with tempfile.TemporaryDirectory(prefix='omc-dw-verify-') as temp:
        root = Path(temp)
        for name, value in [('request', raw), ('signature', signature), ('public', public)]:
            (root / name).write_bytes(value)
        openssl('pkeyutl', '-verify', '-rawin', '-pubin', '-keyform', 'DER', '-inkey', root / 'public',
                '-in', root / 'request', '-sigfile', root / 'signature')


def platform(raw):
    require(len(raw) >= 64 and raw[:7] == b'\x7fELF\x02\x01\x01', 'Only ELF64 native executables may leave DW')
    kind, machine = struct.unpack_from('<HH', raw, 16)
    require(kind in (2, 3) and machine in (62, 183), 'Supported native executable required')
    return {62: 'x86_64', 183: 'aarch64'}[machine]


def release(binary, key, output, *, artifact='omc-snapshot-owner'):
    artifact_files(artifact)
    raw = read(binary, MAX_BINARY)
    manifest = {'schema': 'omc-native-release/1', 'artifact': artifact,
                'sha256': hashlib.sha256(raw).hexdigest(), 'size_bytes': len(raw),
                'platform': platform(raw), 'scope': ARTIFACT_SCOPES[artifact],
                'source_included': False}
    encoded = json.dumps(manifest, sort_keys=True, separators=(',', ':')).encode()
    signature = sign(encoded, key)
    output = Path(output)
    require(output.absolute().resolve() == output.absolute(), 'Direct release output required')
    output.mkdir(mode=0o700)
    for name, data in [(artifact, raw), ('release.json', encoded), ('release.sig', signature)]:
        (output / name).write_bytes(data)
        (output / name).chmod(0o644)
    return manifest


def verified_release(directory, public_key):
    root = Path(directory).absolute()
    require(root.resolve() == root, 'Direct release directory required')
    manifest = read(root / 'release.json', 4096)
    signature = read(root / 'release.sig', 64)
    verify(manifest, signature, public_key)
    value = json.loads(manifest)
    require(type(value) is dict and isinstance(value.get('artifact'), str) and value['artifact'] in ARTIFACT_SCOPES, 'Unregistered native artifact')
    artifact = value['artifact']
    require({p.name for p in root.iterdir()} == artifact_files(artifact), 'Exact native release files required; no source/context/key extras')
    raw = read(root / artifact, MAX_BINARY)
    require(set(value) == {'schema', 'artifact', 'sha256', 'size_bytes', 'platform', 'scope', 'source_included'}
            and value['schema'] == 'omc-native-release/1'
            and value['scope'] == ARTIFACT_SCOPES[artifact] and value['source_included'] is False
            and value['sha256'] == hashlib.sha256(raw).hexdigest() and value['size_bytes'] == len(raw)
            and value['platform'] == platform(raw), 'Release manifest/content mismatch')
    return value, {artifact: raw, 'release.json': manifest, 'release.sig': signature}
