"""Configurable cycle task selection (task 16)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from cyclopsctl.config import (
    DEFAULT_TASK_SOURCE,
    CyclopsctlConfig,
    TaskSource,
    normalize_task_source,
)
from cyclopsctl.prompt import snapshot_handover
from cyclopsctl.tasks.cli import (
    NEXT_SELECTABLE_STATUSES,
    get_next_task,
    get_task_by_id,
    list_pending_task_results,
    pending_task_dependencies_satisfied,
    task_selection_eligibility_reason,
)
from cyclopsctl.tasks.types import NextTaskLookup, NextTaskResult, call_get_next_task

ListPendingTasksFn = Callable[..., list[NextTaskResult]]
GetTaskByIdFn = Callable[..., NextTaskLookup]
GetNextTaskFn = Callable[..., NextTaskLookup]

# Sentinel written by the update agent when the task queue is empty.
QUEUE_COMPLETE_TASK_ID = 0


class TaskSelectionError(RuntimeError):
    """Task selection or validation failed."""


class TaskQueueBlockedError(RuntimeError):
    """Nothing is runnable but pending tasks remain: the phase is not complete.

    Raised instead of reporting "Task queue empty" when the runnable frontier
    was excluded (``--resume`` skips) or every remaining task waits on a
    dependency that is not done. The run stops without clearing the state
    file or writing history, so the pending work is never reported as a
    finished phase.
    """

    def __init__(
        self,
        *,
        pending_ids: tuple[int, ...],
        excluded_ids: tuple[int, ...],
        blocked_ids: tuple[int, ...],
        tag: str | None,
        reason: str | None = None,
    ) -> None:
        self.pending_ids = pending_ids
        self.excluded_ids = excluded_ids
        self.blocked_ids = blocked_ids
        self.tag = tag
        self.reason = reason
        super().__init__(self._message())

    def _message(self) -> str:
        tag_part = f" on tag {self.tag!r}" if self.tag else ""
        parts = [
            f"Task queue{tag_part} is not complete: {len(self.pending_ids)} pending task(s) "
            f"remain but none is runnable (ids: {_format_ids(self.pending_ids)})."
        ]
        if self.excluded_ids:
            parts.append(
                "Excluded from selection this run (--resume / already-finished ids): "
                f"{_format_ids(self.excluded_ids)}."
            )
        if self.blocked_ids:
            parts.append(
                f"Blocked on dependencies that are not done: {_format_ids(self.blocked_ids)}."
            )
        if self.reason:
            parts.append(f"Backend: {self.reason}.")
        parts.append(
            "Check `cyclopsctl tasks list pending` and the task dependencies; "
            "the run did not mark the phase complete."
        )
        return " ".join(parts)


def _format_ids(ids: tuple[int, ...]) -> str:
    return ", ".join(str(task_id) for task_id in ids) if ids else "none"


def task_status_is_runnable(status: str | None) -> bool:
    """Whether a task with ``status`` may drive a cycle.

    ``pending`` is the normal case. ``in-progress`` is a task cyclopsctl
    marked at cycle start whose run never reached the update phase (crash,
    reboot, budget breach); it must be continued, not skipped.
    """
    return (status or "").strip() in NEXT_SELECTABLE_STATUSES


def format_selection_mismatch_message(
    *,
    selected_task_id: int,
    backend_next_id: int,
    task_source: TaskSource,
    project_root: Path,
) -> str:
    """Build a warning when the selected task differs from backend next."""
    return (
        f"Selected task ID {selected_task_id} does not match "
        f"backend next task ID {backend_next_id} "
        f"(task-source: {task_source}; project: {project_root})"
    )


def handover_selection_fallback_reason(
    config: CyclopsctlConfig,
    *,
    tag: str | None,
    allow_missing_handover: bool,
    get_task_by_id_fn: GetTaskByIdFn,
) -> str | None:
    """
    Return why handover mode should defer to backend next.

    Covers missing handover, queue-complete sentinel (Task ID 0), unknown ids,
    and stale handovers pointing at non-pending tasks.
    """
    snap = snapshot_handover(
        config.current_handover,
        allow_missing=allow_missing_handover,
    )
    if snap.missing:
        return "handover file missing"
    if snap.task_id is None:
        return "handover missing Task ID marker"
    if snap.task_id <= QUEUE_COMPLETE_TASK_ID:
        return (
            f"handover Task ID {snap.task_id} is not an active task "
            "(queue-complete sentinel)"
        )

    lookup = get_task_by_id_fn(
        config.project_root,
        snap.task_id,
        tag=tag,
    )
    if not lookup.found or lookup.task is None:
        return f"handover Task ID {snap.task_id} was not found in the task queue"
    if not task_status_is_runnable(lookup.task.status):
        return (
            f"handover Task ID {snap.task_id} is not pending "
            f"(status: {lookup.task.status!r})"
        )
    if not pending_task_dependencies_satisfied(
        config.project_root,
        snap.task_id,
        tag=tag,
    ):
        return (
            f"handover Task ID {snap.task_id} has dependencies that are not done"
        )
    block = task_selection_eligibility_reason(
        config.project_root,
        snap.task_id,
        tag=tag,
    )
    if block is not None:
        return f"handover Task ID {snap.task_id} is not eligible ({block})"
    return None


def _resolve_handover_task(
    config: CyclopsctlConfig,
    *,
    tag: str | None,
    allow_missing_handover: bool,
    get_task_by_id_fn: GetTaskByIdFn,
    get_next_task_fn: GetNextTaskFn,
    list_pending_tasks_fn: ListPendingTasksFn,
    exclude_task_ids: set[int] | None = None,
) -> NextTaskLookup:
    exclude = exclude_task_ids or set()
    fallback_reason = handover_selection_fallback_reason(
        config,
        tag=tag,
        allow_missing_handover=allow_missing_handover,
        get_task_by_id_fn=get_task_by_id_fn,
    )
    if fallback_reason is None:
        snap = snapshot_handover(
            config.current_handover,
            allow_missing=allow_missing_handover,
        )
        assert snap.task_id is not None
        if snap.task_id not in exclude:
            lookup = get_task_by_id_fn(
                config.project_root,
                snap.task_id,
                tag=tag,
            )
            if lookup.found and lookup.task is not None:
                return lookup

    _ = list_pending_tasks_fn
    return _call_next_task(
        get_next_task_fn,
        config.project_root,
        tag=tag,
        exclude_task_ids=exclude,
    )


def _call_next_task(
    get_next_task_fn: GetNextTaskFn,
    project_root: Path,
    *,
    tag: str | None,
    exclude_task_ids: set[int],
) -> NextTaskLookup:
    return call_get_next_task(  # type: ignore[return-value]
        get_next_task_fn,
        project_root,
        tag=tag,
        exclude_task_ids=exclude_task_ids,
    )


def _resolve_sequential_task(
    project_root: Path,
    *,
    tag: str | None,
    get_next_task_fn: GetNextTaskFn,
    exclude_task_ids: set[int] | None = None,
) -> NextTaskLookup:
    return _call_next_task(
        get_next_task_fn,
        project_root,
        tag=tag,
        exclude_task_ids=exclude_task_ids or set(),
    )


def validate_pinned_task_for_cycle(
    config: CyclopsctlConfig,
    task_id: int,
    *,
    tag: str | None,
    get_task_by_id_fn: GetTaskByIdFn,
) -> NextTaskLookup:
    """Validate ``--task-id`` / TOML ``task_id`` before the run loop selects it."""
    lookup = get_task_by_id_fn(config.project_root, task_id, tag=tag)
    if not lookup.found or lookup.task is None:
        raise TaskSelectionError(f"Pinned task ID {task_id} was not found in the task queue")

    task = lookup.task
    if not task_status_is_runnable(task.status):
        raise TaskSelectionError(
            f"Pinned task ID {task_id} is not pending (status: {task.status!r})"
        )
    block = task_selection_eligibility_reason(
        config.project_root,
        task_id,
        tag=tag,
    )
    if block is not None:
        raise TaskSelectionError(f"Pinned task ID {task_id} is not eligible ({block})")
    return lookup


def _resolve_pinned_task(
    config: CyclopsctlConfig,
    *,
    tag: str | None,
    get_task_by_id_fn: GetTaskByIdFn,
) -> NextTaskLookup:
    task_id = config.pinned_task_id
    assert task_id is not None
    return validate_pinned_task_for_cycle(
        config,
        task_id,
        tag=tag,
        get_task_by_id_fn=get_task_by_id_fn,
    )


@dataclass
class TaskSelectionState:
    """Tracks one-shot consumption of ``--task-id``."""

    pinned_task_id: int | None
    pin_consumed: bool = False


def resolve_cycle_task(
    config: CyclopsctlConfig,
    *,
    allow_missing_handover: bool = False,
    selection_state: TaskSelectionState | None = None,
    get_next_task_fn: GetNextTaskFn | None = None,
    list_pending_tasks_fn: ListPendingTasksFn | None = None,
    get_task_by_id_fn: GetTaskByIdFn | None = None,
    exclude_task_ids: set[int] | None = None,
) -> NextTaskLookup:
    """
    Select the task that drives one cyclopsctl cycle.

    Honors ``--task-id`` for the first unresolved cycle, then ``task_source``.
    """
    resolve_next = get_next_task_fn or get_next_task
    resolve_pending = list_pending_tasks_fn or list_pending_task_results
    resolve_show = get_task_by_id_fn or get_task_by_id
    tag = config.tag
    state = selection_state or TaskSelectionState(pinned_task_id=config.pinned_task_id)

    if state.pinned_task_id is not None and not state.pin_consumed:
        state.pin_consumed = True
        return _resolve_pinned_task(config, tag=tag, get_task_by_id_fn=resolve_show)

    if config.task_source == "sequential":
        _ = resolve_pending
        return _resolve_sequential_task(
            config.project_root,
            tag=tag,
            get_next_task_fn=resolve_next,
            exclude_task_ids=exclude_task_ids,
        )

    return _resolve_handover_task(
        config,
        tag=tag,
        allow_missing_handover=allow_missing_handover,
        get_task_by_id_fn=resolve_show,
        get_next_task_fn=resolve_next,
        list_pending_tasks_fn=resolve_pending,
        exclude_task_ids=exclude_task_ids,
    )


def build_cycle_task_resolver(
    config: CyclopsctlConfig,
    *,
    get_next_task_fn: GetNextTaskFn | None = None,
    list_pending_tasks_fn: ListPendingTasksFn | None = None,
    get_task_by_id_fn: GetTaskByIdFn | None = None,
    selection_state: TaskSelectionState | None = None,
) -> tuple[GetNextTaskFn, TaskSelectionState]:
    """
    Build a callable compatible with the loop's ``get_next_task_fn`` hook.

    The returned resolver accepts ``(project_root, tag=...)`` for test compatibility
    but reads task-source settings from ``config``. ``allow_missing_handover`` is
    enabled only on the first invocation (cycle 1 bootstrap).
    """
    state = selection_state or TaskSelectionState(pinned_task_id=config.pinned_task_id)
    call_count = {"n": 0}

    def resolve(
        _project_root: Path,
        *,
        tag: str | None = None,
        exclude_task_ids: set[int] | None = None,
    ) -> NextTaskLookup:
        call_count["n"] += 1
        _ = tag  # config.tag is authoritative for handover-backed selection
        return resolve_cycle_task(
            config,
            allow_missing_handover=call_count["n"] == 1,
            selection_state=state,
            get_next_task_fn=get_next_task_fn,
            list_pending_tasks_fn=list_pending_tasks_fn,
            get_task_by_id_fn=get_task_by_id_fn,
            exclude_task_ids=exclude_task_ids,
        )

    return resolve, state


__all__ = [
    "GetNextTaskFn",
    "GetTaskByIdFn",
    "ListPendingTasksFn",
    "QUEUE_COMPLETE_TASK_ID",
    "TaskQueueBlockedError",
    "TaskSelectionError",
    "TaskSelectionState",
    "build_cycle_task_resolver",
    "format_selection_mismatch_message",
    "handover_selection_fallback_reason",
    "resolve_cycle_task",
    "validate_pinned_task_for_cycle",
    "task_status_is_runnable",
]
