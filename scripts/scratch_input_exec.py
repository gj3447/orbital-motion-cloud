"""Verify one pinned launch snapshot, attach it to stdin, then exec the target."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import stat
import sys
import tempfile


MAX_INPUT_BYTES = 1024 * 1024


def fail(reason: str) -> None:
    print("omc scratch input: " + reason[:200], file=sys.stderr)
    raise SystemExit(2)


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    try:
        marker = argv.index("--")
        if marker != 4 or argv[:1] != ["--input"] or argv[2:3] != ["--sha256"] or len(argv) <= marker + 1:
            fail("expected --input SNAPSHOT --sha256 DIGEST -- COMMAND")
        source = Path(argv[1])
        expected = argv[3]
        if source.resolve() != source or len(expected) != 64 or any(char not in "0123456789abcdef" for char in expected):
            fail("invalid snapshot or digest")
        flags = os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW
        with os.fdopen(os.open(source, flags), 'rb') as original:
            info = os.fstat(original.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_INPUT_BYTES:
                fail("snapshot is not a bounded regular file")
            raw = original.read(MAX_INPUT_BYTES + 1)
            if len(raw) != info.st_size or hashlib.sha256(raw).hexdigest() != expected:
                fail("snapshot digest differs")
        # Hand the child the checked bytes even if another process edits the source later.
        with tempfile.TemporaryFile() as verified:
            verified.write(raw)
            verified.seek(0)
            os.dup2(verified.fileno(), 0, inheritable=True)
            os.execv(argv[marker + 1], argv[marker + 1:])
    except (OSError, ValueError) as error:
        fail(str(error))
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
