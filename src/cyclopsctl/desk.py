"""Pipeline desk process: lock, ``desk.json``, queue load, and lifecycle hooks."""

from __future__ import annotations

import argparse
from collections.abc import Mapping
from dataclasses import dataclass
import inspect
import json
import logging
import os
import sys
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from queue import Queue
from typing import Any, Callable, Literal, TypedDict

from cyclopsctl.desk_queue import (
    DeskQueueCorruptError,
    ManualRun,
    QueueFile,
    Row,
    get_row,
    load_queue,
    resolve_queue_path,
    save_queue,
)
_TASK_RUNNABLE_STATUSES = frozenset({"pending", "in-progress"})


def task_status_is_runnable(status: str | None) -> bool:
    """Whether a task status may still drive desk cycle / continuation logic."""
    return (status or "").strip() in _TASK_RUNNABLE_STATUSES
from cyclopsctl.desk_run import result_path, run_lock_anchor, stop_request_path
from cyclopsctl.failure_recovery import RecoveryDecision, recover_failed_run
from cyclopsctl.host import (
    MEMORY_HEADROOM_MIN_FRACTION,
    MEMORY_HEADROOM_POLL_SECONDS,
    MemoryStatus,
    memory_status as host_memory_status,
)
from cyclopsctl.state import read_state, write_atomic
from cyclopsctl.tasks.lock import release_lock, try_lock

logger = logging.getLogger(__name__)

_RESULT_STATUS = {
    "completed": "completed",
    "needs_operator": "needs_operator",
    "stopped": "stopped",
    "failed": "failed",
    "host_pressure": "waiting",
    "sharing_lock": "waiting",
}

_RESTART_IDLE_STATUSES = frozenset({"setup", "waiting"})
_LIVE_QUEUE_STATUSES = frozenset({"setup", "running", "waiting"})
_FINISHED_RUN_STATUSES = frozenset(
    {
        "waiting",
        "completed",
        "partial",
        "needs_operator",
        "stopped",
        "failed",
        "crashed",
    }
)
_ANOTHER_LIVE = "another run is already live"
_LAUNCH_EVENT = "started from launch"
_CRASH_EVENT = "desk restarted: no result found"
_RESTART_EVENT = "desk restarted"
_SUPERVISION_LOCK_POLL_SECONDS = 2.0
_SUPERVISION_HANDLE_POLL_SECONDS = 0.05
_DESK_LOG_NAME = "desk.log"
_MAX_RESTARTS_WITHOUT_PROGRESS = 3
_IMMEDIATE_DEATH_SECONDS = 15.0
_IMMEDIATE_DEATHS_BEFORE_CRASH = 2
_HOST_PRESSURE_MAX_WAIT_SECONDS = 600.0
_CHECKOUT_BUSY_ERROR = "checkout is busy"
_SUPERVISION_LOGGER_NAME = "cyclopsctl.desk.supervision"
_WINDOWS_NATIVE_CRASH_CODES = frozenset({0xC0000005, 0xC0000409})
_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)

DESK_JSON_NAME = "desk.json"


@dataclass(frozen=True)
class SetupOutcome:
    """Typed outcome returned by ``spawn_setup_child``."""

    status: Literal["ok", "deferred", "failed"] = "ok"
    error: str = ""


class DeskRunResult(TypedDict, total=False):
    """Parsed ``results/<run-id>.json`` payload for supervision events."""

    run_id: str
    outcome: str
    exit_code: int
    cycles_finished: int
    cycles_requested: int
    tasks_added: int
    tag: str
    task_id: int | None
    error_type: str
    reason: str
    failure_class: str
    failure_fingerprint: str
    internal_error_bundle: str


def _timestamp_to_iso(ts: float) -> str:
    return (_EPOCH + timedelta(seconds=ts)).isoformat().replace("+00:00", "Z")


def _iso_to_timestamp(value: str | None) -> float | None:
    if not value or not isinstance(value, str):
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return (dt - _EPOCH).total_seconds()


def _is_native_crash_exit_code(exit_code: int | None) -> bool:
    if exit_code is None or isinstance(exit_code, bool):
        return False
    return (exit_code & 0xFFFFFFFF) in _WINDOWS_NATIVE_CRASH_CODES


def _crash_log_modified_after(desk_dir: Path, last_spawn_at: str | None) -> bool:
    spawn_ts = _iso_to_timestamp(last_spawn_at)
    if spawn_ts is None:
        return False
    crash_log = _desk_log_path(desk_dir).parent / "crash.log"
    if not crash_log.is_file():
        return False
    try:
        return crash_log.stat().st_mtime > spawn_ts
    except OSError:
        return False


def _detect_native_crash(
    desk_dir: Path,
    target: Row | ManualRun,
    exit_code: int | None = None,
) -> bool:
    code = exit_code if exit_code is not None else target.last_exit_code
    if _is_native_crash_exit_code(code):
        return True
    return _crash_log_modified_after(desk_dir, target.last_spawn_at)


def _load_desk_config(desk_dir: Path) -> Any:
    from cyclopsctl.config import (
        DeskConfig,
        discover_config_path,
        load_config_file,
        parse_desk_config,
    )
    from cyclopsctl.errors import ConfigError

    project_root = _desk_project_root(desk_dir)
    config_path = discover_config_path(None, project_root)
    if config_path is None:
        return DeskConfig()
    try:
        file_cfg = load_config_file(config_path)
        return parse_desk_config({}, file_cfg)
    except (OSError, ConfigError) as exc:
        logger.warning("using default [desk] config (%s): %s", config_path, exc)
        return DeskConfig()


def write_restart_context(
    desk_dir: Path,
    new_run_id: str,
    *,
    previous_run_id: str,
    attempt: int,
    reason: str = "",
    error_type: str = "",
    failure_class: str = "",
    task_id: int | None = None,
    native_crash: bool = False,
) -> Path:
    """Write ``.cyclopsctl/desk/restart-context/<new-run-id>.json`` atomically."""
    path = desk_dir / "restart-context" / f"{new_run_id}.json"
    payload = (
        json.dumps(
            {
                "previous_run_id": previous_run_id,
                "attempt": attempt,
                "reason": reason,
                "error_type": error_type,
                "failure_class": failure_class,
                "task_id": task_id,
                "native_crash": native_crash,
            },
            indent=2,
            sort_keys=True,
        )
        + "\n"
    )
    write_atomic(path, payload)
    return path


def desk_dir_for(project_root: Path) -> Path:
    return project_root.resolve() / ".cyclopsctl" / "desk"


def desk_lock_anchor(desk_dir: Path) -> Path:
    """Path for ``try_lock``; the sidecar file is ``desk_dir/desk.lock``."""
    return desk_dir / "desk"


def desk_json_path(desk_dir: Path) -> Path:
    return desk_dir / DESK_JSON_NAME


def logs_dir_for(project_root: Path) -> Path:
    return project_root.resolve() / ".cyclopsctl" / "logs"


def _utc_started_at() -> str:
    return (
        datetime.now(timezone.utc)
        .replace(microsecond=0)
        .isoformat()
        .replace("+00:00", "Z")
    )


def write_desk_json(desk_dir: Path, project_root: Path) -> None:
    """Write informational ``desk.json`` (not used for liveness)."""
    payload = json.dumps(
        {
            "pid": os.getpid(),
            "project_root": str(project_root.resolve()),
            "started_at": _utc_started_at(),
        },
        indent=2,
        sort_keys=True,
    ) + "\n"
    write_atomic(desk_json_path(desk_dir), payload)


def _load_registration(path: Path) -> dict[str, Any] | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        logger.warning("skipping corrupt registration %s: %s", path, exc)
        return None
    if not isinstance(data, dict):
        logger.warning("skipping corrupt registration %s: not an object", path)
        return None
    return data


