"""Fixed x86-64 namespace-deny filter; not a general syscall allowlist.

LXC exposes /proc/sys read-only, so bwrap --disable-userns cannot set its
namespace-local sysctl here. This filter denies unshare/setns, rejects x32,
and prevents namespace flags via clone; clone3 returns ENOSYS for libc fallback.
"""
import platform
import struct


def namespace_filter():
    if platform.machine() != 'x86_64': raise ValueError('Reviewed seccomp ABI is x86-64 only')
    LD, JEQ, JSET, RET = 0x20, 0x15, 0x45, 0x06
    KILL, ERRNO, ALLOW = 0x80000000, 0x00050000, 0x7fff0000
    instructions = [
        (LD,0,0,4), (JEQ,1,0,0xc000003e), (RET,0,0,KILL),
        (LD,0,0,0), (JSET,0,1,0x40000000), (RET,0,0,KILL),
        (JEQ,0,1,272), (RET,0,0,ERRNO|1),  # unshare
        (JEQ,0,1,308), (RET,0,0,ERRNO|1),  # setns
        (JEQ,0,1,435), (RET,0,0,ERRNO|38), # clone3
        (JEQ,0,3,56), (LD,0,0,16), (JSET,0,1,0x7e020000),
        (RET,0,0,ERRNO|1), (RET,0,0,ALLOW),
    ]
    return b''.join(struct.pack('HBBI',*instruction) for instruction in instructions)
