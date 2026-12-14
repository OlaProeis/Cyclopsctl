"""Crash-recovery run state persistence and status inspection (task 9)."""

from __future__ import annotations

import json
import logging
import os
import sys
import tempfile
import threading
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any

logger = logging.getLogger("cyclopsctl.state")

DEFAULT_STATE_FILE = Path(".cyclopsctl/state.json")
STATE_VERSION = 1

# WinError 5 ERROR_ACCESS_DENIED, WinError 32 ERROR_SHARING_VIOLATION.
# Both show up when Defender, the indexer, or another reader holds a file
# across the atomic rename. They are not "this path is forbidden".
_TRANSIENT_REPLACE_WINERRORS = frozenset({5, 32})
# One immediate attempt, then these delays. About two seconds total.
_REPLACE_RETRY_DELAYS_SECONDS = (0.05, 0.1, 0.2, 0.4, 0.8, 1.0)

_replace_retry_sleep = time.sleep


class RunStateStatus(str, Enum):
    """Lifecycle status stored in the run state file."""

    RUNNING = "running"
    COMPLETED = "completed"
    INTERRUPTED = "interrupted"
    FAILED = "failed"


@dataclass(frozen=True)
class RunState:
    """Minimal cyclopsctl run state for post-crash inspection."""

    cycle_number: int
    total_cycles: int
    phase: str
    task_id: int | None
    task_title: str | None
    agent_id: str | None
    run_id: str | None
    last_event: str
    status: RunStateStatus
    updated_at: str
    project_root: str
    version: int = STATE_VERSION
    # Process id of the cyclopsctl run that wrote this state. Lets the next
    # launch tell "still running" from "killed / rebooted mid-run".
    pid: int | None = None
    # Phase tag the recorded task belongs to.
    tag: str | None = None
    # Set when ``phase`` is ``gate`` or ``replan`` (phase gate / replan stops).
    gate_id: str | None = None
    # ``gate`` or ``stuck`` when ``phase`` is ``replan``.
    replan_kind: str | None = None

    def to_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["status"] = self.status.value
        return payload

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> RunState:
        status_raw = data.get("status", RunStateStatus.RUNNING.value)
        try:
            status = RunStateStatus(str(status_raw))
        except ValueError as exc:
            raise ValueError(f"invalid status: {status_raw!r}") from exc
        return cls(
            cycle_number=int(data["cycle_number"]),
            total_cycles=int(data["total_cycles"]),
            phase=str(data.get("phase", "idle")),
            task_id=_optional_int(data.get("task_id")),
            task_title=_optional_str(data.get("task_title")),
            agent_id=_optional_str(data.get("agent_id")),
            run_id=_optional_str(data.get("run_id")),
            last_event=str(data.get("last_event", "")),
            status=status,
            updated_at=str(data.get("updated_at", "")),
            project_root=str(data.get("project_root", "")),
            version=int(data.get("version", STATE_VERSION)),
            pid=_optional_int(data.get("pid")),
            tag=_optional_str(data.get("tag")),
            gate_id=_optional_str(data.get("gate_id")),
            replan_kind=_optional_str(data.get("replan_kind")),
        )


@dataclass(frozen=True)
class StateReadResult:
    """Outcome of reading a run state file."""

    kind: str
    path: Path
    state: RunState | None = None
    message: str | None = None


def default_state_path(project_root: Path) -> Path:
    """Default state file location under ``project_root``."""
    return (project_root / DEFAULT_STATE_FILE).resolve()


def resolve_state_path(value: Path | None, project_root: Path) -> Path | None:
    """Resolve configured state path; ``None`` disables persistence."""
    if value is None:
        return default_state_path(project_root)
    candidate = value.expanduser()
    if not candidate.is_absolute():
        candidate = (project_root / candidate).resolve()
    else:
        candidate = candidate.resolve()
    return candidate