def _load_result(path: Path) -> dict[str, Any] | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        logger.warning("unreadable result %s: %s", path, exc)
        return None
    if not isinstance(data, dict):
        logger.warning("unreadable result %s: not an object", path)
        return None
    return data


def _rows_for_run(queue: QueueFile, run_id: str) -> list[Row]:
    return [row for row in queue.rows if row.run_id == run_id]


def _manual_runs_for_run(queue: QueueFile, run_id: str) -> list[ManualRun]:
    return [run for run in queue.manual_runs if run.run_id == run_id]


def _set_run_status(queue: QueueFile, run_id: str, status: str, last_event: str) -> set[str]:
    touched: set[str] = set()
    for row in _rows_for_run(queue, run_id):
        row.status = status  # type: ignore[assignment]
        row.last_event = last_event
        touched.add(row.id)
    for run in _manual_runs_for_run(queue, run_id):
        run.status = status  # type: ignore[assignment]
        run.last_event = last_event
    return touched


def _result_tasks_added(result: Mapping[str, Any] | None) -> int:
    if result is None:
        return 0
    value = result.get("tasks_added")
    if isinstance(value, int) and not isinstance(value, bool) and value > 0:
        return value
    return 0


def _apply_tasks_added_to_target(target: Row | ManualRun, tasks_added: int) -> None:
    """Grow integer task budgets when replanning inserted tasks during the run."""
    if tasks_added <= 0:
        return
    if isinstance(target, Row):
        if isinstance(target.cycles, int) and not isinstance(target.cycles, bool):
            target.cycles += tasks_added
    elif isinstance(target.cycles_requested, int) and not isinstance(
        target.cycles_requested, bool
    ):
        target.cycles_requested += tasks_added


def _apply_result_to_row(desk_dir: Path, run_id: str, queue: QueueFile) -> bool:
    """Apply ``results/<run-id>.json`` onto the matching row and manual run.

    Shared with later supervision. Does not advance or clear the pipeline.
    Returns False when the result file is missing or unreadable.
    """
    path = result_path(desk_dir, run_id)
    if not path.is_file():
        return False
    payload = _load_result(path)
    if payload is None:
        return False
    outcome = payload.get("outcome")
    status = _RESULT_STATUS.get(outcome) if isinstance(outcome, str) else None
    if status is None:
        logger.warning("result %s has no usable outcome: %r", path, outcome)
        return False
    reason = payload.get("reason")
    last_event = reason.strip() if isinstance(reason, str) and reason.strip() else f"result {outcome}"
    rows = _rows_for_run(queue, run_id)
    manual_runs = _manual_runs_for_run(queue, run_id)
    if not rows and not manual_runs:
        logger.warning("result %s matches no queue row or manual run", path)
        return True
    tasks_added = _result_tasks_added(payload)
    for target in (*rows, *manual_runs):
        _apply_tasks_added_to_target(target, tasks_added)
    _set_run_status(queue, run_id, status, last_event)
    return True


def _run_id_from_registration(path: Path, payload: dict[str, Any]) -> str:
    run_id = payload.get("run_id")
    if isinstance(run_id, str) and run_id:
        return run_id
    return path.stem


def _pipeline_has_live_run(queue: QueueFile, live_runs: dict[str, dict[str, Any]]) -> bool:
    return any(entry in live_runs for entry in queue.pipeline)


def _tracked_run_ids(queue: QueueFile) -> set[str]:
    tracked: set[str] = set()
    for row in queue.rows:
        if row.run_id:
            tracked.add(row.run_id)
    for run in queue.manual_runs:
        if run.run_id:
            tracked.add(run.run_id)
    return tracked


def _tracked_run_statuses(queue: QueueFile) -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    for row in queue.rows:
        if row.run_id:
            found.append((row.run_id, row.status))
    for run in queue.manual_runs:
        if run.run_id:
            found.append((run.run_id, run.status))
    return found


def _read_registration(path: Path) -> dict[str, Any] | None:
    """Load a registration file. A missing file is not an error."""
    if not path.is_file():
        return None
    return _load_registration(path)


def _lock_is_held(desk_dir: Path, run_id: str) -> bool:
    anchor = run_lock_anchor(desk_dir, run_id)
    if try_lock(anchor):
        release_lock(anchor)
        return False
    return True


def _pid_from_payload(payload: dict[str, Any] | None) -> int | None:
    if not payload:
        return None
    pid = payload.get("pid")
    if isinstance(pid, int) and not isinstance(pid, bool) and pid > 0:
        return pid
    return None


def _pid_is_alive(pid: int) -> bool:
    """Return whether ``pid`` still names a process."""
    if pid <= 0:
        return False
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL
        handle = kernel32.OpenProcess(0x1000, False, pid)
        if handle:
            kernel32.CloseHandle(handle)
            return True
        # Access denied means the process exists and this desk cannot open it.
        return ctypes.get_last_error() == 5
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def _registration_process_alive(payload: dict[str, Any] | None) -> bool:
    pid = _pid_from_payload(payload)
    if pid is None:
        return False
    return _pid_is_alive(pid)


def _cycles_from_registration(payload: dict[str, Any]) -> int | str:
    raw = payload.get("cycles_requested")
    if raw == "all":
        return "all"
    if isinstance(raw, int) and not isinstance(raw, bool) and raw > 0:
        return raw
    return 1


def _argv_from_registration(payload: dict[str, Any]) -> list[str]:
    argv = payload.get("argv")
    if isinstance(argv, list) and all(isinstance(part, str) for part in argv) and argv:
        return list(argv)
    return ["run"]


def _text_field(payload: dict[str, Any], key: str, default: str = "") -> str:
    value = payload.get(key)
    if isinstance(value, str) and value:
        return value
    return default


def _manual_from_registration(
    run_id: str,
    payload: dict[str, Any],
    *,
    last_event: str,
) -> ManualRun:
    done = payload.get("done_at_start")
    done_at = done if isinstance(done, int) and not isinstance(done, bool) and done >= 0 else None
    cwd = _text_field(payload, "cwd") or _text_field(payload, "project_root", ".")
    return ManualRun(
        run_id=run_id,
        argv=_argv_from_registration(payload),
        cwd=cwd,
        tag=_text_field(payload, "tag"),
        cycles_requested=_cycles_from_registration(payload),
        done_at_start=done_at,
        restarts_used=0,
        status="running",
        last_event=last_event,
    )


def _another_run_is_live(queue: QueueFile, desk_dir: Path, run_id: str) -> bool:
    for row in queue.rows:
        if row.status in _LIVE_QUEUE_STATUSES:
            return True
    for run in queue.manual_runs:
        if run.run_id != run_id and run.status in _LIVE_QUEUE_STATUSES:
            return True
    runs_dir = desk_dir / "runs"
    if not runs_dir.is_dir():
        return False
    for lock_file in runs_dir.glob("*.lock"):
        other = lock_file.name[: -len(".lock")]
        if not other or other == run_id:
            continue
        if _lock_is_held(desk_dir, other):
            return True
    return False


def ingest_operator_runs(desk_dir: Path, queue: QueueFile) -> tuple[bool, list[str]]:
    """Add a ``manual_runs`` entry for a launch the desk did not spawn.

    A registration already stored on a row or manual run is left alone. A live
    lock, or a process that is still alive after releasing its lock, becomes a
    ``running`` manual run. Dead leftovers are not queued. Returns whether
    ``queue`` changed and the new run ids that still need a lock watch.
    """
    runs_dir = desk_dir / "runs"
    if not runs_dir.is_dir():
        return False, []
    changed = False
    live_ids: list[str] = []
    tracked = _tracked_run_ids(queue)
    for path in sorted(runs_dir.glob("*.json")):
        payload = _load_registration(path)
        if payload is None:
            continue
        run_id = _run_id_from_registration(path, payload)
        if run_id in tracked:
            continue
        held = _lock_is_held(desk_dir, run_id)
        if not held and not _registration_process_alive(payload):
            continue
        last_event = _LAUNCH_EVENT
        if _another_run_is_live(queue, desk_dir, run_id):
            last_event = f"{_LAUNCH_EVENT}; {_ANOTHER_LIVE}"
        queue.manual_runs.append(
            _manual_from_registration(run_id, payload, last_event=last_event)
        )
        tracked.add(run_id)
        live_ids.append(run_id)
        changed = True
        logger.info("operator run %s tag %s", run_id, _text_field(payload, "tag"))
    return changed, live_ids


