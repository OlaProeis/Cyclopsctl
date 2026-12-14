"""Interactive pipeline desk: draw the queue and run start, stop, and supervise."""

from __future__ import annotations

import hashlib
import logging
import os
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from queue import Empty, Queue
from typing import Any, Callable

from cyclopsctl.console import IDE_ENV_VARIABLES, detached_console_popen_kwargs
from cyclopsctl.desk import (
    PendingAction,
    SetupOutcome,
    _count_status,
    _cycles_to_spawn,
    _format_exit_code,
    _read_desk_run_result,
    _objective_open_for_tag,
    _resolve_no_remaining,
    _supervision_logger,
    _task_statuses,
    apply_outcome,
    build_row_run_argv,
    checkout_busy,
    describe_checkout,
    desk_lock_anchor,
    ingest_operator_runs,
    pump_waiting_actions,
    refresh_running_events,
    replace_argv_for_restart,
    sweep_finished_run_files,
    sweep_orphan_run_files,
)
from cyclopsctl.desk_queue import (
    ManualRun,
    QueueFile,
    Row,
    get_row,
    load_queue,
    save_queue,
)
from cyclopsctl.desk_run import (
    ENV_DESK_RUN_ID,
    ENV_NO_DESK,
    _desk_spawn_popen_kwargs,
    generate_run_id,
    run_lock_anchor,
    stop_request_path,
)
from cyclopsctl.desk_tui import DeskSupervisorCallbacks, DeskTUI
from cyclopsctl.tasks.lock import release_lock, try_lock

logger = logging.getLogger(__name__)

_STARTABLE_STATUSES = frozenset(
    {"queued", "partial", "needs_operator", "stopped", "failed", "crashed"}
)
_START_ALL_OPEN = frozenset({"queued", "failed", "crashed", "partial"})
_START_ALL_HOLD = frozenset({"stopped", "needs_operator"})
_START_ALL_DONE = frozenset({"completed", "skipped"})
_SKIP_TO_SKIPPED = frozenset(
    {"queued", "failed", "crashed", "partial", "stopped", "needs_operator"}
)
_SKIP_REFUSED = frozenset({"setup", "running", "waiting", "completed"})
_DELETE_REFUSED_STATUSES = frozenset({"setup", "running", "waiting"})
_LIVE_STATUSES = frozenset({"setup", "running", "waiting"})
_DESK_SOURCE_NAMES = (
    "desk.py",
    "desk_queue.py",
    "desk_run.py",
    "desk_session.py",
    "desk_tui.py",
    "failure_recovery.py",
)
_CODE_CHECK_INTERVAL_SECONDS = 5.0
_ALL_DONE_NOTICE = "All queued phases are completed or skipped."
_BRIDGE_ENV = (
    "CURSOR_SDK_BRIDGE_URL",
    "CURSOR_SDK_BRIDGE_TOKEN",
    "CURSOR_SDK_BRIDGE_AUTH_TOKEN",
)
_OWN_CONSOLE_ENV = "CYCLOPSCTL_OWN_CONSOLE"
_DESK_DIR_ENV = "CYCLOPSCTL_DESK_DIR"


def _desk_source_paths() -> list[Path]:
    root = Path(__file__).resolve().parent
    return [root / name for name in _DESK_SOURCE_NAMES]


def _stat_code_file(path: Path) -> tuple[Path, int | None, int | None]:
    try:
        stat = path.stat()
    except OSError:
        return (path, None, None)
    return (path, stat.st_mtime_ns, stat.st_size)


def _start_all_decision(queue: QueueFile) -> tuple[list[str], str | None]:
    """First unfinished orchestrator row decides whether ``s`` may run.

    Completed and skipped rows are omitted. A leading ``stopped`` or
    ``needs_operator`` row blocks the rest of the queue.
    """
    first: tuple[int, Row] | None = None
    for index, row in enumerate(queue.rows, start=1):
        if row.kind != "orchestrator" or row.status in _START_ALL_DONE:
            continue
        first = (index, row)
        break
    if first is None:
        return [], _ALL_DONE_NOTICE
    index, row = first
    if row.status in _START_ALL_HOLD:
        return [], (
            f"Row #{index} ({row.tag}) is {row.status}; "
            "press g on it to resume, or k to skip it."
        )
    if row.status not in _START_ALL_OPEN:
        return [], None
    chosen: list[str] = []
    started = False
    for item in queue.rows:
        if item.kind != "orchestrator":
            continue
        if item.id == row.id:
            started = True
        if not started or item.status in _START_ALL_DONE:
            continue
        chosen.append(item.id)
    return chosen, None