def is_transient_replace_lock(exc: BaseException) -> bool:
    """True when ``exc`` is a Windows sharing lock on an atomic replace.

    Every ``PermissionError`` counts: ``Path.replace`` raises that for
    ``ERROR_ACCESS_DENIED``. An ``OSError`` counts only when its ``winerror``
    is 5 or 32. A generic ``OSError("replace failed")`` does not.
    """
    if not isinstance(exc, OSError):
        return False
    if isinstance(exc, PermissionError):
        return True
    winerror = getattr(exc, "winerror", None)
    return winerror in _TRANSIENT_REPLACE_WINERRORS


def _replace_with_sharing_retries(
    tmp_path: Path,
    path: Path,
    sleep: Callable[[float], None],
) -> None:
    """Rename ``tmp_path`` onto ``path``, retrying a transient sharing lock.

    The temp file is already written. Retries call ``replace`` again; they
    do not rewrite it. The original error is raised when the budget runs out
    or the error is not a sharing lock.
    """
    attempts = len(_REPLACE_RETRY_DELAYS_SECONDS) + 1
    for attempt in range(attempts):
        try:
            tmp_path.replace(path)
            return
        except OSError as exc:
            if not is_transient_replace_lock(exc) or attempt == attempts - 1:
                raise
            delay = _REPLACE_RETRY_DELAYS_SECONDS[attempt]
            logger.warning(
                "transient file lock replacing %s: %s; retrying in %.2fs",
                path,
                exc,
                delay,
            )
            sleep(delay)


def write_atomic(
    path: Path,
    content: str,
    *,
    sleeper: Callable[[float], None] | None = None,
    newline: str | None = None,
) -> None:
    """Write ``content`` to ``path`` via a unique temp file and atomic replace.

    The destination is replaced in place. A failed replace leaves the previous
    file intact and removes only the temp file. A Windows sharing lock retries
    the same temp file over a short backoff; any other error fails immediately.

    ``newline`` is passed to ``open``. ``None`` keeps the platform default.
    ``""`` writes the newlines already in ``content``.
    """
    sleep = sleeper if sleeper is not None else _replace_retry_sleep
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{path.name}.",
        suffix=".tmp",
        dir=path.parent,
    )
    tmp_path = Path(tmp_name)
    owned_fd: int | None = fd
    try:
        open_kwargs: dict[str, Any] = {"encoding": "utf-8"}
        if newline is not None:
            open_kwargs["newline"] = newline
        with os.fdopen(fd, "w", **open_kwargs) as handle:
            owned_fd = None
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        _replace_with_sharing_retries(tmp_path, path, sleep)
    except Exception:
        if owned_fd is not None:
            os.close(owned_fd)
        tmp_path.unlink(missing_ok=True)
        raise


class RegistryBusy(Exception):
    """The factory registry lock was still held when the wait expired."""


_factory_lock_local = threading.local()


def lock_path_for(name_path: Path) -> Path:
    """Return ``name_path`` with ``.lock`` appended to the file name."""
    return name_path.with_name(name_path.name + ".lock")


def _factory_lock_handles() -> dict[str, int]:
    handles = getattr(_factory_lock_local, "handles", None)
    if handles is None:
        handles = {}
        _factory_lock_local.handles = handles
    return handles


def _factory_lock_file(name: str, project_root: Path) -> Path:
    return lock_path_for(project_root / ".cyclopsctl" / "factory" / name)


def _try_acquire_exclusive(lock_file: Path) -> int | None:
    """Open ``lock_file`` and take a non-blocking exclusive lock. ``None`` if busy."""
    try:
        fd = os.open(lock_file, os.O_RDWR | os.O_CREAT, 0o644)
    except OSError:
        return None
    try:
        if sys.platform == "win32":
            import msvcrt

            if os.fstat(fd).st_size == 0:
                os.write(fd, b"\0")
                os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(fd)
        return None
    return fd