def _state_path_from_registration(payload: dict[str, Any]) -> Path | None:
    raw = payload.get("state_file")
    if not isinstance(raw, str) or not raw.strip():
        return None
    return Path(raw)


def _format_live_event(state: Any) -> str:
    phase = str(getattr(state, "phase", "") or "").strip() or "idle"
    parts = [f"cycle {state.cycle_number}/{state.total_cycles} · {phase}"]
    title = str(getattr(state, "task_title", "") or "").strip()
    if title:
        parts.append(title)
    event = str(getattr(state, "last_event", "") or "").strip()
    if event and event != title:
        parts.append(event)
    return " · ".join(parts)


def _event_from_registration(payload: dict[str, Any]) -> str | None:
    path = _state_path_from_registration(payload)
    if path is None:
        return None
    result = read_state(path)
    if result.kind != "ok" or result.state is None:
        return None
    state = result.state
    reg_pid = _pid_from_payload(payload)
    if reg_pid is not None and state.pid is not None and state.pid != reg_pid:
        return None
    return _format_live_event(state)


def refresh_running_events(desk_dir: Path, queue: QueueFile) -> bool:
    """Copy cycle and phase from each running run's state file onto the queue."""
    changed = False
    targets: list[Row | ManualRun] = []
    for row in queue.rows:
        if row.status == "running" and row.run_id:
            targets.append(row)
    for run in queue.manual_runs:
        if run.status == "running" and run.run_id:
            targets.append(run)
    for target in targets:
        run_id = target.run_id
        if not run_id:
            continue
        payload = _read_registration(desk_dir / "runs" / f"{run_id}.json")
        if payload is None:
            continue
        event = _event_from_registration(payload)
        if not event:
            continue
        if _ANOTHER_LIVE in target.last_event and _ANOTHER_LIVE not in event:
            event = f"{event}; {_ANOTHER_LIVE}"
        if target.last_event == event:
            continue
        target.last_event = event
        changed = True
    return changed


def discard_run_files(desk_dir: Path, run_id: str) -> None:
    """Remove one run's registration, lock, result, and stop file.

    A lock that is still held is left in place, and so are its siblings.
    """
    if _lock_is_held(desk_dir, run_id):
        return
    for path in (
        desk_dir / "runs" / f"{run_id}.json",
        desk_dir / "runs" / f"{run_id}.lock",
        result_path(desk_dir, run_id),
        stop_request_path(desk_dir, run_id),
    ):
        try:
            path.unlink(missing_ok=True)
        except OSError:
            logger.warning("could not remove desk run file %s", path)


def sweep_orphan_run_files(desk_dir: Path, queue: QueueFile) -> None:
    """Delete registrations the queue never tracked and whose process is gone."""
    runs_dir = desk_dir / "runs"
    if not runs_dir.is_dir():
        return
    tracked = _tracked_run_ids(queue)
    for path in list(runs_dir.glob("*.json")):
        payload = _load_registration(path)
        if payload is None:
            continue
        run_id = _run_id_from_registration(path, payload)
        if run_id in tracked:
            continue
        if _lock_is_held(desk_dir, run_id) or _registration_process_alive(payload):
            continue
        discard_run_files(desk_dir, run_id)


def sweep_finished_run_files(desk_dir: Path, queue: QueueFile) -> None:
    """Delete run files after the outcome is applied and the process has exited.

    The result file stays while the process is still alive, so a console that
    is waiting on Enter cannot replace ``completed`` with ``stopped``.
    """
    for run_id, status in _tracked_run_statuses(queue):
        if status not in _FINISHED_RUN_STATUSES:
            continue
        payload = _read_registration(desk_dir / "runs" / f"{run_id}.json")
        if _registration_process_alive(payload):
            continue
        if payload is not None and _pid_from_payload(payload) is None:
            continue
        discard_run_files(desk_dir, run_id)


def _checkout_label(tag: str, run_id: str | None) -> str:
    short = run_id[:8] if run_id else ""
    if tag and short:
        return f"{tag} ({short})"
    return tag or short or "run"


def describe_checkout(desk_dir: Path, queue: QueueFile) -> str | None:
    """Name the live run when ``s`` or ``g`` must wait. ``None`` when idle."""
    labels: list[str] = []
    seen: set[str] = set()
    for row in queue.rows:
        if row.status not in _LIVE_QUEUE_STATUSES:
            continue
        labels.append(_checkout_label(row.tag or row.title, row.run_id))
        if row.run_id:
            seen.add(row.run_id)
    for run in queue.manual_runs:
        if run.status not in _LIVE_QUEUE_STATUSES or run.run_id in seen:
            continue
        labels.append(_checkout_label(run.tag, run.run_id))
        seen.add(run.run_id)
    runs_dir = desk_dir / "runs"
    if runs_dir.is_dir():
        for lock_file in sorted(runs_dir.glob("*.lock")):
            run_id = lock_file.name[: -len(".lock")]
            if not run_id or run_id in seen or not _lock_is_held(desk_dir, run_id):
                continue
            payload = _read_registration(runs_dir / f"{run_id}.json")
            tag = _text_field(payload, "tag") if payload else ""
            labels.append(_checkout_label(tag, run_id))
            seen.add(run_id)
    if not labels:
        return None
    return "checkout is busy: " + ", ".join(labels)


def adopt_runs(desk_dir: Path, queue: QueueFile) -> tuple[QueueFile, dict[str, dict[str, Any]]]:
    """Classify registrations under ``desk_dir/runs`` and update ``queue``.

    A launch that is still alive and is not already a row becomes a manual run.
    Live runs (lock held) are returned in ``live_runs``. A free lock with a
    result updates a matching row via :func:`_apply_result_to_row` and does not
    advance the pipeline. A free lock with no result marks that row or manual
    run ``crashed``. An operator run whose process is still alive stays
    ``running`` so the session can apply the result. Rows still in ``setup``
    or ``waiting`` become ``stopped``. The pipeline is cleared unless a live
    run id is listed in it.
    """
    live_runs: dict[str, dict[str, Any]] = {}
    idle_row_ids = {row.id for row in queue.rows if row.status in _RESTART_IDLE_STATUSES}
    touched_row_ids: set[str] = set()
    sweep_orphan_run_files(desk_dir, queue)
    ingest_operator_runs(desk_dir, queue)
    runs_dir = desk_dir / "runs"
    if runs_dir.is_dir():
        for path in sorted(runs_dir.glob("*.json")):
            payload = _load_registration(path)
            if payload is None:
                continue
            run_id = _run_id_from_registration(path, payload)
            anchor = run_lock_anchor(desk_dir, run_id)
            acquired = try_lock(anchor)
            if not acquired:
                live_runs[run_id] = payload
                continue
            try:
                # A launch that is still on screen (Enter to close) keeps its
                # manual run in ``running``. The session applies the result so
                # a restart can still be scheduled. Row adoption is unchanged.
                if not _rows_for_run(queue, run_id) and _registration_process_alive(payload):
                    continue
                if _apply_result_to_row(desk_dir, run_id, queue):
                    touched_row_ids.update(row.id for row in _rows_for_run(queue, run_id))
                else:
                    touched_row_ids.update(
                        _set_run_status(queue, run_id, "crashed", _CRASH_EVENT)
                    )
            finally:
                release_lock(anchor)

    for row in queue.rows:
        if row.id in idle_row_ids and row.id not in touched_row_ids:
            row.status = "stopped"
            row.last_event = _RESTART_EVENT

    if not _pipeline_has_live_run(queue, live_runs):
        queue.pipeline.clear()

    save_queue(desk_dir, queue)
    sweep_finished_run_files(desk_dir, queue)
    return queue, live_runs