def _default_task_reader(project_root: Path) -> Callable[[str], Any]:
    def read(tag: str) -> list[dict[str, Any]]:
        from cyclopsctl.tasks.store import TaskStore

        store = TaskStore(project_root)
        resolved = tag.strip() if isinstance(tag, str) else ""
        if not resolved:
            resolved = store.current_tag()
        return store.get_tasks_for_tag(resolved)

    return read


def _file_sha256(path: Path) -> str | None:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return None


def _queue_blocks_start(queue: QueueFile, desk_dir: Path) -> bool:
    if queue.pipeline:
        return True
    if any(row.status in _LIVE_STATUSES for row in queue.rows):
        return True
    if any(run.status in _LIVE_STATUSES for run in queue.manual_runs):
        return True
    return checkout_busy(desk_dir)


def _ensure_python_argv(argv: list[str]) -> list[str]:
    if not argv:
        return [sys.executable, "-m", "cyclopsctl"]
    head = Path(argv[0]).name.lower()
    if head.startswith("python"):
        return list(argv)
    if argv[0] == "-m":
        return [sys.executable, *argv]
    if argv[0] == "cyclopsctl":
        return [sys.executable, "-m", *argv]
    if argv[0] == "run":
        return [sys.executable, "-m", "cyclopsctl", *argv]
    return list(argv)


def _run_argv(project_root: Path, row: Row, cycles: int) -> list[str]:
    return build_row_run_argv(project_root, row, cycles)


def _setup_argv(project_root: Path, row: Row) -> list[str]:
    return [
        sys.executable,
        "-m",
        "cyclopsctl.desk_setup",
        "--project-root",
        str(project_root),
        "--prd",
        row.prd,
        "--tag",
        row.tag,
        "--row-id",
        row.id,
    ]


def _child_env(desk_dir: Path, run_id: str) -> dict[str, str]:
    skip = set(IDE_ENV_VARIABLES) | set(_BRIDGE_ENV) | {ENV_NO_DESK, _OWN_CONSOLE_ENV}
    env = {key: value for key, value in os.environ.items() if key not in skip}
    env[ENV_DESK_RUN_ID] = run_id
    env[_DESK_DIR_ENV] = str(desk_dir.resolve())
    return env


def _write_stop_file(desk_dir: Path, run_id: str) -> None:
    path = stop_request_path(desk_dir, run_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        path.write_bytes(b"")


def _enable_utf8_console() -> None:
    """Use UTF-8 so table rules are box drawing, not question marks."""
    if sys.platform != "win32":
        return
    try:
        import ctypes

        ctypes.windll.kernel32.SetConsoleOutputCP(65001)
        ctypes.windll.kernel32.SetConsoleCP(65001)
    except (OSError, AttributeError):
        return


def _console_encoding() -> str:
    if sys.platform != "win32":
        return "utf-8"
    try:
        import ctypes

        code_page = int(ctypes.windll.kernel32.GetConsoleOutputCP())
    except (OSError, AttributeError, ValueError):
        return "utf-8"
    return f"cp{code_page}" if code_page else "utf-8"


def _bind_stdio_to_console() -> None:
    """Send stdin, stdout, and stderr to the console window.

    A desk started with ``CREATE_NEW_CONSOLE`` from a redirected parent keeps
    the parent's pipes. The new window is real, and nothing is written to it.
    """
    if sys.platform != "win32":
        return
    _enable_utf8_console()
    encoding = _console_encoding()
    try:
        conout = open("CONOUT$", "w", encoding=encoding, errors="replace", buffering=1)
        conin = open("CONIN$", "r", encoding=encoding, errors="replace")
    except OSError:
        return
    os.dup2(conout.fileno(), 1)
    os.dup2(conout.fileno(), 2)
    os.dup2(conin.fileno(), 0)
    sys.stdout = open(1, "w", encoding=encoding, errors="replace", buffering=1, closefd=False)
    sys.stderr = open(2, "w", encoding=encoding, errors="replace", buffering=1, closefd=False)
    sys.stdin = open(0, "r", encoding=encoding, errors="replace", closefd=False)
    conout.close()
    conin.close()


def _prepare_console(project_root: Path) -> None:
    """Name the desk window before the live view starts."""
    _bind_stdio_to_console()
    if sys.platform != "win32":
        return
    try:
        import ctypes

        set_title = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_wchar_p)(
            ("SetConsoleTitleW", ctypes.windll.kernel32)
        )
        set_title(f"cyclopsctl pipeline desk – {project_root}")
    except (OSError, AttributeError):
        pass


