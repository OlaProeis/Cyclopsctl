"""Advisory file lock for ``tasks.json`` read-modify-write sequences.

``set-status`` from the agent's shell, analyze backfill, and the
orchestrator's own status reconciliation can all touch ``tasks.json``. Each
write is atomic on its own, but a load → modify → save sequence that
interleaves with another process loses one side's changes. A sidecar lock
file (``tasks.json.lock``) serializes those sequences across processes.

The lock is re-entrant within a thread so nested helpers (``set_task_status``
→ ``save_tag_tasks``) do not deadlock.
"""

from __future__ import annotations

import os
import sys
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

DEFAULT_LOCK_TIMEOUT_SECONDS = 30.0
_POLL_SECONDS = 0.05

_local = threading.local()


class TaskStoreLockTimeout(TimeoutError):
    """Could not acquire the tasks.json lock within the timeout."""


def lock_path_for(path: Path) -> Path:
    return path.with_name(path.name + ".lock")


def _held() -> dict[str, int]:
    held = getattr(_local, "held", None)
    if held is None:
        held = {}
        _local.held = held
    return held


def _try_lock_fd(fd: int) -> bool:
    """Non-blocking exclusive lock attempt; True on success."""
    if sys.platform == "win32":
        import msvcrt

        try:
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            return True
        except OSError:
            return False
    import fcntl

    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError:
        return False


def _unlock_fd(fd: int) -> None:
    if sys.platform == "win32":
        import msvcrt

        try:
            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        except OSError:
            pass
        return
    import fcntl

    try:
        fcntl.flock(fd, fcntl.LOCK_UN)
    except OSError:
        pass


@contextmanager
def task_store_lock(
    path: Path,
    *,
    timeout: float = DEFAULT_LOCK_TIMEOUT_SECONDS,
) -> Iterator[None]:
    """Hold an exclusive advisory lock for ``path`` (usually ``tasks.json``).

    Raises ``TaskStoreLockTimeout`` when another process holds the lock for
    longer than ``timeout`` seconds. Lock acquisition failures caused by the
    filesystem (read-only, unsupported) degrade to running unlocked so the
    task store remains usable.
    """
    key = str(path.resolve()) if path.is_absolute() else str(path)
    held = _held()
    if held.get(key, 0) > 0:
        held[key] += 1
        try:
            yield
        finally:
            held[key] -= 1
        return

    lock_file = lock_path_for(path)
    fd: int | None = None
    try:
        lock_file.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(lock_file, os.O_RDWR | os.O_CREAT, 0o644)
        # msvcrt.locking needs at least one byte in range; make sure it exists.
        if sys.platform == "win32" and os.fstat(fd).st_size == 0:
            os.write(fd, b"0")
            os.lseek(fd, 0, os.SEEK_SET)
    except OSError:
        fd = None  # degrade to unlocked

    acquired = False
    if fd is not None:
        deadline = time.monotonic() + timeout
        while True:
            if _try_lock_fd(fd):
                acquired = True
                break
            if time.monotonic() >= deadline:
                os.close(fd)
                raise TaskStoreLockTimeout(
                    f"timed out after {timeout:.0f}s waiting for {lock_file}"
                )
            time.sleep(_POLL_SECONDS)

    held[key] = 1
    try:
        yield
    finally:
        held[key] = 0
        if fd is not None:
            if acquired:
                _unlock_fd(fd)
            os.close(fd)


__all__ = ["TaskStoreLockTimeout", "lock_path_for", "task_store_lock"]