def stub_run_adoption(
    project_root: Path,
    desk_dir: Path,
    queue: QueueFile,
) -> None:
    """Adopt runs left from a previous desk process."""
    _ = project_root
    adopt_runs(desk_dir, queue)


def _desk_log_path(desk_dir: Path) -> Path:
    """``.cyclopsctl/logs/desk.log`` for a ``<root>/.cyclopsctl/desk`` directory."""
    cyclops_dir = desk_dir.parent
    if cyclops_dir.name == ".cyclopsctl":
        return cyclops_dir / "logs" / _DESK_LOG_NAME
    return logs_dir_for(cyclops_dir) / _DESK_LOG_NAME


def _supervision_logger(desk_dir: Path) -> logging.Logger:
    log_path = _desk_log_path(desk_dir)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    name = f"{_SUPERVISION_LOGGER_NAME}:{desk_dir.resolve()}"
    child = logging.getLogger(name)
    if not child.handlers:
        child.setLevel(logging.INFO)
        handler = logging.FileHandler(log_path, encoding="utf-8")
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        child.addHandler(handler)
        child.propagate = False
    return child


def _registration_argv(reg: dict[str, Any]) -> list[str] | None:
    argv = reg.get("argv")
    if isinstance(argv, list) and all(isinstance(part, str) for part in argv):
        return argv
    return None


def _resolve_process_handle(
    reg: dict[str, Any],
    process_watcher: Callable[[list[str]], Any] | None,
) -> Any | None:
    handle = reg.get("process_handle")
    if handle is not None:
        return handle
    if process_watcher is None:
        return None
    argv = _registration_argv(reg)
    if argv is None:
        return None
    return process_watcher(argv)


def _read_desk_run_result(
    desk_dir: Path,
    run_id: str,
    log: logging.Logger,
) -> DeskRunResult | None:
    path = result_path(desk_dir, run_id)
    if not path.is_file():
        return None
    payload = _load_result(path)
    if payload is None:
        log.warning("supervision unreadable result for run %s at %s", run_id, path)
        return None
    return payload  # type: ignore[return-value]


def _run_ended_by_handle(handle: Any) -> bool:
    poll = getattr(handle, "poll", None)
    if poll is None:
        return True
    return poll() is not None


def _run_ended_by_lock(desk_dir: Path, run_id: str) -> bool:
    anchor = run_lock_anchor(desk_dir, run_id)
    acquired = try_lock(anchor)
    if not acquired:
        return False
    release_lock(anchor)
    return True


def _format_exit_code(code: int | None) -> str:
    """Format a subprocess exit code with unsigned 32-bit hex (helpful for Windows NTSTATUS)."""
    if code is None:
        return "unknown"
    return f"{code} (0x{code & 0xFFFFFFFF:08X})"


def _supervision_worker(
    desk_dir: Path,
    live_runs: dict[str, dict[str, Any]],
    event_queue: Queue[tuple[str, DeskRunResult | None]],
    process_watcher: Callable[[list[str]], Any] | None,
) -> None:
    log = _supervision_logger(desk_dir)
    tracked: dict[str, dict[str, Any]] = dict(live_runs)
    handle_by_run: dict[str, Any] = {}
    lock_watches: set[str] = set()
    last_lock_poll: dict[str, float] = {}

    for run_id, reg in tracked.items():
        handle = _resolve_process_handle(reg, process_watcher)
        if handle is not None:
            handle_by_run[run_id] = handle
        else:
            lock_watches.add(run_id)

    while tracked:
        now = time.monotonic()
        for run_id in list(tracked.keys()):
            try:
                ended = False
                exit_code: int | None = None
                if run_id in handle_by_run:
                    handle = handle_by_run[run_id]
                    if _run_ended_by_handle(handle):
                        ended = True
                        raw_code = getattr(handle, "returncode", None)
                        if isinstance(raw_code, int) and not isinstance(raw_code, bool):
                            exit_code = raw_code
                        elif callable(getattr(handle, "poll", None)):
                            polled = handle.poll()
                            if isinstance(polled, int) and not isinstance(polled, bool):
                                exit_code = polled
                else:
                    due = now - last_lock_poll.get(run_id, 0.0) >= _SUPERVISION_LOCK_POLL_SECONDS
                    if not due:
                        continue
                    last_lock_poll[run_id] = now
                    if _run_ended_by_lock(desk_dir, run_id):
                        ended = True
                if not ended:
                    continue
                result = _read_desk_run_result(desk_dir, run_id, log)
                if result is None and exit_code is not None:
                    log.warning(
                        "run %s exited without result (exit_code=%s)",
                        run_id,
                        _format_exit_code(exit_code),
                    )
                event_queue.put((run_id, result))
                tracked.pop(run_id, None)
                handle_by_run.pop(run_id, None)
                lock_watches.discard(run_id)
                last_lock_poll.pop(run_id, None)
            except Exception:
                log.exception("supervision watch failed for run %s", run_id)

        if tracked:
            if handle_by_run:
                time.sleep(_SUPERVISION_HANDLE_POLL_SECONDS)
            elif lock_watches:
                time.sleep(min(_SUPERVISION_LOCK_POLL_SECONDS, 0.25))


def start_supervision_thread(
    desk_dir: Path,
    live_runs: dict[str, dict[str, Any]],
    event_queue: Queue[tuple[str, DeskRunResult | None]],
    process_watcher: Callable[[list[str]], Any] | None = None,
) -> threading.Thread:
    """Watch live runs and enqueue ``(run_id, result_or_none)`` when each ends."""
    thread = threading.Thread(
        target=_supervision_worker,
        args=(desk_dir, live_runs, event_queue, process_watcher),
        name="cyclopsctl-desk-supervision",
        daemon=True,
    )
    thread.start()
    return thread


_FINISHED_TASK_STATUSES = frozenset({"done", "cancelled"})
_PARKED_TASK_STATUSES = ("deferred", "blocked", "review")


class _OutcomeDecision:
    def __init__(
        self,
        status: str,
        last_event: str,
        action: str,
        next_cycles: int | None = None,
    ) -> None:
        self.status = status
        self.last_event = last_event
        self.action = action
        self.next_cycles = next_cycles


def _result_outcome(result: DeskRunResult | None) -> str | None:
    if result is None:
        return None
    outcome = result.get("outcome")
    if isinstance(outcome, str) and outcome.strip():
        return outcome.strip()
    return None


def _result_reason(result: DeskRunResult | None) -> str:
    if result is None:
        return ""
    reason = result.get("reason")
    if isinstance(reason, str) and reason.strip():
        return reason.strip()
    return ""


def _task_statuses(task_store_reader: Callable[[str], Any], tag: str) -> list[str]:
    payload = task_store_reader(tag)
    if isinstance(payload, dict):
        payload = payload.get("tasks", [])
    if payload is None:
        return []
    statuses: list[str] = []
    for item in payload:
        if isinstance(item, dict):
            status = item.get("status")
        else:
            status = getattr(item, "status", None)
        statuses.append(str(status or "").strip())
    return statuses


def _count_status(statuses: list[str], name: str) -> int:
    return sum(1 for status in statuses if status == name)


def _parked_event(statuses: list[str]) -> str:
    parts: list[str] = []
    for name in _PARKED_TASK_STATUSES:
        count = _count_status(statuses, name)
        if count:
            parts.append(f"{name}={count}")
    other: dict[str, int] = {}
    for status in statuses:
        if (
            status in _FINISHED_TASK_STATUSES
            or status in _PARKED_TASK_STATUSES
            or task_status_is_runnable(status)
        ):
            continue
        other[status] = other.get(status, 0) + 1
    for name in sorted(other):
        parts.append(f"{name}={other[name]}")
    return ", ".join(parts) if parts else "no runnable tasks remain"


