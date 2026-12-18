"""Chrome native messaging host for a single, explicitly registered simulator."""

import json
import os
import re
import stat
import struct
import sys
from pathlib import Path


def reply(value: dict) -> None:
    payload = json.dumps(value).encode("utf-8")
    sys.stdout.buffer.write(struct.pack("=I", len(payload)) + payload)
    sys.stdout.buffer.flush()


def main() -> None:
    key_file, authorized_origin, caller, *_ = sys.argv[1:]
    if caller != authorized_origin:
        return
    try:
        size = struct.unpack("=I", sys.stdin.buffer.read(4))[0]
        if not 1 <= size <= 128:
            raise ValueError
        if json.loads(sys.stdin.buffer.read(size)) != {"type": "pairLocalSimulator"}:
            raise ValueError
        fd = os.open(Path(key_file), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, encoding="ascii") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
                raise PermissionError
            key = stream.read(257)
        if not re.fullmatch(r"[A-Za-z0-9_-]{43}", key):
            raise ValueError
    except (OSError, ValueError, struct.error):
        reply({"error": "Start the registered local simulator before pairing."})
        return
    reply({"key": key})


if __name__ == "__main__":
    main()
