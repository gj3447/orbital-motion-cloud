"""Small local-only capability protocol. File bytes cross only as sealed FDs."""
import array
import fcntl
import hashlib
import json
import os
import socket
import struct

MAX_FRAME = 131072
SOCKET = '/run/omc-dw-authority/control.sock'
CONFIG = '/etc/omc/dw-authority.json'


def require(ok, message):
    if not ok: raise ValueError(message)


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False, allow_nan=False).encode()


def digest(raw): return hashlib.sha256(raw).hexdigest()


def sealed(raw, name='omc-dw-data'):
    fd = os.memfd_create(name, os.MFD_ALLOW_SEALING | os.MFD_CLOEXEC)
    try:
        view = memoryview(raw)
        while view: view = view[os.write(fd, view):]
        os.lseek(fd, 0, os.SEEK_SET)
        fcntl.fcntl(fd, fcntl.F_ADD_SEALS, fcntl.F_SEAL_WRITE | fcntl.F_SEAL_GROW | fcntl.F_SEAL_SHRINK | fcntl.F_SEAL_SEAL)
        return fd
    except BaseException: os.close(fd); raise


def read_sealed(fd, limit):
    s = os.fstat(fd)
    require(0 <= s.st_size <= limit, 'Input size limit')
    flags = fcntl.fcntl(fd, fcntl.F_GET_SEALS)
    required = fcntl.F_SEAL_WRITE | fcntl.F_SEAL_GROW | fcntl.F_SEAL_SHRINK | fcntl.F_SEAL_SEAL
    require(flags & required == required, 'Mutable input descriptor refused')
    raw = os.pread(fd, limit + 1, 0)
    require(len(raw) == s.st_size, 'Input descriptor changed')
    return raw


def send(sock, value, fds=()):
    body = canonical(value) + b'\n'; require(len(body) <= MAX_FRAME, 'Frame size limit')
    anc = [(socket.SOL_SOCKET, socket.SCM_RIGHTS, array.array('i', fds))] if fds else []
    n = sock.sendmsg([body], anc)
    if n < len(body): sock.sendall(body[n:])


def receive(sock):
    raw, anc, flags, _ = sock.recvmsg(MAX_FRAME, socket.CMSG_SPACE(8 * array.array('i').itemsize))
    fds = []
    try:
        for level, kind, value in anc:
            require(level == socket.SOL_SOCKET and kind == socket.SCM_RIGHTS, 'Unexpected ancillary data')
            a = array.array('i'); a.frombytes(value[:len(value) - len(value) % a.itemsize]); fds.extend(a)
        require(not flags & (socket.MSG_TRUNC | socket.MSG_CTRUNC), 'Truncated frame')
        while not raw.endswith(b'\n'):
            require(len(raw) < MAX_FRAME, 'Frame size limit')
            part = sock.recv(MAX_FRAME - len(raw)); require(part, 'Incomplete frame'); raw += part
        require(raw.count(b'\n') == 1, 'One frame per connection')
        value = json.loads(raw)
        require(isinstance(value, dict), 'Object frame required')
        return value, fds
    except BaseException:
        for fd in fds: os.close(fd)
        raise


def call(value, fds=(), *, path=SOCKET, timeout=5):
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
        sock.settimeout(timeout); sock.connect(path); send(sock, value, fds)
        answer, received = receive(sock)
        if not answer.get('ok'):
            for fd in received: os.close(fd)
            raise ValueError(answer.get('error', 'Authority refused request'))
        return answer['result'], received


def peer(sock): return struct.unpack('3i', sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))


def cgroup(pid='self'):
    with open('/proc/'+str(pid)+'/cgroup') as stream:
        lines = stream.read(4096).splitlines()
    values = [line[3:] for line in lines if line.startswith('0::')]
    require(len(values) == 1 and values[0].startswith('/') and '..' not in values[0].split('/'), 'Unified cgroup identity unavailable')
    return values[0]