def _desk_project_root(desk_dir: Path) -> Path:
    """Project root for a desk directory at ``<root>/.cyclopsctl/desk``."""
    return desk_dir.parent.parent


def _objective_open_for_tag(project_root: Path, tag: str) -> bool:
    """True when the tag's scored loop is still ``pending`` or ``running``."""
    try:
        from cyclopsctl.iteration import objective_is_open

        return objective_is_open(project_root, tag)
    except Exception:
        return False


def _classify_completed(
    cycles: int | str,
    statuses: list[str],
    done_at_start: int | None,
    *,
    project_root: Path | None = None,
    tag: str = "",
) -> _OutcomeDecision:
    """Map a ``completed`` result onto the PRD outcome table."""
    if all(status in _FINISHED_TASK_STATUSES for status in statuses):
        if (
            statuses
            and project_root is not None
            and tag
            and _objective_open_for_tag(project_root, tag)
        ):
            return _OutcomeDecision(
                "waiting",
                "scored loop still running",
                "restart",
                1,
            )
        return _OutcomeDecision(
            "completed",
            "every task is done or cancelled",
            "advance",
        )
    runnable = sum(1 for status in statuses if task_status_is_runnable(status))
    if runnable == 0:
        return _OutcomeDecision("partial", _parked_event(statuses), "stop")
    done_now = _count_status(statuses, "done")
    baseline = 0 if done_at_start is None else done_at_start
    if cycles == "all" and done_now > baseline:
        return _OutcomeDecision(
            "running",
            f"continued; {runnable} runnable tasks remain",
            "continue",
            runnable,
        )
    return _OutcomeDecision(
        "partial",
        f"{runnable} runnable tasks remain",
        "stop",
    )


def _result_failure_class(result: DeskRunResult | None) -> str:
    if result is None:
        return ""
    value = result.get("failure_class")
    return value.strip() if isinstance(value, str) else ""


def _result_failure_fingerprint(result: DeskRunResult | None) -> str:
    if result is None:
        return ""
    value = result.get("failure_fingerprint")
    return value.strip() if isinstance(value, str) else ""


def _result_internal_error_bundle(result: DeskRunResult | None) -> str:
    if result is None:
        return ""
    value = result.get("internal_error_bundle")
    return value.strip() if isinstance(value, str) else ""


def _result_error_type(result: DeskRunResult | None) -> str:
    if result is None:
        return ""
    value = result.get("error_type")
    return value.strip() if isinstance(value, str) else ""


def _result_task_id(result: DeskRunResult | None) -> int | None:
    if result is None:
        return None
    value = result.get("task_id")
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    return None


def _result_exit_code(result: DeskRunResult | None) -> int | None:
    if result is None:
        return None
    value = result.get("exit_code")
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    return None


def _decision_for_target(
    cycles: int | str,
    done_at_start: int | None,
    tag: str,
    outcome: str | None,
    result: DeskRunResult | None,
    task_store_reader: Callable[[str], Any],
    recovery: RecoveryDecision | None = None,
    project_root: Path | None = None,
) -> _OutcomeDecision:
    if outcome is None or outcome in ("host_pressure", "sharing_lock"):
        if outcome == "host_pressure":
            label = "host_pressure"
        elif outcome == "sharing_lock":
            label = "sharing lock"
        else:
            label = "no result"
        reason = _result_reason(result)
        return _OutcomeDecision("waiting", reason or label, "restart")
    if outcome == "needs_operator":
        return _OutcomeDecision(
            "needs_operator",
            _result_reason(result) or "needs_operator",
            "stop",
        )
    if outcome == "stopped":
        return _OutcomeDecision("stopped", _result_reason(result) or "stopped", "stop")
    if outcome == "failed":
        failure_class = _result_failure_class(result)
        reason = _result_reason(result)
        if failure_class == "orchestrator_internal":
            bundle = _result_internal_error_bundle(result)
            if bundle and bundle not in reason:
                event = f"{reason} ({bundle})" if reason else bundle
            else:
                event = reason or "orchestrator_internal"
            return _OutcomeDecision("failed", event, "stop")
        if failure_class == "operator_required":
            return _OutcomeDecision(
                "needs_operator",
                reason or "operator_required",
                "stop",
            )
        if failure_class == "infra_transient":
            return _OutcomeDecision("waiting", reason or "infra_transient", "restart")
        if recovery is not None and recovery.restart:
            return _OutcomeDecision("waiting", recovery.event, "restart")
        final_reason = reason or "failed"
        if recovery is not None and recovery.event:
            final_reason = recovery.event
        return _OutcomeDecision("failed", final_reason, "stop")
    if outcome == "completed":
        return _classify_completed(
            cycles,
            _task_statuses(task_store_reader, tag),
            done_at_start,
            project_root=project_root,
            tag=tag,
        )
    return _OutcomeDecision(outcome, _result_reason(result) or outcome, "stop")


def _enqueue_restart(queue: QueueFile, run_id: str) -> None:
    requests = getattr(queue, "restart_requests", None)
    if not isinstance(requests, list):
        requests = []
        queue.restart_requests = requests  # type: ignore[attr-defined]
    if not any(isinstance(item, dict) and item.get("run_id") == run_id for item in requests):
        requests.append({"run_id": run_id})


def _cycles_to_spawn(
    target: Row | ManualRun,
    task_store_reader: Callable[[str], Any],
) -> int:
    cycles = target.cycles if isinstance(target, Row) else target.cycles_requested
    if cycles == "all":
        return sum(
            1
            for status in _task_statuses(task_store_reader, target.tag)
            if task_status_is_runnable(status)
        )
    return int(cycles)


def _log_outcome(
    log: logging.Logger,
    *,
    subject_id: str,
    run_id: str,
    outcome: str,
    restarts_used: int,
    next_cycles: int | None,
    last_event: str,
) -> None:
    cycles = "" if next_cycles is None else str(next_cycles)
    log.info(
        "row=%s run=%s outcome=%s restarts=%s next_cycles=%s event=%s",
        subject_id,
        run_id,
        outcome,
        restarts_used,
        cycles,
        last_event,
    )


def _advance_pipeline(
    queue: QueueFile,
    finished_row_id: str,
    task_store_reader: Callable[[str], Any],
    spawn_setup_child: Callable[[Row], SetupOutcome | None],
    spawn_run_child: Callable[[Row | ManualRun, int], Any],
) -> None:
    queue.pipeline = [row_id for row_id in queue.pipeline if row_id != finished_row_id]
    if not queue.pipeline:
        return
    next_row = get_row(queue, queue.pipeline[0])
    if next_row is None:
        queue.pipeline.clear()
        return
    setup_outcome = spawn_setup_child(next_row)
    if isinstance(setup_outcome, SetupOutcome):
        if setup_outcome.status == "deferred":
            next_row.status = "waiting"
            if not next_row.last_event:
                next_row.last_event = setup_outcome.error or "waiting for checkout"
            return
        if setup_outcome.status == "failed":
            next_row.status = "failed"
            next_row.last_event = setup_outcome.error or "setup failed"
            queue.pipeline.clear()
            return
    cycles = _cycles_to_spawn(next_row, task_store_reader)
    spawned = spawn_run_child(next_row, cycles)
    next_row.status = "running"
    next_row.last_event = "pipeline advanced"
    if isinstance(spawned, str) and spawned:
        next_row.run_id = spawned


