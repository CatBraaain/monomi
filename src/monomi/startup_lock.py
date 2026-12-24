import errno
import os
from pathlib import Path
from typing import IO

if os.name == "nt":
    import msvcrt

    _LOCK_BUSY = errno.EACCES
else:
    import fcntl

    _LOCK_BUSY = errno.EWOULDBLOCK


def open_startup_lock(state_path: Path) -> IO[bytes]:
    state_path.parent.mkdir(parents=True, exist_ok=True)
    return state_path.with_suffix(".lock").open("ab")


def try_lock(handle: IO[bytes]) -> bool:
    try:
        if os.name == "nt":
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as exc:
        if exc.errno == _LOCK_BUSY:
            return False
        raise
    return True
