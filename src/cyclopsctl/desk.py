"""Pipeline desk process: lock, ``desk.json``, queue load, and lifecycle hooks."""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from queue import Queue
from typing import Any, Callable, TypedDict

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
from cyclopsctl.desk_run import result_path, run_lock_anchor
from cyclopsctl.host import (
    MEMORY_HEADROOM_MIN_FRACTION,
    MEMORY_HEADROOM_POLL_SECONDS,
    MemoryStatus,
    memory_status as host_memory_status,
)
from cyclopsctl.state import write_atomic
from cyclopsctl.tasks.lock import release_lock, try_lock

logger = logging.getLogger(__name__)

_RESULT_STATUS = {
    "completed": "completed",
    "needs_operator": "needs_operator",
    "stopped": "stopped",
    "failed": "failed",
    "host_pressure": "waiting",
}

_RESTART_IDLE_STATUSES = frozenset({"setup", "waiting"})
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

DESK_JSON_NAME = "desk.json"


class DeskRunResult(TypedDict, total=False):
    """Parsed ``results/<run-id>.json`` payload for supervision events."""

    run_id: str
    outcome: str
    exit_code: int
    cycles_finished: int
    cycles_requested: int
    tag: str
    task_id: int | None
    error_type: str
    reason: str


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
    if not _rows_for_run(queue, run_id) and not _manual_runs_for_run(queue, run_id):
        logger.warning("result %s matches no queue row or manual run", path)
        return True
    _set_run_status(queue, run_id, status, last_event)
    return True


def _run_id_from_registration(path: Path, payload: dict[str, Any]) -> str:
    run_id = payload.get("run_id")
    if isinstance(run_id, str) and run_id:
        return run_id
    return path.stem


def _pipeline_has_live_run(queue: QueueFile, live_runs: dict[str, dict[str, Any]]) -> bool:
    return any(entry in live_runs for entry in queue.pipeline)


def adopt_runs(desk_dir: Path, queue: QueueFile) -> tuple[QueueFile, dict[str, dict[str, Any]]]:
    """Classify registrations under ``desk_dir/runs`` and update ``queue``.

    Live runs (lock held) are returned in ``live_runs``. A free lock with a
    result updates the row via :func:`_apply_result_to_row` and does not
    advance the pipeline. A free lock with no result marks the row or manual
    run ``crashed``. Rows still in ``setup`` or ``waiting`` become ``stopped``.
    The pipeline is cleared unless a live run id is listed in it.
    """
    live_runs: dict[str, dict[str, Any]] = {}
    idle_row_ids = {row.id for row in queue.rows if row.status in _RESTART_IDLE_STATUSES}
    touched_row_ids: set[str] = set()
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
                if run_id in handle_by_run:
                    if _run_ended_by_handle(handle_by_run[run_id]):
                        ended = True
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


def _classify_completed(
    cycles: int | str,
    statuses: list[str],
    done_at_start: int | None,
) -> _OutcomeDecision:
    """Map a ``completed`` result onto the PRD outcome table."""
    if all(status in _FINISHED_TASK_STATUSES for status in statuses):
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


def _decision_for_target(
    cycles: int | str,
    done_at_start: int | None,
    tag: str,
    outcome: str | None,
    result: DeskRunResult | None,
    task_store_reader: Callable[[str], Any],
) -> _OutcomeDecision:
    if outcome is None or outcome == "host_pressure":
        label = "host_pressure" if outcome == "host_pressure" else "no result"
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
        return _OutcomeDecision("failed", _result_reason(result) or "failed", "stop")
    if outcome == "completed":
        return _classify_completed(
            cycles,
            _task_statuses(task_store_reader, tag),
            done_at_start,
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
    spawn_setup_child: Callable[[Row], Any],
    spawn_run_child: Callable[[Row | ManualRun, int], Any],
) -> None:
    queue.pipeline = [row_id for row_id in queue.pipeline if row_id != finished_row_id]
    if not queue.pipeline:
        return
    next_row = get_row(queue, queue.pipeline[0])
    if next_row is None:
        queue.pipeline.clear()
        return
    spawn_setup_child(next_row)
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
) -> QueueFile:
    """Apply one supervision outcome to the matching row or manual run.

    ``task_store_reader(tag)`` returns tasks (or ``{"tasks": ...}``) with a
    ``status`` field. ``spawn_setup_child(row)`` and
    ``spawn_run_child(target, cycles)`` run only when the outcome table says
    to advance or continue. A ``host_pressure`` result or a missing result
    sets ``waiting`` and appends ``{"run_id": ...}`` to ``queue.restart_requests``.
    Restart limits are applied later.
    """
    log = _supervision_logger(desk_dir)
    outcome = _result_outcome(result)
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

    for target in targets:
        cycles = target.cycles if isinstance(target, Row) else target.cycles_requested
        decision = _decision_for_target(
            cycles,
            target.done_at_start,
            target.tag,
            outcome,
            result,
            task_store_reader,
        )
        target.status = decision.status  # type: ignore[assignment]
        target.last_event = decision.last_event
        if decision.action == "continue":
            done_now = _count_status(_task_statuses(task_store_reader, target.tag), "done")
            target.done_at_start = done_now
            spawned = spawn_run_child(target, decision.next_cycles or 0)
            if isinstance(spawned, str) and spawned:
                if isinstance(target, Row):
                    target.run_id = spawned
                else:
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