def apply_outcome(
    desk_dir: Path,
    queue: QueueFile,
    run_id: str,
    result: DeskRunResult | None,
    task_store_reader: Callable[[str], Any],
    spawn_setup_child: Callable[[Row], Any],
    spawn_run_child: Callable[[Row | ManualRun, int], Any],
    *,
    exit_code: int | None = None,
) -> QueueFile:
    """Apply one supervision outcome to the matching row or manual run.

    ``task_store_reader(tag)`` returns tasks (or ``{"tasks": ...}``) with a
    ``status`` field. ``spawn_setup_child(row)`` and
    ``spawn_run_child(target, cycles)`` run only when the outcome table says
    to advance or continue. A ``host_pressure`` result, a ``sharing_lock``
    result, a missing result, a ``failed`` + ``infra_transient`` result, or a
    recoverable ``failed`` result sets ``waiting`` and appends a restart
    request to ``queue.restart_requests``. Restart limits are applied later.
    """
    log = _supervision_logger(desk_dir)
    outcome = _result_outcome(result)
    failure_class = _result_failure_class(result)
    recovery = (
        recover_failed_run(desk_dir, result)
        if outcome == "failed"
        and failure_class not in ("orchestrator_internal", "operator_required", "infra_transient")
        else None
    )
    rows = _rows_for_run(queue, run_id)
    manuals = _manual_runs_for_run(queue, run_id)
    stop_pipeline = False
    advanced = False
    logged = False

    targets: list[Row | ManualRun] = [*rows, *manuals]
    if not targets:
        _log_outcome(
            log,
            subject_id=run_id,
            run_id=run_id,
            outcome=outcome or "none",
            restarts_used=0,
            next_cycles=None,
            last_event="no matching row",
        )
        save_queue(desk_dir, queue)
        return queue

    resolved_exit_code = exit_code if exit_code is not None else _result_exit_code(result)
    error_type = _result_error_type(result)
    tasks_added = _result_tasks_added(result)

    for target in targets:
        _apply_tasks_added_to_target(target, tasks_added)
        if error_type:
            target.last_error_type = error_type
        if resolved_exit_code is not None:
            target.last_exit_code = resolved_exit_code

        cycles = target.cycles if isinstance(target, Row) else target.cycles_requested
        decision = _decision_for_target(
            cycles,
            target.done_at_start,
            target.tag,
            outcome,
            result,
            task_store_reader,
            recovery,
            project_root=_desk_project_root(desk_dir),
        )
        target.status = decision.status  # type: ignore[assignment]
        target.last_event = decision.last_event
        if decision.action == "continue":
            done_now = _count_status(_task_statuses(task_store_reader, target.tag), "done")
            target.done_at_start = done_now
            spawned = spawn_run_child(target, decision.next_cycles or 0)
            if isinstance(spawned, str) and spawned:
                target.run_id = spawned
        elif decision.action == "restart":
            _enqueue_restart(queue, run_id)
        elif decision.action == "advance" and isinstance(target, Row) and not advanced:
            if target.id in queue.pipeline:
                _advance_pipeline(
                    queue,
                    target.id,
                    task_store_reader,
                    spawn_setup_child,
                    spawn_run_child,
                )
                advanced = True
        elif decision.action == "stop" and isinstance(target, Row) and target.id in queue.pipeline:
            stop_pipeline = True

        _log_outcome(
            log,
            subject_id=target.id if isinstance(target, Row) else target.run_id,
            run_id=run_id,
            outcome=outcome or "none",
            restarts_used=target.restarts_used,
            next_cycles=decision.next_cycles,
            last_event=decision.last_event,
        )
        logged = True

    if stop_pipeline and not advanced:
        queue.pipeline.clear()

    if not logged:
        _log_outcome(
            log,
            subject_id=run_id,
            run_id=run_id,
            outcome=outcome or "none",
            restarts_used=0,
            next_cycles=None,
            last_event="",
        )

    save_queue(desk_dir, queue)
    return queue


def compute_remaining_cycles(
    target: Row | ManualRun,
    task_store_reader: Callable[[str], Any],
) -> int:
    """Runnable count for an ``all`` row; otherwise requested cycles minus done growth."""
    statuses = _task_statuses(task_store_reader, target.tag)
    cycles = target.cycles if isinstance(target, Row) else target.cycles_requested
    if cycles == "all":
        return sum(1 for status in statuses if task_status_is_runnable(status))
    requested = int(cycles)
    done_now = _count_status(statuses, "done")
    baseline = 0 if target.done_at_start is None else target.done_at_start
    return requested - (done_now - baseline)


def replace_argv_for_restart(
    argv: list[str],
    remaining: int,
    *,
    plain: bool = False,
) -> list[str]:
    """Drop ``--fresh`` and ``--task-id``, set ``--cycles``, and add ``--resume``.

    When ``plain`` is True, also append ``--plain`` if not already present.
    """
    replaced: list[str] = []
    has_resume = False
    has_plain = False
    cycles_set = False
    index = 0
    while index < len(argv):
        token = argv[index]
        if token == "--fresh":
            index += 1
            continue
        if token == "--task-id" or token.startswith("--task-id="):
            index += 2 if token == "--task-id" else 1
            continue
        if token == "--cycles" or token.startswith("--cycles="):
            if token == "--cycles":
                replaced.extend(["--cycles", str(remaining)])
                index += 2
            else:
                replaced.append(f"--cycles={remaining}")
                index += 1
            cycles_set = True
            continue
        if token == "--resume":
            has_resume = True
        if token == "--plain":
            has_plain = True
        replaced.append(token)
        index += 1
    if not cycles_set:
        replaced.extend(["--cycles", str(remaining)])
    if not has_resume:
        replaced.append("--resume")
    if plain and not has_plain:
        replaced.append("--plain")
    return replaced


def _project_advanced_model(project_root: Path) -> str | None:
    """Return the saved 9-10 family when ``[routing].advanced_model`` is set."""
    config_path = project_root / "cyclopsctl.toml"
    if not config_path.is_file():
        return None
    try:
        from cyclopsctl.config import _parse_routing_section, load_config_file

        routing = _parse_routing_section(load_config_file(config_path), project_root)
    except (OSError, ValueError):
        return None
    if routing is None:
        return None
    return routing.advanced_model


def build_row_run_argv(project_root: Path, row: Row, cycles: int) -> list[str]:
    """Build the canonical ``cyclopsctl run`` argv for a desk row (initial spawn and restart)."""
    argv = [
        sys.executable,
        "-m",
        "cyclopsctl",
        "run",
        "--cycles",
        str(cycles),
        "--tag",
        row.tag,
        "--resume",
        "--project-root",
        str(project_root),
        "--composer-tier",
        row.composer_tier,
        "--grok-tier",
        row.grok_tier,
    ]
    # A saved advanced_model is the project choice. --no-fable would force Grok
    # only when that choice was never written (older queues).
    if not row.fable_enabled and not _project_advanced_model(project_root):
        argv.append("--no-fable")
    return argv


def _row_restart_argv(
    desk_dir: Path,
    row: Row,
    remaining: int,
    *,
    plain: bool = False,
) -> list[str]:
    project_root = desk_dir.parent.parent
    argv = build_row_run_argv(project_root, row, remaining)
    return replace_argv_for_restart(argv, remaining, plain=plain)


def _restart_subject_id(target: Row | ManualRun) -> str:
    return target.id if isinstance(target, Row) else target.run_id


def _stop_pipeline_for(queue: QueueFile, target: Row | ManualRun) -> None:
    if isinstance(target, Row) and target.id in queue.pipeline:
        queue.pipeline.clear()


def _resolve_no_remaining(
    target: Row | ManualRun,
    task_store_reader: Callable[[str], Any],
) -> str:
    statuses = _task_statuses(task_store_reader, target.tag)
    if statuses and all(status in _FINISHED_TASK_STATUSES for status in statuses):
        target.status = "completed"  # type: ignore[assignment]
        target.last_event = "every task is done or cancelled"
        return "completed"
    target.status = "partial"  # type: ignore[assignment]
    runnable = sum(1 for status in statuses if task_status_is_runnable(status))
    if runnable:
        target.last_event = f"{runnable} runnable tasks remain"
    else:
        target.last_event = _parked_event(statuses)
    return "partial"


