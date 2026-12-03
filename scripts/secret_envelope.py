"""Hand a secret to a job: encrypt to the worker's key, record the grant on a chain.

The secret never appears in a command line, an environment variable or the
chain. The controller encrypts it to one recipient key (ECDH on secp256k1,
HKDF-SHA256, ChaCha20-Poly1305), records grant and revocation in the local
`SecretGrant` contract, and sends only the envelope, which is safe to pass as
workload stdin. The worker checks the grant, decrypts and gives the secret to
its child on an inherited sealed memfd.

The recipient key is a delivery key: it has an EVM address so the chain can
name it, but it only decrypts and never signs. The host's root and the worker's
own UID can still read a decrypted secret; this module does not change that.
"""
from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import secrets as random
import stat
import subprocess
import sys
import time

from cryptography.exceptions import InvalidSignature, InvalidTag
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

ROOT = Path(__file__).resolve().parents[1]
STATE = ROOT / '.local/secret'
SCHEMA = 'omc-secret-envelope/1'
AUTHORITIES = ('DW', 'METAHUMO', 'P2P')
MAX_SECRET = 64 * 1024
MAX_ENVELOPE = 256 * 1024
MAX_TTL = 24 * 3600
BLOCK = 256
NAME = re.compile(r'[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}\Z')
PUBLIC = re.compile(r'04[0-9a-f]{128}\Z')
HEX32 = re.compile(r'[0-9a-f]{64}\Z')
CORE = ('schema', 'job', 'recipient', 'recipient_public_key', 'recipient_authority', 'origin_authority',
        'purpose', 'decision', 'commitment', 'expires_at', 'nonce')


def require(condition, message):
    if not condition:
        raise ValueError(message)