def replace_argv_for_restart(argv: list[str], remaining: int) -> list[str]:
    """Drop ``--fresh`` and ``--task-id``, set ``--cycles``, and add ``--resume``."""
    replaced: list[str] = []
    has_resume = False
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
        replaced.append(token)
        index += 1
    if not cycles_set:
        replaced.extend(["--cycles", str(remaining)])
    if not has_resume:
        replaced.append("--resume")
    return replaced


def _row_restart_argv(desk_dir: Path, row: Row, remaining: int) -> list[str]:
    project_root = desk_dir.parent.parent
    argv = [
        sys.executable,
        "-m",
        "cyclopsctl",
        "run",
        "--cycles",
        str(remaining),
        "--tag",
        row.tag,
        "--resume",
        "--project-root",
        str(project_root),
    ]
    return replace_argv_for_restart(argv, remaining)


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
    ) -> None:
        self.kind = kind
        self.run_id = run_id
        self.host_pressure = host_pressure
        self.finished_row_id = finished_row_id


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
    clock: Callable[[], float] = time.monotonic,
    memory_status: Callable[[], MemoryStatus | None] = host_memory_status,
    sleep_fn: Callable[[float], None] = time.sleep,
    checkout_busy_fn: Callable[[Path], bool] | None = None,
    spawn_setup_child: Callable[[Row], Any] | None = None,
    spawn_pipeline_run: Callable[[Row | ManualRun, int], Any] | None = None,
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


def handle_restart_request(
    desk_dir: Path,
    queue: QueueFile,
    run_id: str,
    row_or_manual_run: Row | ManualRun,
    task_store_reader: Callable[[str], Any],
    spawn_run_child: Callable[[Row | ManualRun, list[str]], Any],
    clock: Callable[[], float] = time.monotonic,
) -> QueueFile:
    """Apply remaining-cycle, argv, and restart-limit policy, then spawn or stop.

    ``clock`` is monotonic time of the restart decision. Two replacement deaths
    within ``_IMMEDIATE_DEATH_SECONDS`` of their spawn mark the subject
    ``crashed``. Three restarts without a growth in the tag ``done`` count do
    the same on the next request. Checkout gating and the host-pressure memory
    wait run in ``pump_waiting_actions`` before this function is called.
    """
    target = row_or_manual_run
    log = _supervision_logger(desk_dir)
    remaining = compute_remaining_cycles(target, task_store_reader)
    statuses = _task_statuses(task_store_reader, target.tag)
    done_now = _count_status(statuses, "done")
    subject = _restart_subject_id(target)

    if remaining <= 0:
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

    seen = getattr(target, "_restart_done_seen", None)
    if isinstance(seen, int) and done_now > seen:
        target.restarts_used = 0
    target._restart_done_seen = done_now  # type: ignore[attr-defined]

    now = clock()
    last_spawn = getattr(target, "_last_spawn_monotonic", None)
    immediate = int(getattr(target, "_immediate_deaths", 0) or 0)
    if isinstance(last_spawn, (int, float)) and (now - float(last_spawn)) < _IMMEDIATE_DEATH_SECONDS:
        immediate += 1
    else:
        immediate = 0
    target._immediate_deaths = immediate  # type: ignore[attr-defined]

    crashed_event = ""
    if immediate >= _IMMEDIATE_DEATHS_BEFORE_CRASH:
        crashed_event = "replacement died within 15s of spawn"
    elif target.restarts_used >= _MAX_RESTARTS_WITHOUT_PROGRESS:
        crashed_event = "restart limit without progress"

    if crashed_event:
        target.status = "crashed"  # type: ignore[assignment]
        target.last_event = crashed_event
        _stop_pipeline_for(queue, target)
        _log_outcome(
            log,
            subject_id=subject,
            run_id=run_id,
            outcome="crashed",
            restarts_used=target.restarts_used,
            next_cycles=remaining,
            last_event=crashed_event,
        )
        save_queue(desk_dir, queue)
        return queue

    target.restarts_used += 1
    if isinstance(target, ManualRun):
        argv = replace_argv_for_restart(list(target.argv), remaining)
        target.argv = argv
    else:
        argv = _row_restart_argv(desk_dir, target, remaining)
    spawned = spawn_run_child(target, argv)
    target.status = "running"  # type: ignore[assignment]
    target.last_event = f"restarted; {remaining} cycles"
    if isinstance(spawned, str) and spawned:
        target.run_id = spawned
    target._last_spawn_monotonic = now  # type: ignore[attr-defined]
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
    """Acquire the desk lock, bootstrap files, run stubs, and shut down cleanly."""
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