class PendingAction:
    """A restart or pipeline advance held until the checkout is free."""

    def __init__(
        self,
        kind: str,
        run_id: str,
        *,
        host_pressure: bool = False,
        finished_row_id: str = "",
        result: DeskRunResult | None = None,
        native_crash: bool = False,
        exit_code: int | None = None,
    ) -> None:
        self.kind = kind
        self.run_id = run_id
        self.host_pressure = host_pressure
        self.finished_row_id = finished_row_id
        self.result = result
        self.native_crash = native_crash
        self.exit_code = exit_code


def checkout_busy(desk_dir: Path) -> bool:
    """True when any ``runs/<run-id>.lock`` is held by another process."""
    runs = desk_dir / "runs"
    if not runs.is_dir():
        return False
    for lock_file in sorted(runs.glob("*.lock")):
        anchor = lock_file.with_name(lock_file.name[: -len(".lock")])
        if not try_lock(anchor):
            return True
        release_lock(anchor)
    return False


def _checkout_is_busy(
    desk_dir: Path,
    checkout_busy_fn: Callable[[Path], bool] | None,
) -> bool:
    if checkout_busy_fn is None:
        return checkout_busy(desk_dir)
    return bool(checkout_busy_fn(desk_dir))


def _memory_is_ready(status: MemoryStatus | None) -> bool:
    if status is None:
        return True
    return status.available_fraction > MEMORY_HEADROOM_MIN_FRACTION


def _wait_for_host_pressure_headroom(
    *,
    clock: Callable[[], float],
    memory_status: Callable[[], MemoryStatus | None],
    sleep_fn: Callable[[float], None],
) -> bool:
    """Poll until free RAM exceeds the headroom fraction.

    Returns False when the wait passes ``_HOST_PRESSURE_MAX_WAIT_SECONDS``.
    """
    started = clock()
    while True:
        if _memory_is_ready(memory_status()):
            return True
        if clock() - started > _HOST_PRESSURE_MAX_WAIT_SECONDS:
            return False
        sleep_fn(MEMORY_HEADROOM_POLL_SECONDS)


def _crash_for_memory_wait(
    desk_dir: Path,
    queue: QueueFile,
    target: Row | ManualRun,
    run_id: str,
) -> None:
    target.status = "crashed"  # type: ignore[assignment]
    target.last_event = "memory headroom wait exceeded 10 minutes"
    _stop_pipeline_for(queue, target)
    _log_outcome(
        _supervision_logger(desk_dir),
        subject_id=_restart_subject_id(target),
        run_id=run_id,
        outcome="crashed",
        restarts_used=target.restarts_used,
        next_cycles=None,
        last_event=target.last_event,
    )
    save_queue(desk_dir, queue)


def _restart_target(queue: QueueFile, run_id: str) -> Row | ManualRun | None:
    rows = _rows_for_run(queue, run_id)
    if rows:
        return rows[0]
    manuals = _manual_runs_for_run(queue, run_id)
    return manuals[0] if manuals else None


def pump_waiting_actions(
    desk_dir: Path,
    queue: QueueFile,
    waiting_actions: list[PendingAction],
    task_store_reader: Callable[[str], Any],
    spawn_run_child: Callable[[Row | ManualRun, list[str]], Any],
    *,
    clock: Callable[[], float] = time.time,
    memory_status: Callable[[], MemoryStatus | None] = host_memory_status,
    sleep_fn: Callable[[float], None] = time.sleep,
    checkout_busy_fn: Callable[[Path], bool] | None = None,
    spawn_setup_child: Callable[[Row], Any] | None = None,
    spawn_pipeline_run: Callable[[Row | ManualRun, int], Any] | None = None,
    restart_timing: dict[str, tuple[float, int]] | None = None,
    desk_config: Any | None = None,
) -> QueueFile:
    """Run deferred restarts and pipeline advances once the checkout is free.

    A busy checkout keeps the action for the next tick. A ``host_pressure``
    restart waits for memory headroom before ``handle_restart_request``.
    """
    still_waiting: list[PendingAction] = []
    for action in waiting_actions:
        if _checkout_is_busy(desk_dir, checkout_busy_fn):
            still_waiting.append(action)
            continue
        if action.kind == "advance":
            if spawn_setup_child is None or spawn_pipeline_run is None:
                still_waiting.append(action)
                continue
            _advance_pipeline(
                queue,
                action.finished_row_id,
                task_store_reader,
                spawn_setup_child,
                spawn_pipeline_run,
            )
            save_queue(desk_dir, queue)
            continue
        target = _restart_target(queue, action.run_id)
        if target is None:
            continue
        if action.host_pressure and not _wait_for_host_pressure_headroom(
            clock=clock,
            memory_status=memory_status,
            sleep_fn=sleep_fn,
        ):
            _crash_for_memory_wait(desk_dir, queue, target, action.run_id)
            continue
        handle_restart_request(
            desk_dir,
            queue,
            action.run_id,
            target,
            task_store_reader,
            spawn_run_child,
            clock=clock,
            restart_timing=restart_timing,
            result=action.result,
            native_crash=action.native_crash,
            exit_code=action.exit_code,
            sleep_fn=sleep_fn,
            desk_config=desk_config,
        )
    waiting_actions[:] = still_waiting
    return queue


def dispatch_start_key(
    key: str,
    desk_dir: Path,
    *,
    is_busy: Callable[[], bool] | None = None,
) -> str | None:
    """Refuse ``s`` and ``g`` while the checkout is busy.

    Returns an inline error string when the key is blocked, otherwise ``None``.
    """
    if key not in ("s", "g"):
        return None
    busy = checkout_busy(desk_dir) if is_busy is None else bool(is_busy())
    if busy:
        return _CHECKOUT_BUSY_ERROR
    return None


def start_all_queued(
    desk_dir: Path,
    *,
    is_busy: Callable[[], bool] | None = None,
) -> str | None:
    """``s``: error string when the checkout is busy."""
    return dispatch_start_key("s", desk_dir, is_busy=is_busy)


def start_selection(
    desk_dir: Path,
    *,
    is_busy: Callable[[], bool] | None = None,
) -> str | None:
    """``g``: error string when the checkout is busy."""
    return dispatch_start_key("g", desk_dir, is_busy=is_busy)


def _invoke_spawn_run_child(
    spawn_run_child: Callable[..., Any],
    target: Row | ManualRun,
    argv: list[str],
    run_id: str,
) -> Any:
    """Pass ``run_id`` to ``spawn_run_child`` when it explicitly declares ``run_id``."""
    try:
        sig = inspect.signature(spawn_run_child)
    except (TypeError, ValueError):
        return spawn_run_child(target, argv)
    if "run_id" in sig.parameters:
        return spawn_run_child(target, argv, run_id=run_id)
    return spawn_run_child(target, argv)


