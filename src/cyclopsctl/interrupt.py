"""Graceful Ctrl+C handling for cyclopsctl runs (task 7)."""

from __future__ import annotations

import os
import signal
import sys
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from cyclopsctl.session import CycleSession

INTERRUPT_EXIT_CODE = 130


@dataclass
class DeskRunResultContext:
    """Desk paths and result metadata for early ``stopped`` writes (set by CLI integration)."""

    desk_dir: Path | None = None
    run_id: str | None = None
    cycles_finished: int = 0
    cycles_requested: int = 0
    tasks_added: int = 0
    tag: str = ""
    task_id: int | None = None


_desk_result_context = DeskRunResultContext()


def set_desk_run_result_context(
    *,
    desk_dir: Path | None,
    run_id: str | None,
    cycles_finished: int = 0,
    cycles_requested: int = 0,
    tasks_added: int = 0,
    tag: str = "",
    task_id: int | None = None,
) -> None:
    """Register desk integration state so the first stop writes ``stopped`` immediately."""
    global _desk_result_context
    _desk_result_context = DeskRunResultContext(
        desk_dir=desk_dir,
        run_id=run_id,
        cycles_finished=cycles_finished,
        cycles_requested=cycles_requested,
        tasks_added=tasks_added,
        tag=tag,
        task_id=task_id,
    )


def clear_desk_run_result_context() -> None:
    """Clear desk integration state when a run ends or integration is off."""
    global _desk_result_context
    _desk_result_context = DeskRunResultContext()


def update_desk_run_result_context(
    *,
    cycles_finished: int | None = None,
    cycles_requested: int | None = None,
    tasks_added: int | None = None,
    task_id: int | None = None,
) -> None:
    """Update live progress on the active desk result context, if set."""
    if _desk_result_context.desk_dir is None or _desk_result_context.run_id is None:
        return
    if cycles_finished is not None:
        _desk_result_context.cycles_finished = int(cycles_finished)
    if cycles_requested is not None:
        _desk_result_context.cycles_requested = int(cycles_requested)
    if tasks_added is not None:
        _desk_result_context.tasks_added = int(tasks_added)
    if task_id is not None:
        _desk_result_context.task_id = int(task_id)


def get_desk_run_result_context() -> DeskRunResultContext:
    """Return the active desk result context snapshot."""
    return _desk_result_context


def _write_desk_stopped_before_cleanup() -> None:
    ctx = _desk_result_context
    if ctx.desk_dir is None or ctx.run_id is None:
        return
    try:
        from cyclopsctl.desk_run import write_result_once

        extra: dict[str, int] = {}
        if ctx.tasks_added > 0:
            extra["tasks_added"] = ctx.tasks_added
        write_result_once(
            ctx.desk_dir,
            ctx.run_id,
            "stopped",
            INTERRUPT_EXIT_CODE,
            ctx.cycles_finished,
            ctx.cycles_requested,
            ctx.tag,
            ctx.task_id,
            "",
            "",
            **extra,
        )
    except Exception:
        pass


def _default_hard_exit() -> None:
    """Kill bridge trees and leave immediately (second Ctrl+C)."""
    try:
        from cyclopsctl.sdk_bridge import kill_active_bridges

        kill_active_bridges()
    except Exception:
        pass
    try:
        sys.stderr.write("cyclopsctl: forced exit (second interrupt)\n")
        sys.stderr.flush()
        sys.stdout.flush()
    except Exception:
        pass
    os._exit(INTERRUPT_EXIT_CODE)


class RunInterruptedError(RuntimeError):
    """Raised when the operator interrupts an in-progress cyclopsctl run."""

    def __init__(
        self,
        message: str = "Cyclopsctl run interrupted",
        *,
        cycle_number: int = 0,
        phase: str = "idle",
        agent_id: str | None = None,
        run_id: str | None = None,
        partial_result: object | None = None,
    ) -> None:
        super().__init__(message)
        self.exit_code = INTERRUPT_EXIT_CODE
        self.cycle_number = cycle_number
        self.phase = phase
        self.agent_id = agent_id
        self.run_id = run_id
        self.partial_result = partial_result


@dataclass
class RunInterruptController:
    """
    Cooperative shutdown requested by SIGINT.

    The first SIGINT sets ``stop_requested``, cancels the in-flight run
    (``run.cancel()``) before closing the active session, and runs registered
    cleanup callbacks (for example stopping Rich Live). The main loop checks
    ``stop_requested`` at safe points (including the runner watchdog and the
    retry path) and raises ``RunInterruptedError`` after cleanup.

    A second SIGINT while a stop is already pending hard-kills the bridge
    process tree and exits with ``INTERRUPT_EXIT_CODE`` immediately.
    """

    _stop_requested: threading.Event = field(default_factory=threading.Event)
    _callbacks: list[Callable[[], None]] = field(default_factory=list)
    _previous_handler: Any = field(default=None, init=False, repr=False)
    _active_session: CycleSession | None = field(default=None, init=False, repr=False)
    hard_exit_on_second_signal: bool = True
    hard_exit_fn: Callable[[], None] = field(default=_default_hard_exit, repr=False)
    _signal_count: int = field(default=0, init=False, repr=False)

    @property
    def stop_requested(self) -> bool:
        return self._stop_requested.is_set()

    @property
    def signal_count(self) -> int:
        return self._signal_count

    def request_stop(self) -> None:
        if not self._stop_requested.is_set():
            _write_desk_stopped_before_cleanup()
        self._stop_requested.set()
        session = self._active_session
        if session is not None:
            try:
                session.cancel_active_run()
            except Exception:
                pass
            try:
                session.close()
            except Exception:
                pass
        for callback in self._callbacks:
            try:
                callback()
            except Exception:
                pass

    def set_active_session(self, session: CycleSession | None) -> None:
        self._active_session = session

    def add_callback(self, callback: Callable[[], None]) -> None:
        self._callbacks.append(callback)

    def register(self) -> None:
        """Install the SIGINT handler for the current thread."""
        self._previous_handler = signal.signal(signal.SIGINT, self._on_sigint)

    def restore(self) -> None:
        """Restore the previous SIGINT handler."""
        if self._previous_handler is not None:
            signal.signal(signal.SIGINT, self._previous_handler)
            self._previous_handler = None

    def _on_sigint(self, signum: int, frame: object | None) -> None:
        self._signal_count += 1
        if self._signal_count > 1 and self.hard_exit_on_second_signal:
            self.hard_exit_fn()
            return
        self.request_stop()

    def raise_if_requested(
        self,
        *,
        cycle_number: int,
        phase: str,
        agent_id: str | None = None,
        run_id: str | None = None,
    ) -> None:
        if not self.stop_requested:
            return
        raise RunInterruptedError(
            cycle_number=cycle_number,
            phase=phase,
            agent_id=agent_id,
            run_id=run_id,
        )


__all__ = [
    "DeskRunResultContext",
    "INTERRUPT_EXIT_CODE",
    "RunInterruptController",
    "RunInterruptedError",
    "clear_desk_run_result_context",
    "get_desk_run_result_context",
    "set_desk_run_result_context",
    "update_desk_run_result_context",
]