def _visible_console_size() -> tuple[int, int] | None:
    """Size of the desk window, in columns and rows.

    Rich ignores a width on its own when it decides the console is not a
    terminal, and otherwise asks the process standard handle. That handle is
    still the parent's pipe when the desk is started from Cursor.
    """
    if sys.platform != "win32":
        return None
    try:
        import ctypes
        import msvcrt
        from ctypes import wintypes

        class _Coord(ctypes.Structure):
            _fields_ = [("X", wintypes.SHORT), ("Y", wintypes.SHORT)]

        class _Rect(ctypes.Structure):
            _fields_ = [
                ("Left", wintypes.SHORT),
                ("Top", wintypes.SHORT),
                ("Right", wintypes.SHORT),
                ("Bottom", wintypes.SHORT),
            ]

        class _BufferInfo(ctypes.Structure):
            _fields_ = [
                ("dwSize", _Coord),
                ("dwCursorPosition", _Coord),
                ("wAttributes", wintypes.WORD),
                ("srWindow", _Rect),
                ("dwMaximumWindowSize", _Coord),
            ]

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.GetConsoleScreenBufferInfo.argtypes = [
            wintypes.HANDLE,
            ctypes.POINTER(_BufferInfo),
        ]
        kernel32.GetConsoleScreenBufferInfo.restype = wintypes.BOOL
        info = _BufferInfo()
        if not kernel32.GetConsoleScreenBufferInfo(
            msvcrt.get_osfhandle(1), ctypes.byref(info)
        ):
            return None
        width = int(info.srWindow.Right) - int(info.srWindow.Left) + 1
        height = int(info.srWindow.Bottom) - int(info.srWindow.Top) + 1
    except (OSError, AttributeError, ValueError):
        return None
    if width < 40 or height < 8:
        return None
    return width, height


def _desk_console():
    from rich.console import Console

    size = _visible_console_size()
    if size is None:
        return Console(force_terminal=True, highlight=False)
    width, height = size
    return Console(
        force_terminal=True,
        highlight=False,
        width=width,
        height=height,
    )