def handle_restart_request(
    desk_dir: Path,
    queue: QueueFile,
    run_id: str,
    row_or_manual_run: Row | ManualRun,
    task_store_reader: Callable[[str], Any],
    spawn_run_child: Callable[[Row | ManualRun, list[str]], Any],
    clock: Callable[[], float] = time.time,
    *,
    restart_timing: dict[str, tuple[float, int]] | None = None,
    result: DeskRunResult | None = None,
    native_crash: bool = False,
    exit_code: int | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
    desk_config: Any | None = None,
    new_run_id: str | None = None,
) -> QueueFile:
    """Apply remaining-cycle, argv, and persisted circuit-breaker policy, then spawn or stop.

    ``clock`` returns epoch seconds of the restart decision (persisted on
    ``last_spawn_at``). Circuit breakers persisted on ``Row`` / ``ManualRun``:
    - Reset counters when ``done_now > restart_done_seen``.
    - Halt (``crashed``) on 2 consecutive deaths within 15s of ``last_spawn_at``.
    - Halt (``failed``) on 2 consecutive identical non-empty ``failure_fingerprint``
      without ``done`` growth.
    - Halt (``crashed``) at ``restarts_used >= max_restarts_without_progress``.
    Writes ``.cyclopsctl/desk/restart-context/<new-run-id>.json`` before spawning.
    """
    _ = restart_timing
    target = row_or_manual_run
    log = _supervision_logger(desk_dir)
    cfg = desk_config if desk_config is not None else _load_desk_config(desk_dir)
    remaining = compute_remaining_cycles(target, task_store_reader)
    statuses = _task_statuses(task_store_reader, target.tag)
    done_now = _count_status(statuses, "done")
    subject = _restart_subject_id(target)

    if remaining <= 0 and _objective_open_for_tag(
        _desk_project_root(desk_dir), target.tag
    ):
        remaining = 1
    elif remaining <= 0:
        outcome = _resolve_no_remaining(target, task_store_reader)
        if outcome == "partial":
            _stop_pipeline_for(queue, target)
        _log_outcome(
            log,
            subject_id=subject,
            run_id=run_id,
            outcome=outcome,
            restarts_used=target.restarts_used,
            next_cycles=0,
            last_event=target.last_event,
        )
        save_queue(desk_dir, queue)
        return queue

    seen = target.restart_done_seen
    if seen is None and target.restarts_used > 0 and isinstance(target.done_at_start, int):
        seen = target.done_at_start
    if isinstance(seen, int) and done_now > seen:
        target.restarts_used = 0
        target.immediate_deaths = 0
        target.last_failure_fingerprint = ""
    target.restart_done_seen = done_now

    now = clock()
    last_spawn_ts = _iso_to_timestamp(target.last_spawn_at)
    if last_spawn_ts is not None and (now - last_spawn_ts) < _IMMEDIATE_DEATH_SECONDS:
        target.immediate_deaths += 1
    else:
        target.immediate_deaths = 0

    fingerprint = _result_failure_fingerprint(result)
    failure_class = _result_failure_class(result)
    resolved_exit_code = exit_code if exit_code is not None else _result_exit_code(result)
    is_native_crash = native_crash or (
        result is None and _detect_native_crash(desk_dir, target, resolved_exit_code)
    )

    halt_status = ""
    halt_event = ""
    if target.immediate_deaths >= _IMMEDIATE_DEATHS_BEFORE_CRASH:
        halt_status = "crashed"
        halt_event = "replacement died within 15s of spawn"
    elif fingerprint and fingerprint == target.last_failure_fingerprint:
        halt_status = "failed"
        halt_event = f"repeated failure fingerprint ({fingerprint})"
    elif target.restarts_used >= cfg.max_restarts_without_progress:
        halt_status = "crashed"
        halt_event = "restart limit without progress"

    if halt_status:
        target.status = halt_status  # type: ignore[assignment]
        target.last_event = halt_event
        _stop_pipeline_for(queue, target)
        _log_outcome(
            log,
            subject_id=subject,
            run_id=run_id,
            outcome=halt_status,
            restarts_used=target.restarts_used,
            next_cycles=remaining,
            last_event=halt_event,
        )
        save_queue(desk_dir, queue)
        return queue

    target.last_failure_fingerprint = fingerprint

    if failure_class == "infra_transient" and cfg.restart_backoff_seconds:
        backoff_idx = min(target.restarts_used, len(cfg.restart_backoff_seconds) - 1)
        delay = cfg.restart_backoff_seconds[backoff_idx]
        if delay > 0:
            sleep_fn(delay)

    target.restarts_used += 1
    use_plain = bool(is_native_crash and cfg.plain_on_native_crash)
    if isinstance(target, ManualRun):
        argv = replace_argv_for_restart(list(target.argv), remaining, plain=use_plain)
        target.argv = argv
    else:
        argv = _row_restart_argv(desk_dir, target, remaining, plain=use_plain)

    candidate_run_id = new_run_id or uuid.uuid4().hex
    context_path = write_restart_context(
        desk_dir,
        candidate_run_id,
        previous_run_id=run_id,
        attempt=target.restarts_used,
        reason=_result_reason(result) or target.last_event,
        error_type=_result_error_type(result) or target.last_error_type,
        failure_class=failure_class,
        task_id=_result_task_id(result),
        native_crash=is_native_crash,
    )

    spawned = _invoke_spawn_run_child(spawn_run_child, target, argv, candidate_run_id)
    target.status = "running"  # type: ignore[assignment]
    target.last_event = f"restarted; {remaining} cycles"
    if isinstance(spawned, str) and spawned:
        target.run_id = spawned
        if spawned != candidate_run_id and context_path.is_file():
            renamed = desk_dir / "restart-context" / f"{spawned}.json"
            context_path.replace(renamed)
    elif new_run_id:
        target.run_id = candidate_run_id
    target.last_spawn_at = _timestamp_to_iso(now)
    _log_outcome(
        log,
        subject_id=subject,
        run_id=run_id,
        outcome="restart",
        restarts_used=target.restarts_used,
        next_cycles=remaining,
        last_event=target.last_event,
    )
    save_queue(desk_dir, queue)
    return queue


def stub_run_supervision(
    project_root: Path,
    desk_dir: Path,
    queue: QueueFile,
) -> None:
    """Placeholder for wiring the supervision thread into ``run_desk``."""
    _ = (project_root, desk_dir, queue)


def stub_run_tui(
    project_root: Path,
    desk_dir: Path,
    queue: QueueFile,
) -> None:
    """Placeholder for the Rich desk TUI (task 21+)."""
    _ = (project_root, desk_dir, queue)


def _wait_until_shutdown(
    *,
    stop_event: threading.Event | None,
    shutdown_when_missing: Path | None,
) -> None:
    if stop_event is not None:
        stop_event.wait()
        return
    if shutdown_when_missing is not None:
        while shutdown_when_missing.is_file():
            time.sleep(0.05)
        return
    threading.Event().wait()


def run_desk(
    project_root: Path,
    *,
    stop_event: threading.Event | None = None,
    shutdown_when_missing: Path | None = None,
) -> int:
    """Acquire the desk lock, adopt runs, and show the desk until it quits.

    Test harnesses pass ``stop_event`` or ``shutdown_when_missing`` and keep
    the supervision and TUI stubs. A real desk process draws the queue instead.
    """
    root = project_root.expanduser().resolve()
    desk_dir = desk_dir_for(root)
    desk_dir.mkdir(parents=True, exist_ok=True)
    anchor = desk_lock_anchor(desk_dir)

    if not try_lock(anchor):
        print("desk already running", file=sys.stderr)
        return 1

    try:
        write_desk_json(desk_dir, root)
        try:
            queue = load_queue(desk_dir)
        except DeskQueueCorruptError as exc:
            print(str(exc) if str(exc) else resolve_queue_path(desk_dir), file=sys.stderr)
            return 1

        logs_dir_for(root).mkdir(parents=True, exist_ok=True)

        stub_run_adoption(root, desk_dir, queue)
        if stop_event is None and shutdown_when_missing is None:
            from cyclopsctl.desk_session import run_interactive_desk

            run_interactive_desk(root, desk_dir)
        else:
            stub_run_supervision(root, desk_dir, queue)
            stub_run_tui(root, desk_dir, queue)
            _wait_until_shutdown(
                stop_event=stop_event,
                shutdown_when_missing=shutdown_when_missing,
            )
    finally:
        release_lock(anchor)

    return 0


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Pipeline desk supervisor")
    parser.add_argument("--project-root", type=Path, required=True)
    parser.add_argument(
        "--shutdown-when-missing",
        type=Path,
        default=None,
        help=argparse.SUPPRESS,
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    return run_desk(
        args.project_root,
        shutdown_when_missing=args.shutdown_when_missing,
    )


if __name__ == "__main__":  # pragma: no cover - module entry
    raise SystemExit(main())