def _release_exclusive(fd: int) -> None:
    try:
        if sys.platform == "win32":
            import msvcrt

            try:
                msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
            except OSError:
                pass
        else:
            import fcntl

            try:
                fcntl.flock(fd, fcntl.LOCK_UN)
            except OSError:
                pass
    finally:
        os.close(fd)


def try_lock(
    name: str,
    project_root: Path,
    *,
    timeout_ms: int,
    retry_ms: int,
) -> bool:
    """Acquire the factory lock named ``name`` under ``project_root``.

    The lock file is ``lock_path_for(project_root / '.cyclopsctl' / 'factory' / name)``.
    Retries every ``retry_ms`` milliseconds until ``timeout_ms`` elapses.
    Returns ``True`` immediately when this thread already holds the lock.
    Returns ``False`` when the wait expires. The operating system drops the
    lock when the process exits.
    """
    lock_file = _factory_lock_file(name, project_root)
    lock_file.parent.mkdir(parents=True, exist_ok=True)
    key = str(lock_file.resolve())
    handles = _factory_lock_handles()
    if key in handles:
        return True

    deadline = time.monotonic() + (timeout_ms / 1000.0)
    while True:
        fd = _try_acquire_exclusive(lock_file)
        if fd is not None:
            handles[key] = fd
            return True
        now = time.monotonic()
        if now >= deadline:
            return False
        delay = retry_ms / 1000.0
        remaining = deadline - now
        time.sleep(delay if delay < remaining else remaining)


def release_lock(name: str, project_root: Path) -> None:
    """Release the factory lock named ``name`` held by this thread.

    A no-op when this thread has no recorded handle. Closing the file drops
    the operating-system lock.
    """
    lock_file = _factory_lock_file(name, project_root)
    key = str(lock_file.resolve())
    fd = _factory_lock_handles().pop(key, None)
    if fd is None:
        return
    _release_exclusive(fd)


def serialize_state(state: RunState) -> str:
    return json.dumps(state.to_dict(), indent=2, sort_keys=True)


def write_state(path: Path, state: RunState) -> None:
    write_atomic(path, serialize_state(state))


def clear_state(path: Path) -> None:
    """Remove the state file if present."""
    if path.is_file():
        path.unlink()


def read_state(path: Path) -> StateReadResult:
    """Read run state from disk, reporting missing or corrupt files."""
    if not path.is_file():
        return StateReadResult(
            kind="missing",
            path=path,
            message="No cyclopsctl state file found.",
        )
    try:
        raw = path.read_text(encoding="utf-8")
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        return StateReadResult(
            kind="corrupt",
            path=path,
            message=f"State file contains invalid JSON: {exc}",
        )
    except OSError as exc:
        return StateReadResult(
            kind="corrupt",
            path=path,
            message=f"Could not read state file: {exc}",
        )
    if not isinstance(data, dict):
        return StateReadResult(
            kind="corrupt",
            path=path,
            message="State file must contain a JSON object.",
        )
    try:
        state = RunState.from_dict(data)
    except (KeyError, TypeError, ValueError) as exc:
        return StateReadResult(
            kind="corrupt",
            path=path,
            message=f"State file has invalid schema: {exc}",
        )
    return StateReadResult(kind="ok", path=path, state=state)


