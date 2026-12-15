"""One lock per project, shared by every change to it: the paper's files, its versions, its active results and
results refreshes. It holds across threads (the web app) and processes (the web app and the CLI at once), and the
thread that holds it may enter again (a refresh activates results through the store, which takes it too).

Hold it only for short writes. Long work (compiling, model calls) runs outside it, and its result is checked
again under the lock before anything is written.
"""

from __future__ import annotations

import contextlib
import os
import sys
import threading
import time
from collections.abc import Iterator

LOCK_FILE = ".project.lock"
TIMEOUT = 60.0

_guard = threading.Lock()
_thread_locks: dict[str, threading.RLock] = {}
_held = threading.local()


class ProjectBusy(Exception):
    """Another change to the project didn't finish in time."""

    code = 409


def _key(run: str) -> str:
    return os.path.normcase(os.path.abspath(run))


def _depths() -> dict[str, int]:
    if not hasattr(_held, "depth"):
        _held.depth = {}
    return _held.depth


def held(run: str) -> bool:
    """True when this thread holds the project's lock (its changes are in progress, not interrupted)."""
    return _depths().get(_key(run), 0) > 0


if sys.platform == "win32":
    import msvcrt

    def _try_lock(fd: int) -> bool:
        try:
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            return True
        except OSError:
            return False

    def _unlock(fd: int) -> None:
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
else:
    import fcntl

    def _try_lock(fd: int) -> bool:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except OSError:
            return False

    def _unlock(fd: int) -> None:
        fcntl.flock(fd, fcntl.LOCK_UN)


@contextlib.contextmanager
def project_lock(run: str, timeout: float = TIMEOUT) -> Iterator[None]:
    """Hold the project's lock. Raises ProjectBusy when another thread or process keeps it longer than timeout.
    The operating system releases the file lock of a process that dies, so a crash never leaves it held."""
    key = _key(run)
    depths = _depths()
    if depths.get(key, 0):
        depths[key] += 1
        try:
            yield
        finally:
            depths[key] -= 1
        return
    with _guard:
        tlock = _thread_locks.setdefault(key, threading.RLock())
    deadline = time.monotonic() + timeout
    if not tlock.acquire(timeout=max(0.0, timeout)):
        raise ProjectBusy("Another change to this project is still being saved. Try again in a moment.")
    fd = -1
    try:
        os.makedirs(run, exist_ok=True)
        fd = os.open(os.path.join(run, LOCK_FILE), os.O_RDWR | os.O_CREAT, 0o644)
        while not _try_lock(fd):
            if time.monotonic() > deadline:
                raise ProjectBusy("This project is being changed by another PaperScriptor window or command. "
                                  "Try again when it has finished.")
            time.sleep(0.05)
        depths[key] = 1
        try:
            yield
        finally:
            depths[key] = 0
            _unlock(fd)
    finally:
        if fd >= 0:
            os.close(fd)
        tlock.release()
