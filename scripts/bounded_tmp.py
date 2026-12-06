"""Linux scratch payload with a read-only host tree and a per-run byte/inode limit.

The native scheduler still owns memory, runtime, stdout and artifact receipts.
This namespace is for ordinary local file writes by trusted job processes.
"""
import os
import errno
import json
import hashlib
from pathlib import Path
import subprocess
import stat
import sys
import tempfile


def fingerprint():
    return hashlib.sha256(Path(__file__).read_bytes()).hexdigest()


def limits(disk_bytes, memory_bytes, max_inodes=None):
    page = os.sysconf("SC_PAGE_SIZE")
    # Leave at least half the already admitted RAM for the process and native owner.
    size = min(disk_bytes, memory_bytes // 2) // page * page
    if size < page:
        raise ValueError("Temporary write budget must fit one page")
    count = min(65536, max(2, size // page)) if max_inodes is None else max_inodes
    if type(count) is not int or not 2 <= count <= 1048576:
        raise ValueError("Invalid temporary filesystem inode limit")
    return {"bytes": size, "inodes": count}


def command(target, budget, *, result_file=None):
    output = ["--collect-result", str(result_file)] if result_file is not None else []
    return ["/usr/bin/unshare", "--user", "--map-root-user", "--mount",
            "--propagation", "private", "--", sys.executable, "-ISB", str(Path(__file__).resolve()),
            str(os.getuid()), str(os.getgid()), str(budget["bytes"]), str(budget["inodes"]), *output, "--", *target]


def verify_kernel_limits():
    root = Path("/tmp")
    fs = os.statvfs(root)
    if (not os.statvfs("/").f_flag & os.ST_RDONLY or fs.f_files != 8
            or fs.f_blocks * fs.f_frsize != 2 * os.sysconf("SC_PAGE_SIZE") or any(root.iterdir())):
        raise ValueError("Unexpected root access or inode limit")
    with (root / "held").open("wb") as held, (root / "second").open("wb") as second:
        os.posix_fallocate(held.fileno(), 0, fs.f_blocks * fs.f_frsize)
        (root / "held").unlink()
        try:
            os.write(second.fileno(), b"x")
        except OSError as error:
            if error.errno != errno.ENOSPC:
                raise
        else:
            raise ValueError("Open-unlinked bytes escaped the filesystem limit")
    try:
        for i in range(8):
            (root / str(i)).touch(exist_ok=False)
    except OSError as error:
        if error.errno != errno.ENOSPC:
            raise
    else:
        raise ValueError("Empty files escaped the inode limit")


def probe():
    # Mount and exhaust only two pages. Each real run reads back its requested
    # limits before the payload starts, even when the owner's capacity changes.
    small = {"bytes": 2 * os.sysconf("SC_PAGE_SIZE"), "inodes": 8}
    target = [sys.executable, "-ISB", str(Path(__file__).resolve()), "--verify-kernel"]
    result = subprocess.run(command(target, small), stdout=subprocess.DEVNULL,
                            stderr=subprocess.PIPE, timeout=5)
    if result.returncode:
        raise ValueError("Kernel write limit unavailable: " + result.stderr.decode(errors="replace")[-240:])


def main(argv):
    output = None
    if argv[4:5] == ["--collect-result"] and len(argv) >= 8:
        output = Path(argv[5])
        argv = argv[:4] + argv[6:]
    if len(argv) < 6 or argv[4] != "--" or os.geteuid() != 0:
        raise ValueError("Start the budget inside its private user and mount namespaces")
    uid, gid, size, count = map(int, argv[:4])
    if Path("/proc/self/uid_map").read_text().split() != ["0", str(uid), "1"]:
        raise ValueError("Unexpected writer user namespace")
    if uid == 0 or size <= 0 or not 2 <= count <= 1048576:
        raise ValueError("An unprivileged writer and positive budget are required")
    cwd = os.getcwd()
    subprocess.run(["/usr/bin/mount", "-n", "-i", "-t", "tmpfs", "-o",
                    f"size={size},nr_inodes={count},mode=0700,nosuid,nodev", "tmpfs", "/tmp"], check=True)
    fs = os.statvfs("/tmp")
    if fs.f_blocks * fs.f_frsize != size or fs.f_files != count:
        raise ValueError("Kernel did not apply the requested filesystem limits")
    bwrap = "/usr/bin/bwrap"
    args = [bwrap, "--unshare-user", "--uid", str(uid), "--gid", str(gid), "--unshare-pid",
            "--unshare-ipc", "--die-with-parent", "--ro-bind", "/", "/", "--bind", "/tmp", "/tmp",
            "--dev", "/dev", "--remount-ro", "/dev", "--proc", "/proc", "--remount-ro", "/proc",
            "--cap-drop", "ALL", "--chdir", cwd]
    for key in ("TMPDIR", "TMP", "TEMP", "GOTMPDIR", "SQLITE_TMPDIR"):
        args.extend(["--setenv", key, "/tmp"])
    args.extend(["--", *argv[5:]])
    if output is None:
        os.execv(bwrap, args)
    # The payload only sees read-only host mounts. The outer process publishes
    # one bounded JSON result after its private PID namespace has terminated.
    finished = subprocess.run(args)
    source = "/tmp/omc-task-result.json"
    if os.path.lexists(source):
        fd = os.open(source, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise ValueError("Task result must be a regular file")
            raw = stream.read(1024**2 + 1)
        if len(raw) > 1024**2:
            raise ValueError("Task result exceeds 1 MiB")
        json.loads(raw)
        fd, pending = tempfile.mkstemp(dir=output.parent)
        try:
            with os.fdopen(fd,"wb") as dest:
                dest.write(raw)
                dest.flush()
                os.fsync(dest.fileno())
            os.link(pending,output)
            directory=os.open(output.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
        finally:
            os.unlink(pending)
    return finished.returncode if finished.returncode >= 0 else 128 - finished.returncode


if __name__ == "__main__":
    try:
        if sys.argv[1:] == ["--verify-kernel"]:
            verify_kernel_limits()
        else:
            sys.exit(main(sys.argv[1:]))
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        sys.exit("OMC kernel write limit unavailable: " + str(error))