def format_state_summary(result: StateReadResult) -> str:
    """Human-readable summary for ``cyclopsctl status``."""
    if result.kind == "missing":
        return result.message or "No cyclopsctl state file found."
    if result.kind == "corrupt":
        lines = [
            result.message or "State file is corrupt.",
            f"Path: {result.path}",
        ]
        return "\n".join(lines)

    assert result.state is not None
    state = result.state
    lines = [
        "Cyclopsctl run state",
        f"Path: {result.path}",
        f"Status: {state.status.value}",
        f"Project: {state.project_root or '—'}",
        f"Cycle: {state.cycle_number}/{state.total_cycles}",
        f"Phase: {state.phase}",
    ]
    if state.task_id is not None:
        title = f" — {state.task_title}" if state.task_title else ""
        lines.append(f"Task: {state.task_id}{title}")
    if state.agent_id:
        lines.append(f"Agent: {state.agent_id}")
    if state.run_id:
        lines.append(f"Run: {state.run_id}")
    if state.last_event:
        lines.append(f"Last event: {state.last_event}")
    if state.updated_at:
        lines.append(f"Updated: {state.updated_at}")
    if state.pid is not None:
        lines.append(f"PID: {state.pid}")
    if state.tag:
        lines.append(f"Tag: {state.tag}")
    if state.gate_id:
        lines.append(f"Gate: {state.gate_id}")
    if state.replan_kind:
        lines.append(f"Replan kind: {state.replan_kind}")
    if state.status is RunStateStatus.RUNNING:
        if state.pid is not None and not process_is_alive(state.pid):
            lines.append(
                "Note: status is 'running' but that process is gone (killed or rebooted); "
                "the next launch will record it as interrupted and continue the task."
            )
        else:
            lines.append(
                "Note: status is 'running'; the process may still be active or may have crashed."
            )
    elif state.status is RunStateStatus.FAILED:
        phase = state.phase or "the run"
        lines.append(
            f"Note: the last run failed during {phase}; "
            "inspect the agent transcript for details."
        )
    return "\n".join(lines)


def process_is_alive(pid: int) -> bool:
    """Return whether a process with ``pid`` currently exists.

    On Windows ``os.kill(pid, 0)`` is *not* a probe (any signal other than the
    CTRL events terminates the target), so the check goes through
    ``OpenProcess`` + ``GetExitCodeProcess``. Elsewhere signal 0 is the
    standard existence probe; ``EPERM`` means the process exists but belongs
    to another user.
    """
    if pid <= 0:
        return False
    if sys.platform == "win32":  # pragma: no cover - exercised only on Windows
        return _windows_process_is_alive(pid)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def _windows_process_is_alive(pid: int) -> bool:  # pragma: no cover - Windows only
    import ctypes
    from ctypes import wintypes

    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    STILL_ACTIVE = 259
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.GetExitCodeProcess.restype = wintypes.BOOL
    kernel32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]

    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        # ERROR_ACCESS_DENIED (5): the process exists but we cannot query it.
        return ctypes.get_last_error() == 5
    try:
        code = wintypes.DWORD()
        if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
            return False
        return code.value == STILL_ACTIVE
    finally:
        kernel32.CloseHandle(handle)


@dataclass(frozen=True)
class StaleRunRecovery:
    """A ``running`` state whose process no longer exists, now marked interrupted."""

    previous: RunState
    recovered: RunState


def recover_stale_running_state(
    path: Path | None,
    *,
    is_alive: Callable[[int], bool] = process_is_alive,
) -> StaleRunRecovery | None:
    """Turn a ``running`` state left by a dead process into ``interrupted``.

    A reboot or hard kill never reaches the Python interrupt handler, so the
    file keeps saying ``running``. On the next launch this rewrites it as
    ``interrupted`` (``last_event`` names the cause) so the record reflects
    what happened and the loop can continue the in-progress task for the tag.
    Returns ``None`` when there is nothing to recover: no file, not
    ``running``, or the recorded pid is still alive (another run is active).
    A ``running`` record without a pid predates pid tracking and is treated
    as stale: the writer would have recorded its pid.
    """
    if path is None:
        return None
    result = read_state(path)
    if result.kind != "ok" or result.state is None:
        return None
    state = result.state
    if state.status is not RunStateStatus.RUNNING:
        return None
    if state.pid is not None and is_alive(state.pid):
        return None
    cause = (
        f"process {state.pid} is gone" if state.pid is not None else "no process id recorded"
    )
    recovered = RunState(
        cycle_number=state.cycle_number,
        total_cycles=state.total_cycles,
        phase=state.phase,
        task_id=state.task_id,
        task_title=state.task_title,
        agent_id=state.agent_id,
        run_id=state.run_id,
        last_event=f"recovered after unclean exit ({cause}) during {state.phase}",
        status=RunStateStatus.INTERRUPTED,
        updated_at=_utc_now_iso(),
        project_root=state.project_root,
        version=state.version,
        pid=state.pid,
        tag=state.tag,
        gate_id=state.gate_id,
        replan_kind=state.replan_kind,
    )
    write_state(path, recovered)
    return StaleRunRecovery(previous=state, recovered=recovered)