def canonical(value) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode()


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def private_bytes(path, limit=4096) -> bytes:
    """Read a key or secret file only when no other user can read it."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        info = os.fstat(fd)
        require(stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid() and not info.st_mode & 0o077
                and info.st_size <= limit, 'Owner-only regular file required: ' + str(path))
        return os.read(fd, limit + 1)
    finally:
        os.close(fd)


def write_private(path, data: bytes):
    path = Path(path)
    require(path.parent.is_dir(), 'Parent directory missing: ' + str(path.parent))
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        os.write(fd, data)
        os.fsync(fd)
    finally:
        os.close(fd)


def private_directory(path) -> Path:
    path = Path(path)
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = path.lstat()
    require(stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid() and not info.st_mode & 0o077,
            'Owner-only directory required: ' + str(path))
    return path


def public_hex(key) -> str:
    return key.public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint).hex()


def generate_key(path) -> str:
    key = ec.generate_private_key(ec.SECP256K1())
    write_private(path, format(key.private_numbers().private_value, '064x').encode() + b'\n')
    return public_hex(key.public_key())


def load_key(path):
    text = private_bytes(path).decode().strip().removeprefix('0x')
    require(HEX32.fullmatch(text), 'Invalid delivery key file')
    return ec.derive_private_key(int(text, 16), ec.SECP256K1())


def load_public(text):
    require(isinstance(text, str) and PUBLIC.fullmatch(text), 'Invalid recipient public key')
    return ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256K1(), bytes.fromhex(text))


def aead_key(shared: bytes, ephemeral: str, recipient: str) -> bytes:
    # The KDF binds both public keys, as the DHKEM of RFC 9180 does.
    return HKDF(hashes.SHA256(), 32, None, SCHEMA.encode() + bytes.fromhex(ephemeral + recipient)).derive(shared)


def signed_bytes(envelope) -> bytes:
    return b'omc-secret-envelope/1 sender\n' + canonical({key: envelope[key] for key in
                                                          ('header', 'ephemeral_public_key', 'nonce', 'ciphertext')})


def grant_id(header) -> str:
    return sha(canonical({key: header[key] for key in CORE}))


def authority_gate(origin, recipient_authority, purpose, decision, root=ROOT):
    """Constitution article 1: a secret leaves its authority only with a stated purpose and decision."""
    require(origin in AUTHORITIES[:2] and recipient_authority in AUTHORITIES, 'Unknown authority')
    require(isinstance(purpose, str) and 0 < len(purpose.strip()) <= 200, 'A stated purpose is required')
    if origin == recipient_authority:
        require(decision is None or isinstance(decision, str), 'Invalid decision reference')
        return
    require(isinstance(decision, str) and decision, origin + ' secret to ' + recipient_authority
            + ' requires a recorded decision')
    target = (Path(root) / decision).resolve()
    records = (Path(root) / 'records').resolve()
    require(records in target.parents and target.is_file(), 'Decision must be an existing file under records/')


def seal(secret: bytes, *, job, recipient, signer, origin='DW', purpose, decision=None, ttl, now=None, root=ROOT):
    """Encrypt for one recipient. Returns (envelope, chain request); publish the grant before sending."""
    require(isinstance(secret, bytes) and 0 < len(secret) <= MAX_SECRET, 'Secret must be 1..65536 bytes')
    require(isinstance(job, str) and NAME.fullmatch(job), 'Invalid job id')
    require(type(ttl) is int and 0 < ttl <= MAX_TTL, 'TTL must be 1..86400 seconds')
    require(isinstance(recipient, dict) and NAME.fullmatch(str(recipient.get('name', ''))), 'Invalid recipient')
    authority_gate(origin, recipient.get('authority'), purpose, decision, root)
    target = load_public(recipient.get('public_key'))
    salt = random.token_bytes(32)
    header = {'schema': SCHEMA, 'job': job, 'recipient': recipient['name'],
              'recipient_public_key': recipient['public_key'], 'recipient_authority': recipient['authority'],
              'origin_authority': origin, 'purpose': purpose.strip(), 'decision': decision,
              'commitment': sha(salt + secret), 'expires_at': int(now if now is not None else time.time()) + ttl,
              'nonce': random.token_hex(16)}
    header['grant_id'] = grant_id(header)
    ephemeral = ec.generate_private_key(ec.SECP256K1())
    ephemeral_public = public_hex(ephemeral.public_key())
    body = salt + len(secret).to_bytes(4, 'big') + secret
    body += bytes(-len(body) % BLOCK)  # hide the exact secret length
    nonce = random.token_bytes(12)
    key = aead_key(ephemeral.exchange(ec.ECDH(), target), ephemeral_public, recipient['public_key'])
    envelope = {'header': header, 'ephemeral_public_key': ephemeral_public, 'nonce': nonce.hex(),
                'ciphertext': ChaCha20Poly1305(key).encrypt(nonce, body, canonical(header)).hex()}
    # Encrypting to a public key proves nothing about who sent it, so the granter signs the envelope.
    envelope['sender_public_key'] = public_hex(signer.public_key())
    envelope['signature'] = signer.sign(signed_bytes(envelope), ec.ECDSA(hashes.SHA256())).hex()
    request = {'action': 'grant', 'id': '0x' + header['grant_id'], 'commitment': '0x' + header['commitment'],
               'job': '0x' + sha(job.encode()), 'expires_at': header['expires_at']}
    return envelope, request


def parse(raw: bytes):
    require(len(raw) <= MAX_ENVELOPE, 'Envelope too large')
    envelope = json.loads(raw)
    require(isinstance(envelope, dict) and set(envelope) == {'header', 'ephemeral_public_key', 'nonce', 'ciphertext',
                                                             'sender_public_key', 'signature'},
            'Invalid envelope')
    header = envelope['header']
    require(isinstance(header, dict) and set(header) == set(CORE) | {'grant_id'} and header['schema'] == SCHEMA,
            'Unsupported envelope header')
    require(type(header['expires_at']) is int and header['grant_id'] == grant_id(header), 'Grant id does not match')
    require(HEX32.fullmatch(str(header['commitment'])), 'Invalid commitment')
    load_public(envelope['ephemeral_public_key'])
    return envelope


def open_envelope(raw: bytes, key, *, sender, grant=None, address=None, consumed=None, now=None) -> bytes:
    """Decrypt after every check passes.

    `sender` is the granter public key this worker was configured to trust.
    `grant` is the chain record for this id (None means the caller chose not to
    check the chain and reports that). `consumed` is a directory in which each
    grant id may be claimed once.
    """
    envelope = parse(raw)
    header = envelope['header']
    require(header['recipient_public_key'] == public_hex(key.public_key()), 'Envelope is for another recipient')
    require(envelope['sender_public_key'] == sender, 'Envelope is not from the trusted sender')
    try:
        load_public(sender).verify(bytes.fromhex(envelope['signature']), signed_bytes(envelope), ec.ECDSA(hashes.SHA256()))
    except (InvalidSignature, ValueError):
        raise ValueError('Sender signature is invalid') from None
    require((now if now is not None else time.time()) < header['expires_at'], 'Envelope expired')
    if grant is not None:
        require(grant.get('status') == 'ACTIVE', 'Grant is ' + str(grant.get('status')))
        require(grant.get('commitment') == '0x' + header['commitment'] and grant.get('expires_at') == header['expires_at']
                and grant.get('job') == '0x' + sha(header['job'].encode()), 'Grant terms differ from the envelope')
        require(isinstance(address, str) and str(grant.get('recipient', '')).lower() == address.lower(),
                'Grant names another recipient')
    try:
        shared = key.exchange(ec.ECDH(), load_public(envelope['ephemeral_public_key']))
        body = ChaCha20Poly1305(aead_key(shared, envelope['ephemeral_public_key'], header['recipient_public_key'])).decrypt(
            bytes.fromhex(envelope['nonce']), bytes.fromhex(envelope['ciphertext']), canonical(header))
    except (InvalidTag, ValueError):
        raise ValueError('Envelope does not decrypt') from None
    size = int.from_bytes(body[32:36], 'big')
    require(0 < size <= MAX_SECRET and 36 + size <= len(body), 'Invalid envelope body')
    secret = body[36:36 + size]
    require(sha(body[:32] + secret) == header['commitment'], 'Secret does not match its commitment')
    if consumed is not None:
        try:  # claimed last, so a rejected envelope does not burn the grant
            os.close(os.open(private_directory(consumed) / header['grant_id'], os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
        except FileExistsError:
            raise ValueError('Envelope was already opened here') from None
    return secret


def sealed_fd(secret: bytes) -> int:
    fd = os.memfd_create('omc-secret', os.MFD_CLOEXEC | os.MFD_ALLOW_SEALING)
    os.write(fd, secret)
    fcntl.fcntl(fd, fcntl.F_ADD_SEALS, fcntl.F_SEAL_WRITE | fcntl.F_SEAL_SHRINK | fcntl.F_SEAL_GROW | fcntl.F_SEAL_SEAL)
    os.lseek(fd, 0, os.SEEK_SET)
    return fd


def run_with_secret(secret: bytes, argv, **options):
    """Run argv with the secret readable at the descriptor named by OMC_SECRET_FD."""
    require(isinstance(argv, list) and argv and all(isinstance(item, str) for item in argv), 'Command required')
    fd = sealed_fd(secret)
    try:
        environment = {**options.pop('env', os.environ), 'OMC_SECRET_FD': str(fd)}
        return subprocess.run(argv, pass_fds=[fd], env=environment, stdin=subprocess.DEVNULL, **options)
    finally:
        os.close(fd)


def chain(request, directory=None):
    """Apply one request to the grant chain; commands are serialized by a lock."""
    directory = private_directory(directory or STATE / 'chain')
    with open(directory / 'lock', 'a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        done = subprocess.run(['node', str(ROOT / 'scripts/secret_grant_chain.mjs'), str(directory)],
                              input=canonical(request), capture_output=True, timeout=60)
    require(done.returncode == 0, 'Grant chain: ' + done.stderr.decode(errors='replace').strip()[:400])
    return json.loads(done.stdout)


def sender_key(directory=None):
    """The granter key of the chain also signs envelopes; both uses are signatures."""
    directory = private_directory(directory or STATE / 'chain')
    chain({'action': 'init'}, directory)
    return load_key(directory / 'granter.key')


def recipients(path=None):
    path = Path(path or STATE / 'recipients.json')
    if not path.exists():
        return {}
    value = json.loads(private_bytes(path, 1024 * 1024))
    require(isinstance(value, dict), 'Invalid recipient registry')
    return value


def main(argv=None):
    parser = argparse.ArgumentParser(prog='cli.py secret', description=__doc__.split('\n')[0])
    sub = parser.add_subparsers(dest='command', required=True)
    item = sub.add_parser('keygen', help='worker: create a delivery key (0600) and print its public key')
    item.add_argument('--key', required=True)
    item = sub.add_parser('recipient', help='controller: register or list recipient keys')
    item.add_argument('action', choices=['add', 'list'])
    item.add_argument('--name')
    item.add_argument('--public-key')
    item.add_argument('--authority', choices=AUTHORITIES)
    item = sub.add_parser('seal', help='controller: record the grant, then print the envelope')
    item.add_argument('--secret-file', required=True, help='owner-only file holding the secret')
    item.add_argument('--to', required=True)
    item.add_argument('--job', required=True)
    item.add_argument('--ttl', type=int, default=600)
    item.add_argument('--purpose', required=True)
    item.add_argument('--origin', choices=AUTHORITIES[:2], default='DW')
    item.add_argument('--decision', help='records/ path of the decision allowing a cross-authority hand-over')
    item.add_argument('--output')
    item = sub.add_parser('open', help='worker: check, decrypt and run a command with the secret on a descriptor')
    item.add_argument('--key', required=True)
    item.add_argument('--sender', required=True, help='trusted sender public key, from `secret sender`')
    item.add_argument('--envelope', help='default: stdin')
    item.add_argument('--no-chain', action='store_true',
                      help='this host cannot reach the grant chain; rely on the sender check and expiry')
    item.add_argument('argv', nargs=argparse.REMAINDER)
    for name in ('show', 'revoke'):
        item = sub.add_parser(name)
        item.add_argument('grant_id')
        if name == 'revoke':
            item.add_argument('--reason', required=True)
    sub.add_parser('sender', help='controller: public key that workers pin as the trusted sender')
    sub.add_parser('log', help='grant and revocation events in chain order')
    args = parser.parse_args(argv)

    def emit(value):
        print(json.dumps(value, ensure_ascii=False, sort_keys=True))
        return 0

    if args.command == 'keygen':
        public = generate_key(args.key)
        return emit({'public_key': public, 'key_file': str(Path(args.key).resolve()), 'use': 'DECRYPT_ONLY'})
    if args.command == 'recipient':
        known = recipients()
        if args.action == 'add':
            require(args.name and NAME.fullmatch(args.name) and args.authority, '--name and --authority required')
            load_public(args.public_key)
            require(args.name not in known, 'Recipient already registered')
            known[args.name] = {'name': args.name, 'public_key': args.public_key, 'authority': args.authority,
                                'address': chain({'action': 'address', 'public_key': args.public_key})['address']}
            path = private_directory(STATE) / 'recipients.json'
            fresh = path.with_name(path.name + '.' + random.token_hex(4))
            write_private(fresh, canonical(known))
            os.replace(fresh, path)
        return emit(known)
    if args.command == 'seal':
        recipient = recipients().get(args.to)
        require(recipient, 'Unknown recipient: ' + args.to)
        # The grant is mined a moment after sealing; a shorter life can lapse before it is recorded.
        require(args.ttl >= 30, 'TTL below 30 seconds cannot be recorded reliably')
        secret = private_bytes(args.secret_file, MAX_SECRET)
        envelope, request = seal(secret, job=args.job, recipient=recipient, signer=sender_key(), origin=args.origin,
                                 purpose=args.purpose, decision=args.decision, ttl=args.ttl)
        granted = chain({**request, 'recipient': recipient['address']})
        require(granted['grant']['status'] == 'ACTIVE', 'Grant was not recorded')
        text = canonical(envelope) + b'\n'
        if args.output:
            write_private(args.output, text)
            return emit({'grant_id': envelope['header']['grant_id'], 'expires_at': envelope['header']['expires_at'],
                         'registry': granted['registry'], 'envelope': str(Path(args.output).resolve())})
        sys.stdout.buffer.write(text)
        return 0
    if args.command == 'open':
        command = args.argv[1:] if args.argv[:1] == ['--'] else args.argv
        require(command, 'A command to receive the secret is required after --')
        raw = Path(args.envelope).read_bytes() if args.envelope else sys.stdin.buffer.read(MAX_ENVELOPE + 1)
        key = load_key(args.key)
        grant = address = None
        if not args.no_chain:
            grant = chain({'action': 'state', 'id': '0x' + parse(raw)['header']['grant_id']})['grant']
            address = chain({'action': 'address', 'public_key': public_hex(key.public_key())})['address']
        secret = open_envelope(raw, key, sender=args.sender, grant=grant, address=address, consumed=Path(args.key).resolve().parent / 'opened')
        print(json.dumps({'grant_id': parse(raw)['header']['grant_id'],
                          'grant_check': 'NOT_CHECKED_AT_OPEN' if args.no_chain else 'ACTIVE_AT_OPEN'}), file=sys.stderr)
        return run_with_secret(secret, command).returncode
    if args.command == 'sender':
        return emit({'sender_public_key': public_hex(sender_key().public_key()), 'registry': chain({'action': 'init'})['registry']})
    if args.command == 'log':
        return emit(chain({'action': 'log'}))
    require(HEX32.fullmatch(args.grant_id), 'Grant id is 64 hex characters')
    if args.command == 'show':
        return emit(chain({'action': 'state', 'id': '0x' + args.grant_id}))
    return emit(chain({'action': 'revoke', 'id': '0x' + args.grant_id, 'reason': '0x' + sha(args.reason.encode())}))


if __name__ == '__main__':  # a worker host may hold only this file
    try:
        raise SystemExit(main())
    except (ValueError, OSError) as error:
        raise SystemExit('secret: ' + str(error)[:600])