class DeskSession:
    """Queue mutations and child supervision for one desk process."""

    def __init__(
        self,
        project_root: Path,
        desk_dir: Path,
        *,
        popen: Callable[..., Any] | None = None,
        task_reader: Callable[[str], Any] | None = None,
        sleep_fn: Callable[[float], None] | None = None,
        reload_fn: Callable[[], None] | None = None,
    ) -> None:
        self.project_root = project_root.expanduser().resolve()
        self.desk_dir = desk_dir
        self._popen = popen or subprocess.Popen
        self._task_reader = task_reader or _default_task_reader(self.project_root)
        self._sleep = sleep_fn or time.sleep
        self._reload_fn = reload_fn
        self.last_notice: str | None = None
        self._code_snapshots = [_stat_code_file(path) for path in _desk_source_paths()]
        self._code_changed = False
        self._code_checked_at = 0.0
        self._commands: Queue[tuple[Any, ...]] = Queue()
        self._runs: dict[str, Any] = {}
        self._lock_watches: set[str] = set()
        self._waiting: list[PendingAction] = []
        self._had_tasks: dict[str, bool] = {}
        self._restart_timing: dict[str, tuple[float, int]] = {}
        self._batch_advanced_model: str | None = None
        self._start_pending = threading.Event()
        self._log = _supervision_logger(desk_dir)

    def callbacks(self) -> DeskSupervisorCallbacks:
        return DeskSupervisorCallbacks(
            add_row=self.enqueue_add,
            delete_row=self.enqueue_delete,
            start_all_queued=self.enqueue_start_all,
            start_selection=self.enqueue_start_selection,
            set_advanced_model=self.set_batch_advanced_model,
            stop_current=self.enqueue_stop,
            quit=lambda: None,
            is_busy=self.is_busy,
            busy_message=self.busy_message,
            toggle_skip=self.enqueue_toggle_skip,
            reload_if_idle=self.reload_if_idle,
            code_changed_on_disk=self.code_changed_on_disk,
        )

    def enqueue_add(self, row: Row) -> None:
        self._commands.put(("add", row))

    def enqueue_delete(self, row_id: str) -> None:
        self._commands.put(("delete", row_id))

    def set_batch_advanced_model(self, model: str) -> None:
        """Save the complexity 9-10 family used by every row in this start."""
        chosen = model.strip().lower()
        if chosen not in {"neon", "opus", "fable", "grok"}:
            return
        self._batch_advanced_model = chosen
        from cyclopsctl.project_setup import _persist_advanced_model

        _persist_advanced_model(self.project_root / "cyclopsctl.toml", chosen)

    def enqueue_start_all(self) -> None:
        self._start_pending.set()
        self._commands.put(("start_all", None))

    def enqueue_start_selection(self, row_ids: list[str]) -> None:
        self._start_pending.set()
        self._commands.put(("start_sel", list(row_ids)))

    def enqueue_stop(self, target: str) -> None:
        self._commands.put(("stop", target))

    def enqueue_toggle_skip(self, row_id: str) -> None:
        """Queue a skip/unskip for one row. Live and completed rows are refused."""
        self._commands.put(("skip", row_id))

    def code_changed_on_disk(self) -> bool:
        """True when a snapshotted desk module changed. Stats at most every 5s."""
        now = time.monotonic()
        if (
            self._code_checked_at > 0
            and (now - self._code_checked_at) < _CODE_CHECK_INTERVAL_SECONDS
        ):
            return self._code_changed
        self._code_checked_at = now
        current = [_stat_code_file(path) for path, _mtime, _size in self._code_snapshots]
        self._code_changed = current != self._code_snapshots
        return self._code_changed

    def reload_if_idle(self) -> str | None:
        """Re-exec the desk when nothing is running. Busy checkouts are refused."""
        if self.is_busy():
            return "checkout is busy"
        release_lock(desk_lock_anchor(self.desk_dir))
        if self._reload_fn is not None:
            self._reload_fn()
            return None
        argv = [
            sys.executable,
            "-m",
            "cyclopsctl.desk",
            "--project-root",
            str(self.project_root),
        ]
        os.execv(sys.executable, argv)
        return None

    def is_busy(self) -> bool:
        if self._start_pending.is_set():
            return True
        try:
            queue = load_queue(self.desk_dir)
        except OSError:
            return False
        return _queue_blocks_start(queue, self.desk_dir)

    def busy_message(self) -> str:
        try:
            queue = load_queue(self.desk_dir)
        except OSError:
            return "checkout is busy"
        return describe_checkout(self.desk_dir, queue) or "checkout is busy"

    def watch_live_locks(self) -> None:
        """Remember registrations whose run lock is already held."""
        runs = self.desk_dir / "runs"
        if not runs.is_dir():
            return
        for path in sorted(runs.glob("*.json")):
            run_id = path.stem
            anchor = run_lock_anchor(self.desk_dir, run_id)
            if try_lock(anchor):
                release_lock(anchor)
                continue
            self._lock_watches.add(run_id)

    def tick(self) -> None:
        """Apply queued keys, finish setup, and reap ended runs."""
        self._sync_operator_runs()
        self._drain_commands()
        self._run_pending_setup()
        self._reap()
        self._pump_waiting()
        self._sweep_finished_files()

    def _sync_operator_runs(self) -> None:
        """Show launches started outside the desk and follow their state file."""
        queue = load_queue(self.desk_dir)
        changed, _ = ingest_operator_runs(self.desk_dir, queue)
        if refresh_running_events(self.desk_dir, queue):
            changed = True
        if changed:
            save_queue(self.desk_dir, queue)
        self._lock_watches.update(
            run.run_id
            for run in queue.manual_runs
            if run.status == "running" and run.run_id and run.run_id not in self._runs
        )
        sweep_orphan_run_files(self.desk_dir, queue)

    def _sweep_finished_files(self) -> None:
        try:
            queue = load_queue(self.desk_dir)
        except OSError:
            return
        sweep_finished_run_files(self.desk_dir, queue)

    def _drain_commands(self) -> None:
        while True:
            try:
                command = self._commands.get_nowait()
            except Empty:
                return
            kind = command[0]
            try:
                if kind == "add":
                    self._apply_add(command[1])
                elif kind == "delete":
                    self._apply_delete(command[1])
                elif kind == "start_all":
                    self._apply_start(None)
                elif kind == "start_sel":
                    self._apply_start(list(command[1]))
                elif kind == "stop":
                    self._apply_stop(str(command[1]))
                elif kind == "skip":
                    self._apply_toggle_skip(str(command[1]))
            except Exception:
                self._log.exception("desk command %s failed", kind)
                if kind in {"start_all", "start_sel"}:
                    self._start_pending.clear()

    def _apply_add(self, row: Row) -> None:
        queue = load_queue(self.desk_dir)
        if any(existing.tag == row.tag for existing in queue.rows):
            return
        queue.rows.append(row)
        save_queue(self.desk_dir, queue)

    def _apply_delete(self, row_id: str) -> None:
        queue = load_queue(self.desk_dir)
        row = get_row(queue, row_id)
        if row is None or row.status in _DELETE_REFUSED_STATUSES:
            return
        queue.rows = [item for item in queue.rows if item.id != row_id]
        queue.pipeline = [item for item in queue.pipeline if item != row_id]
        save_queue(self.desk_dir, queue)

    def _apply_start(self, row_ids: list[str] | None) -> None:
        try:
            queue = load_queue(self.desk_dir)
            if _queue_blocks_start(queue, self.desk_dir):
                return
            if row_ids is None:
                chosen, notice = _start_all_decision(queue)
                self.last_notice = notice
            else:
                chosen = self._chosen_ids(queue, row_ids)
                self.last_notice = None
            if not chosen:
                return
            queue.pipeline = chosen
            advanced = self._batch_advanced_model
            for row in queue.rows:
                if row.id in chosen:
                    row.restarts_used = 0
                    row.restart_done_seen = None
                    row.immediate_deaths = 0
                    row.last_failure_fingerprint = ""
                    self._restart_timing.pop(row.id, None)
                    if advanced is not None:
                        row.fable_enabled = advanced == "fable"
            first = get_row(queue, chosen[0])
            if first is None:
                queue.pipeline.clear()
                save_queue(self.desk_dir, queue)
                return
            first.status = "setup"
            first.last_event = "setup started"
            save_queue(self.desk_dir, queue)
        finally:
            self._start_pending.clear()

    def _apply_toggle_skip(self, row_id: str) -> str | None:
        queue = load_queue(self.desk_dir)
        row = get_row(queue, row_id)
        if row is None:
            return None
        if row.status in _SKIP_REFUSED:
            self.last_notice = f"cannot skip row while {row.status}"
            return self.last_notice
        if row.status == "skipped":
            row.status = "queued"
            row.last_event = "restored to queue"
        elif row.status in _SKIP_TO_SKIPPED:
            row.status = "skipped"
            row.last_event = "skipped by operator"
        else:
            return None
        save_queue(self.desk_dir, queue)
        self.last_notice = None
        return None

    def _chosen_ids(self, queue: QueueFile, row_ids: list[str] | None) -> list[str]:
        if row_ids is None:
            chosen, _notice = _start_all_decision(queue)
            return chosen
        wanted = set(row_ids)
        return [
            row.id
            for row in queue.rows
            if row.id in wanted
            and row.kind == "orchestrator"
            and row.status in _STARTABLE_STATUSES
        ]

    def _apply_stop(self, target: str) -> None:
        queue = load_queue(self.desk_dir)
        row = get_row(queue, target)
        if row is None:
            row = next((item for item in queue.rows if item.run_id == target), None)
        manual = next((item for item in queue.manual_runs if item.run_id == target), None)
        if row is None and manual is None:
            if target:
                _write_stop_file(self.desk_dir, target)
            return
        if row is not None:
            self._stop_row(queue, row)
        if manual is not None:
            self._stop_manual(queue, manual)
        save_queue(self.desk_dir, queue)

    def _stop_row(self, queue: QueueFile, row: Row) -> None:
        status = row.status
        if status == "setup":
            row.status = "stopped"
            row.last_event = "stopped during setup"
            queue.pipeline.clear()
            return
        if status == "waiting":
            row.status = "stopped"
            row.last_event = "restart cancelled"
            self._drop_waiting(row.run_id)
            queue.pipeline.clear()
            return
        if row.run_id:
            _write_stop_file(self.desk_dir, row.run_id)
        queue.pipeline.clear()

    def _stop_manual(self, queue: QueueFile, manual: ManualRun) -> None:
        if manual.status == "waiting":
            manual.status = "stopped"
            manual.last_event = "restart cancelled"
            self._drop_waiting(manual.run_id)
            return
        if manual.run_id:
            _write_stop_file(self.desk_dir, manual.run_id)

    def _drop_waiting(self, run_id: str | None) -> None:
        if not run_id:
            return
        self._waiting = [action for action in self._waiting if action.run_id != run_id]

    def _run_pending_setup(self) -> None:
        queue = load_queue(self.desk_dir)
        if not queue.pipeline:
            return
        row = get_row(queue, queue.pipeline[0])
        if row is None or row.status != "setup":
            return
        self._had_tasks[row.id] = self._tag_has_tasks(row.tag)
        try:
            proc = self._popen(
                _setup_argv(self.project_root, row),
                cwd=str(self.project_root),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                **detached_console_popen_kwargs(),
            )
        except OSError as exc:
            self._log.warning("could not start setup for %s: %s", row.id, exc)
            row.status = "failed"
            row.last_event = f"setup failed ({exc})"
            queue.pipeline.clear()
            save_queue(self.desk_dir, queue)
            return
        code = self._wait_setup(row.id, proc)
        queue = load_queue(self.desk_dir)
        current = get_row(queue, row.id)
        if current is None or code is None or current.status == "stopped":
            return
        try:
            self._finish_setup(queue, current, code)
        except Exception:
            self._log.exception("setup for %s failed after exit %s", row.id, code)
            current.status = "failed"
            current.last_event = "setup failed"
            queue.pipeline.clear()
        save_queue(self.desk_dir, queue)

    def _wait_setup(self, row_id: str, proc: Any) -> int | None:
        while True:
            code = proc.poll()
            if code is not None:
                return int(code)
            self._drain_commands()
            if self._row_status(row_id) == "stopped":
                return None
            self._sleep(0.2)

    def _row_status(self, row_id: str) -> str | None:
        row = get_row(load_queue(self.desk_dir), row_id)
        return None if row is None else row.status

    def _tag_has_tasks(self, tag: str) -> bool:
        try:
            payload = self._task_reader(tag)
        except Exception:
            self._log.exception("could not read tasks for tag %s", tag)
            return False
        if isinstance(payload, dict):
            payload = payload.get("tasks", [])
        return bool(payload)

    def _finish_setup(self, queue: QueueFile, row: Row, code: int) -> None:
        if code != 0:
            row.status = "failed"
            row.last_event = f"setup failed ({code})"
            queue.pipeline.clear()
            return
        self._note_prd_hash(row)
        spawned = self._spawn_run_for_row(queue, row)
        if spawned is None and row.status == "setup":
            row.status = "failed"
            row.last_event = "could not start run"
            queue.pipeline.clear()

    def _note_prd_hash(self, row: Row) -> None:
        prd_path = Path(row.prd)
        if not prd_path.is_absolute():
            prd_path = self.project_root / prd_path
        digest = _file_sha256(prd_path)
        had_tasks = self._had_tasks.get(row.id, False)
        if had_tasks and row.prd_sha256 and digest and row.prd_sha256 != digest:
            row.last_event = "PRD changed after it was parsed and was not parsed again"
            return
        if digest and not had_tasks:
            row.prd_sha256 = digest
        row.last_event = "setup ready"

    def _spawn_run_for_row(
        self,
        queue: QueueFile,
        row: Row,
        cycles: int | None = None,
        *,
        announce: bool = True,
    ) -> str | None:
        if cycles is None:
            cycles = _cycles_to_spawn(row, self._task_reader)
        if cycles <= 0:
            if _objective_open_for_tag(self.project_root, row.tag):
                cycles = 1
            else:
                self._finish_without_run(queue, row)
                return None
        done = _count_status(_task_statuses(self._task_reader, row.tag), "done")
        run_id = generate_run_id()
        spawned = self._spawn_from_argv(row, _run_argv(self.project_root, row, cycles), run_id=run_id)
        if spawned is None:
            return None
        row.run_id = spawned
        row.status = "running"
        row.done_at_start = done
        row.last_spawn_at = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
        if announce and not row.last_event.startswith("PRD changed"):
            row.last_event = f"run started; {cycles} cycles"
        return spawned

    def _finish_without_run(self, queue: QueueFile, row: Row) -> None:
        outcome = _resolve_no_remaining(row, self._task_reader)
        if outcome != "completed":
            queue.pipeline.clear()
            return
        queue.pipeline = [row_id for row_id in queue.pipeline if row_id != row.id]
        if not queue.pipeline:
            return
        nxt = get_row(queue, queue.pipeline[0])
        if nxt is None:
            queue.pipeline.clear()
            return
        nxt.status = "setup"
        nxt.last_event = "setup started"
        nxt.restarts_used = 0
        nxt.restart_done_seen = None
        self._restart_timing.pop(nxt.id, None)

    def _spawn_from_argv(
        self,
        target: Row | ManualRun,
        argv: list[str],
        *,
        run_id: str | None = None,
    ) -> str | None:
        run_id = run_id or generate_run_id()
        cwd = target.cwd if isinstance(target, ManualRun) else str(self.project_root)
        try:
            proc = self._popen(
                _ensure_python_argv(argv),
                cwd=str(cwd),
                env=_child_env(self.desk_dir, run_id),
                **_desk_spawn_popen_kwargs(),
            )
        except OSError as exc:
            self._log.warning("could not spawn run %s: %s", run_id, exc)
            return None
        self._runs[run_id] = proc
        return run_id

    def _reap(self) -> None:
        queue = load_queue(self.desk_dir)
        changed = False
        for run_id, proc in list(self._runs.items()):
            exit_code = proc.poll()
            if exit_code is None:
                continue
            self._runs.pop(run_id, None)
            self._lock_watches.discard(run_id)
            result = _read_desk_run_result(self.desk_dir, run_id, self._log)
            if result is None:
                self._log.warning(
                    "run %s exited without result (exit_code=%s)",
                    run_id,
                    _format_exit_code(exit_code),
                )
            queue = self._apply_finished(queue, run_id, result, exit_code=exit_code)
            changed = True
        for run_id in list(self._lock_watches):
            if run_id in self._runs:
                continue
            anchor = run_lock_anchor(self.desk_dir, run_id)
            if not try_lock(anchor):
                continue
            release_lock(anchor)
            self._lock_watches.discard(run_id)
            result = _read_desk_run_result(self.desk_dir, run_id, self._log)
            queue = self._apply_finished(queue, run_id, result)
            changed = True
        if changed:
            save_queue(self.desk_dir, queue)

    def _apply_finished(
        self,
        queue: QueueFile,
        run_id: str,
        result: dict[str, Any] | None,
        *,
        exit_code: int | None = None,
    ) -> QueueFile:
        host_pressure = isinstance(result, dict) and result.get("outcome") == "host_pressure"

        def spawn_setup(row: Row) -> SetupOutcome:
            if checkout_busy(self.desk_dir):
                row.last_event = "waiting for checkout"
                self._waiting.append(
                    PendingAction("advance", run_id, finished_row_id="")
                )
                return SetupOutcome("deferred", "waiting for checkout")
            self._had_tasks[row.id] = self._tag_has_tasks(row.tag)
            try:
                proc = self._popen(
                    _setup_argv(self.project_root, row),
                    cwd=str(self.project_root),
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    **detached_console_popen_kwargs(),
                )
            except OSError as exc:
                return SetupOutcome("failed", f"setup failed ({exc})")
            code = self._wait_setup(row.id, proc)
            if code is None or self._row_status(row.id) == "stopped":
                row.last_event = "stopped during setup"
                return SetupOutcome("deferred", "stopped during setup")
            if code != 0:
                return SetupOutcome("failed", f"setup failed ({code})")
            self._note_prd_hash(row)
            return SetupOutcome("ok")

        def spawn_run(target: Row | ManualRun, cycles: int) -> str | None:
            if isinstance(target, Row):
                return self._spawn_run_for_row(queue, target, cycles, announce=False)
            argv = replace_argv_for_restart(list(target.argv), cycles)
            spawned = self._spawn_from_argv(target, argv)
            if spawned is not None:
                target.last_spawn_at = (
                    datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
                )
            return spawned

        updated = apply_outcome(
            self.desk_dir,
            queue,
            run_id,
            result,  # type: ignore[arg-type]
            self._task_reader,
            spawn_setup,
            spawn_run,
            exit_code=exit_code,
        )
        raw_requests = getattr(updated, "restart_requests", None)
        requests = list(raw_requests) if isinstance(raw_requests, list) else []
        if isinstance(raw_requests, list):
            raw_requests.clear()
        for item in requests:
            if isinstance(item, dict) and isinstance(item.get("run_id"), str):
                self._waiting.append(
                    PendingAction(
                        "restart",
                        item["run_id"],
                        host_pressure=host_pressure,
                        result=result,  # type: ignore[arg-type]
                        exit_code=exit_code,
                    )
                )
        return updated

    def _pump_waiting(self) -> None:
        if not self._waiting:
            return
        queue = load_queue(self.desk_dir)

        def spawn_restart(
            target: Row | ManualRun,
            argv: list[str],
            *,
            run_id: str | None = None,
        ) -> str | None:
            return self._spawn_from_argv(target, argv, run_id=run_id)

        def spawn_setup(row: Row) -> SetupOutcome:
            self._had_tasks[row.id] = self._tag_has_tasks(row.tag)
            code = self._blocking_setup(row)
            if code != 0:
                return SetupOutcome("failed", f"setup failed ({code})")
            return SetupOutcome("ok")

        def spawn_pipeline(target: Row | ManualRun, cycles: int) -> str | None:
            if not isinstance(target, Row):
                argv = replace_argv_for_restart(list(target.argv), cycles)
                return self._spawn_from_argv(target, argv)
            return self._spawn_run_for_row(queue, target, cycles, announce=False)

        pump_waiting_actions(
            self.desk_dir,
            queue,
            self._waiting,
            self._task_reader,
            spawn_restart,
            sleep_fn=self._sleep,
            checkout_busy_fn=lambda _desk_dir: checkout_busy(self.desk_dir),
            spawn_setup_child=spawn_setup,
            spawn_pipeline_run=spawn_pipeline,
            restart_timing=self._restart_timing,
        )

    def _blocking_setup(self, row: Row) -> int:
        try:
            proc = self._popen(
                _setup_argv(self.project_root, row),
                cwd=str(self.project_root),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                **detached_console_popen_kwargs(),
            )
        except OSError as exc:
            self._log.warning("could not start setup for %s: %s", row.id, exc)
            return 1
        code = self._wait_setup(row.id, proc)
        return 1 if code is None else code


def run_interactive_desk(project_root: Path, desk_dir: Path) -> None:
    """Draw the pipeline desk and supervise its children until the operator quits."""
    root = project_root.expanduser().resolve()
    _prepare_console(root)
    session = DeskSession(root, desk_dir)
    session.watch_live_locks()
    stop = threading.Event()

    def _loop() -> None:
        while not stop.is_set():
            try:
                session.tick()
            except Exception:
                logger.exception("desk session tick failed")
            if stop.wait(0.4):
                return

    thread = threading.Thread(target=_loop, name="cyclopsctl-desk-session", daemon=True)
    thread.start()
    try:
        DeskTUI(
            desk_dir,
            root,
            session.callbacks(),
            console=_desk_console(),
        ).run_live(screen=False)
    finally:
        stop.set()
        thread.join(timeout=2.0)