class RunStateTracker:
    """Persist cyclopsctl progress to disk during a run."""

    def __init__(
        self,
        path: Path | None,
        *,
        project_root: Path,
        tag: str | None = None,
    ) -> None:
        self.path = path
        self.project_root = project_root.resolve()
        self.tag = tag
        self._current: RunState | None = None

    @property
    def enabled(self) -> bool:
        return self.path is not None

    def persist(
        self,
        *,
        cycle_number: int,
        total_cycles: int,
        phase: str,
        last_event: str,
        task_id: int | None = None,
        task_title: str | None = None,
        agent_id: str | None = None,
        run_id: str | None = None,
        status: RunStateStatus = RunStateStatus.RUNNING,
        gate_id: str | None = None,
        replan_kind: str | None = None,
    ) -> None:
        if not self.enabled or self.path is None:
            return
        state = RunState(
            cycle_number=cycle_number,
            total_cycles=total_cycles,
            phase=phase,
            task_id=task_id,
            task_title=task_title,
            agent_id=agent_id,
            run_id=run_id,
            last_event=last_event,
            status=status,
            updated_at=_utc_now_iso(),
            project_root=str(self.project_root),
            pid=os.getpid(),
            tag=self.tag,
            gate_id=_optional_str(gate_id),
            replan_kind=_optional_str(replan_kind),
        )
        try:
            write_state(self.path, state)
        except OSError as exc:
            if not is_transient_replace_lock(exc):
                raise
            # state.json is crash-recovery bookkeeping. The next persist
            # writes a full snapshot, so a skipped one must not abort the run.
            logger.warning(
                "skipped run-state snapshot for %s after a sharing lock: %s",
                self.path,
                exc,
            )
            return
        self._current = state

    def mark_completed(self) -> None:
        if not self.enabled or self.path is None:
            return
        clear_state(self.path)
        self._current = None

    def mark_interrupted(
        self,
        *,
        cycle_number: int,
        phase: str,
        agent_id: str | None = None,
        run_id: str | None = None,
    ) -> None:
        if not self.enabled or self.path is None:
            return
        base = self._current
        self.persist(
            cycle_number=cycle_number,
            total_cycles=base.total_cycles if base is not None else cycle_number,
            phase=phase,
            last_event="run interrupted by user",
            task_id=base.task_id if base is not None else None,
            task_title=base.task_title if base is not None else None,
            agent_id=agent_id or (base.agent_id if base is not None else None),
            run_id=run_id or (base.run_id if base is not None else None),
            status=RunStateStatus.INTERRUPTED,
        )


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _optional_int(value: object) -> int | None:
    if value is None:
        return None
    return int(value)


def _optional_str(value: object) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


__all__ = [
    "DEFAULT_STATE_FILE",
    "RunState",
    "RunStateStatus",
    "RunStateTracker",
    "StaleRunRecovery",
    "StateReadResult",
    "clear_state",
    "default_state_path",
    "format_state_summary",
    "RegistryBusy",
    "is_transient_replace_lock",
    "lock_path_for",
    "process_is_alive",
    "release_lock",
    "read_state",
    "recover_stale_running_state",
    "resolve_state_path",
    "serialize_state",
    "try_lock",
    "write_atomic",
    "write_state",
]
