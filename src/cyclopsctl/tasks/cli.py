"""Native task CRUD operations and ``cyclopsctl tasks`` CLI output formatting."""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any

from rich.console import Console
from rich.table import Table

from dataclasses import dataclass

from cyclopsctl.config import resolve_project_root
from cyclopsctl.phases.definitions import load_phases_definitions, resolve_phases_json_path
from cyclopsctl.phases.state import load_phase_state, resolve_phase_state_path

if TYPE_CHECKING:
    from cyclopsctl.phases.selection import PhasesContext
from cyclopsctl.tasks.lock import TaskStoreLockTimeout, task_store_lock
from cyclopsctl.tasks.store import (
    TaskStore,
    TaskStoreCorruptError,
    TaskStoreError,
    TaskStoreNotFoundError,
    TaskStoreValidationError,
    load_tasks_document,
)
from cyclopsctl.tasks.cloud_fields import default_result_path
from cyclopsctl.tasks.types import NextTaskLookup, NextTaskResult, TaskShowDetail

DONE_STATUS = "done"
IN_PROGRESS_STATUS = "in-progress"
# A cancelled dependency no longer gates its dependents; treating it as
# unsatisfied would block the queue forever with no way to recover.
DEPENDENCY_SATISFIED_STATUSES: frozenset[str] = frozenset({DONE_STATUS, "cancelled"})
# Statuses ``next`` may select, in order of preference. A task left
# ``in-progress`` by a crashed cycle is resumed before new pending work.
NEXT_SELECTABLE_STATUSES: tuple[str, ...] = (IN_PROGRESS_STATUS, "pending")
ALLOWED_STATUSES: frozenset[str] = frozenset(
    {
        "pending",
        "in-progress",
        "done",
        "review",
        "cancelled",
        "blocked",
        "deferred",
    }
)


class TasksCliError(RuntimeError):
    """Native tasks CLI failure with a stable exit code."""

    exit_code: int = 1


def _utc_timestamp() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace(
        "+00:00", "Z"
    )


def _numeric_id(task: dict[str, Any]) -> int:
    task_id = task.get("id")
    if task_id is None:
        raise TasksCliError("task record is missing id")
    try:
        return int(task_id)
    except (TypeError, ValueError) as exc:
        raise TasksCliError(f"invalid task id: {task_id!r}") from exc


def _task_status(task: dict[str, Any]) -> str:
    status = task.get("status")
    if not isinstance(status, str) or not status.strip():
        raise TasksCliError("task record is missing status")
    return status.strip()


def _dependencies(task: dict[str, Any]) -> list[str]:
    deps = task.get("dependencies", [])
    if deps is None:
        return []
    if not isinstance(deps, list):
        raise TasksCliError("task dependencies must be a list")
    return [str(dep) for dep in deps]


def _tasks_by_id(tasks: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    indexed: dict[str, dict[str, Any]] = {}
    for task in tasks:
        if not isinstance(task, dict):
            raise TasksCliError("each task must be a JSON object")
        indexed[str(_numeric_id(task))] = task
    return indexed


def _resolve_tag(store: TaskStore, tag: str | None) -> str:
    return tag if tag is not None else store.current_tag()


def _load_tag_tasks(store: TaskStore, tag: str | None) -> tuple[str, list[dict[str, Any]]]:
    active_tag = _resolve_tag(store, tag)
    try:
        tasks = store.load_tag_tasks(active_tag)
    except TaskStoreNotFoundError as exc:
        raise TasksCliError(str(exc)) from exc
    except TaskStoreCorruptError as exc:
        raise TasksCliError(str(exc)) from exc
    return active_tag, tasks


def _find_task(
    tasks: list[dict[str, Any]],
    task_id: str,
) -> dict[str, Any] | None:
    normalized = str(task_id).strip()
    if not normalized:
        raise TasksCliError("task id must be non-empty")
    for task in tasks:
        if str(_numeric_id(task)) == normalized:
            return task
    return None


def _dependencies_satisfied(
    task: dict[str, Any],
    *,
    tasks_by_id: dict[str, dict[str, Any]],
) -> bool:
    for dep in _dependencies(task):
        dep_task = tasks_by_id.get(dep)
        if dep_task is None:
            return False
        if _task_status(dep_task) not in DEPENDENCY_SATISFIED_STATUSES:
            return False
    return True


def _unsatisfied_dependencies(
    task: dict[str, Any],
    *,
    tasks_by_id: dict[str, dict[str, Any]],
) -> list[str]:
    """Describe each dependency that blocks ``task`` (for diagnostics)."""
    blockers: list[str] = []
    for dep in _dependencies(task):
        dep_task = tasks_by_id.get(dep)
        if dep_task is None:
            blockers.append(f"{dep} (missing)")
            continue
        status = _task_status(dep_task)
        if status not in DEPENDENCY_SATISFIED_STATUSES:
            blockers.append(f"{dep} ({status})")
    return blockers


def _summary_task_dict(task: dict[str, Any]) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "id": str(_numeric_id(task)),
        "title": str(task.get("title", "")),
    }
    status = task.get("status")
    if status is not None:
        payload["status"] = str(status)
    priority = task.get("priority")
    if priority is not None:
        payload["priority"] = str(priority)
    complexity = task.get("complexity")
    if complexity is not None:
        payload["complexity"] = complexity
    deps = _dependencies(task)
    if deps:
        payload["dependencies"] = deps
    description = task.get("description")
    if description is not None:
        payload["description"] = str(description)
    phase = task.get("phase")
    if phase is not None:
        phase_text = str(phase).strip()
        if phase_text:
            payload["phase"] = phase_text
    payload["model_tier"] = task.get("modelTier")
    payload["oversized"] = bool(task.get("oversized", False))
    return payload


LIST_STATUS_FILTERS: frozenset[str] = frozenset(
    {"all", "pending", "done", *ALLOWED_STATUSES}
)


def _filter_tasks_by_status(
    tasks: list[dict[str, Any]],
    status_filter: str | None,
) -> list[dict[str, Any]]:
    """Filter tasks by status keyword (``all`` / omitted = no filter)."""
    if status_filter is None or status_filter == "all":
        return list(tasks)
    if status_filter == "pending":
        return [
            task
            for task in tasks
            if isinstance(task, dict) and _task_status(task) != DONE_STATUS
        ]
    if status_filter == "done":
        return [
            task
            for task in tasks
            if isinstance(task, dict) and _task_status(task) == DONE_STATUS
        ]
    return [
        task
        for task in tasks
        if isinstance(task, dict) and _task_status(task) == status_filter
    ]


def _sorted_tasks(tasks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    filtered = [task for task in tasks if isinstance(task, dict)]
    filtered.sort(key=_numeric_id)
    return filtered


def task_to_next_result(task: dict[str, Any], *, tag: str) -> NextTaskResult:
    """Convert a stored task record into ``NextTaskResult``."""
    summary = _summary_task_dict(task)
    complexity_raw = summary.get("complexity")
    complexity: int | None
    if complexity_raw is None:
        complexity = None
    else:
        try:
            complexity = int(complexity_raw)
        except (TypeError, ValueError) as exc:
            raise TasksCliError(
                f"invalid complexity value in task record: {complexity_raw!r}"
            ) from exc
    return NextTaskResult(
        task_id=str(summary["id"]),
        title=str(summary["title"]),
        status=str(summary["status"]) if summary.get("status") is not None else None,
        priority=str(summary["priority"]) if summary.get("priority") is not None else None,
        complexity=complexity,
        tag=tag,
        description=(
            str(summary["description"])
            if summary.get("description") is not None
            else None
        ),
        model_tier=task.get("modelTier"),
        oversized=bool(task.get("oversized", False)),
    )


def _task_show_detail(task: dict[str, Any], *, tag: str | None = None) -> TaskShowDetail:
    summary = _summary_task_dict(task)
    complexity_raw = task.get("complexity")
    complexity: int | None
    if complexity_raw is None:
        complexity = None
    else:
        try:
            complexity = int(complexity_raw)
        except (TypeError, ValueError) as exc:
            raise TasksCliError(
                f"invalid complexity value in task record: {complexity_raw!r}"
            ) from exc

    description = task.get("description")
    details = task.get("details")
    test_strategy = task.get("testStrategy")
    manual_verification = task.get("manualVerification")
    status = task.get("status")
    priority = task.get("priority")
    phase_raw = task.get("phase")
    phase: str | None
    if phase_raw is None:
        phase = None
    else:
        phase_text = str(phase_raw).strip()
        phase = phase_text if phase_text else None

    attempt: int | None = None
    attempt_raw = task.get("attempt")
    if (
        isinstance(attempt_raw, int)
        and not isinstance(attempt_raw, bool)
        and attempt_raw >= 1
    ):
        attempt = attempt_raw

    executor = _task_executor(task)
    executor_reason: str | None = None
    needs_repo = False
    result_path: str | None = None
    if executor is not None:
        reason_raw = task.get("executorReason")
        if reason_raw is not None:
            executor_reason = str(reason_raw)
        needs_repo = bool(task.get("needsRepo", False))
        path_raw = task.get("resultPath")
        if path_raw is not None and str(path_raw).strip():
            result_path = str(path_raw).strip()
        else:
            resolved_tag = tag if tag is not None else "master"
            result_path = default_result_path(resolved_tag, summary["id"])

    paths_raw = task.get("paths")
    paths: tuple[str, ...] | None = None
    if isinstance(paths_raw, list) and paths_raw:
        paths = tuple(str(entry) for entry in paths_raw)

    return TaskShowDetail(
        task_id=str(summary["id"]),
        title=str(summary["title"]),
        description=str(description) if description is not None else None,
        details=str(details) if details is not None else None,
        test_strategy=str(test_strategy) if test_strategy is not None else None,
        priority=str(priority) if priority is not None else None,
        dependencies=tuple(_dependencies(task)),
        status=str(status) if status is not None else None,
        complexity=complexity,
        manual_verification=(
            str(manual_verification).strip()
            if manual_verification is not None and str(manual_verification).strip()
            else None
        ),
        phase=phase,
        attempt=attempt,
        executor=executor,
        executor_reason=executor_reason,
        needs_repo=needs_repo,
        result_path=result_path,
        paths=paths,
        model_tier=task.get("modelTier"),
        oversized=bool(task.get("oversized", False)),
    )


def _show_task_record(task: dict[str, Any]) -> dict[str, Any]:
    """Return the stored task dict with string id for JSON consumers."""
    payload = dict(task)
    payload["id"] = str(_numeric_id(task))
    deps = payload.get("dependencies")
    if isinstance(deps, list):
        payload["dependencies"] = [str(dep) for dep in deps]
    if "topics" not in payload:
        payload["topics"] = None
    return payload


def list_tasks(
    project_root: Path,
    *,
    tag: str | None = None,
    status_filter: str | None = None,
) -> tuple[str, list[dict[str, Any]]]:
    """Return tasks for a tag, optionally filtered by status, sorted by numeric id."""
    store = TaskStore(project_root.resolve())
    active_tag, tasks = _load_tag_tasks(store, tag)
    filtered = _filter_tasks_by_status(tasks, status_filter)
    return active_tag, _sorted_tasks(filtered)


def list_pending_tasks(
    project_root: Path,
    *,
    tag: str | None = None,
) -> tuple[str, list[dict[str, Any]]]:
    """Return non-done tasks for a tag, sorted by numeric id."""
    return list_tasks(project_root, tag=tag, status_filter="pending")


def list_pending_task_results(
    project_root: Path,
    *,
    tag: str | None = None,
) -> list[NextTaskResult]:
    """Return pending tasks as ``NextTaskResult`` records for cyclopsctl hooks."""
    active_tag, tasks = list_pending_tasks(project_root, tag=tag)
    return [task_to_next_result(task, tag=active_tag) for task in tasks]


def pending_task_dependencies_satisfied(
    project_root: Path,
    task_id: int,
    *,
    tag: str | None = None,
) -> bool:
    """Return whether a stored task's dependencies are all done.

    Missing storage or an unknown task is treated as satisfied so callers that
    only have a handover id can still select it.
    """
    try:
        store = TaskStore(project_root.resolve())
        _active_tag, tasks = _load_tag_tasks(store, tag)
    except (TaskStoreNotFoundError, TasksCliError):
        return True
    task = _find_task(tasks, str(task_id))
    if task is None:
        return True
    return _dependencies_satisfied(task, tasks_by_id=_tasks_by_id(tasks))


def _load_phases_context_for_selection(project_root: Path, tag: str) -> PhasesContext:
    """Load phase definitions and runtime state, or legacy mode when unphased."""
    from cyclopsctl.phases.selection import PhasesContext

    phases_path = resolve_phases_json_path(project_root)
    if not phases_path.is_file():
        return PhasesContext(config=None)
    config = load_phases_definitions(project_root, tag)
    if config is None:
        return PhasesContext(config=None)
    state_path = resolve_phase_state_path(project_root)
    tag_state = load_phase_state(state_path, tag)
    return PhasesContext(config=config, tag_state=tag_state)


def task_selection_eligibility_reason(
    project_root: Path,
    task_id: int | str,
    *,
    tag: str | None = None,
) -> str | None:
    """Return a block reason when the task fails ``task_eligible``; else ``None``."""
    from cyclopsctl.phases.selection import (
        EligibilityCandidate,
        eligibility_block_reason,
        task_eligible,
    )

    resolved = project_root.resolve()
    try:
        store = TaskStore(resolved)
        active_tag, tasks = _load_tag_tasks(store, tag)
    except (TaskStoreNotFoundError, TasksCliError):
        return None

    task = _find_task(tasks, str(task_id))
    if task is None:
        return None

    indexed = _tasks_by_id(tasks)
    phases_ctx = _load_phases_context_for_selection(resolved, active_tag)
    if task_eligible(task, indexed, phases_ctx):
        return None
    return eligibility_block_reason(
        EligibilityCandidate(task=task, tasks_by_id=indexed, phases_ctx=phases_ctx)
    ) or "not eligible"


def get_next_task(
    project_root: Path,
    *,
    tag: str | None = None,
    exclude_task_ids: set[int] | None = None,
) -> NextTaskLookup:
    """Return the next runnable task.

    Preference order: the lowest ``in-progress`` task (resume work a crashed
    cycle left behind), then the lowest ``pending`` task. Dependencies count as
    satisfied when ``done`` or ``cancelled``. When nothing is eligible the
    returned lookup carries a ``reason`` describing why.
    """
    resolved = project_root.resolve()
    store = TaskStore(resolved)
    active_tag, tasks = _load_tag_tasks(store, tag)
    indexed = _tasks_by_id(tasks)
    exclude = exclude_task_ids or set()
    records = [task for task in tasks if isinstance(task, dict)]
    phases_ctx = _load_phases_context_for_selection(resolved, active_tag)
    from cyclopsctl.phases.selection import task_eligible

    for status in NEXT_SELECTABLE_STATUSES:
        eligible = [
            task
            for task in records
            if _task_status(task) == status
            and _numeric_id(task) not in exclude
            and task_eligible(task, indexed, phases_ctx)
        ]
        if eligible:
            selected = min(eligible, key=_numeric_id)
            return NextTaskLookup.from_task(
                task_to_next_result(selected, tag=active_tag),
                tag=active_tag,
            )

    return _explain_empty_next(
        records,
        tasks_by_id=indexed,
        exclude=exclude,
        tag=active_tag,
        phases_ctx=phases_ctx,
    )


def _explain_empty_next(
    records: list[dict[str, Any]],
    *,
    tasks_by_id: dict[str, dict[str, Any]],
    exclude: set[int],
    tag: str,
    phases_ctx: PhasesContext,
) -> NextTaskLookup:
    """Build an empty lookup whose ``reason`` says why nothing is runnable."""
    from cyclopsctl.phases.selection import (
        EligibilityCandidate,
        dependencies_satisfied,
        eligibility_block_reason,
        task_eligible,
    )

    if not records:
        return NextTaskLookup.empty(tag=tag, reason=f"no tasks in tag {tag!r}")

    selectable = [t for t in records if _task_status(t) in NEXT_SELECTABLE_STATUSES]
    if not selectable:
        counts: dict[str, int] = {}
        for task in records:
            counts[_task_status(task)] = counts.get(_task_status(task), 0) + 1
        summary = ", ".join(f"{count} {status}" for status, count in sorted(counts.items()))
        return NextTaskLookup.empty(
            tag=tag, reason=f"no pending or in-progress tasks in tag {tag!r} ({summary})"
        )

    excluded = [t for t in selectable if _numeric_id(t) in exclude]
    not_excluded = [t for t in selectable if _numeric_id(t) not in exclude]
    dep_blocked = [
        t
        for t in not_excluded
        if not dependencies_satisfied(t, tasks_by_id=tasks_by_id)
    ]
    phase_blocked = [
        t
        for t in not_excluded
        if dependencies_satisfied(t, tasks_by_id=tasks_by_id)
        and not task_eligible(t, tasks_by_id, phases_ctx)
    ]
    blocked = dep_blocked + phase_blocked
    parts: list[str] = []
    if dep_blocked:
        described = "; ".join(
            f"task {_numeric_id(t)} waits on "
            + ", ".join(_unsatisfied_dependencies(t, tasks_by_id=tasks_by_id))
            for t in sorted(dep_blocked, key=_numeric_id)[:5]
        )
        parts.append(
            f"{len(dep_blocked)} blocked by unsatisfied dependencies ({described})"
        )
    if phase_blocked:
        sample = sorted(phase_blocked, key=_numeric_id)[0]
        gate_reason = eligibility_block_reason(
            EligibilityCandidate(
                task=sample,
                tasks_by_id=tasks_by_id,
                phases_ctx=phases_ctx,
            )
        )
        suffix = gate_reason or "phase closed"
        if len(phase_blocked) == 1:
            parts.append(f"1 blocked by phase eligibility ({suffix})")
        else:
            parts.append(
                f"{len(phase_blocked)} blocked by phase eligibility ({suffix})"
            )
    if excluded:
        ids = ", ".join(str(_numeric_id(t)) for t in sorted(excluded, key=_numeric_id))
        parts.append(f"{len(excluded)} excluded by the caller (ids: {ids})")
    reason = "; ".join(parts) if parts else "no eligible task"
    return NextTaskLookup.empty(
        tag=tag,
        reason=reason,
        blocked_task_ids=tuple(sorted(_numeric_id(t) for t in blocked)),
    )


def get_task_show_detail(
    project_root: Path,
    task_id: str,
    *,
    tag: str | None = None,
) -> TaskShowDetail:
    """Return full task detail for handover sync."""
    store = TaskStore(project_root.resolve())
    active_tag, tasks = _load_tag_tasks(store, tag)
    task = _find_task(tasks, task_id)
    if task is None:
        raise TasksCliError(f"task not found: {task_id}")
    return _task_show_detail(task, tag=active_tag)


def get_task_by_id(
    project_root: Path,
    task_id: str,
    *,
    tag: str | None = None,
) -> NextTaskLookup:
    """Return a summary lookup for one task id."""
    store = TaskStore(project_root.resolve())
    active_tag, tasks = _load_tag_tasks(store, tag)
    task = _find_task(tasks, task_id)
    if task is None:
        return NextTaskLookup.empty(tag=active_tag)
    return NextTaskLookup.from_task(
        task_to_next_result(task, tag=active_tag),
        tag=active_tag,
    )


def set_task_status(
    project_root: Path,
    task_id: str,
    status: str,
    *,
    tag: str | None = None,
) -> None:
    """Update a task status and ``updatedAt`` timestamp."""
    normalized_status = status.strip()
    if normalized_status not in ALLOWED_STATUSES:
        allowed = ", ".join(sorted(ALLOWED_STATUSES))
        raise TasksCliError(
            f"invalid status {status!r}; allowed values: {allowed}"
        )

    store = TaskStore(project_root.resolve())
    # Hold the advisory lock across load → modify → save so a concurrent
    # set-status (agent shell vs orchestrator) cannot drop either update.
    try:
        with task_store_lock(store.tasks_path):
            active_tag, tasks = _load_tag_tasks(store, tag)
            task = _find_task(tasks, task_id)
            if task is None:
                raise TasksCliError(f"task not found: {task_id}")

            updated = dict(task)
            updated["status"] = normalized_status
            updated["updatedAt"] = _utc_timestamp()

            replaced: list[dict[str, Any]] = []
            normalized_id = str(task_id).strip()
            for item in tasks:
                if str(_numeric_id(item)) == normalized_id:
                    replaced.append(updated)
                else:
                    replaced.append(item)

            store.save_tag_tasks(replaced, tag=active_tag, merge=True)
    except (TaskStoreCorruptError, TaskStoreValidationError, TaskStoreLockTimeout) as exc:
        raise TasksCliError(str(exc)) from exc


def format_list_json(
    tasks: list[dict[str, Any]],
    *,
    tag: str,
    status_filter: str | None = None,
) -> str:
    payload = {
        "tasks": [_summary_task_dict(task) for task in tasks],
        "tag": tag,
        "filter": _list_filter_label(status_filter),
    }
    return json.dumps(payload, indent=2)


def format_next_json(lookup: NextTaskLookup) -> str:
    payload: dict[str, Any] = {
        "found": lookup.found,
        "tag": lookup.tag,
    }
    if lookup.found and lookup.task is not None:
        task = lookup.task
        task_payload: dict[str, Any] = {
            "id": task.task_id,
            "title": task.title,
            "status": task.status,
            "priority": task.priority,
            "complexity": task.complexity,
            "description": task.description,
            "oversized": task.oversized,
        }
        if task.model_tier is not None:
            task_payload["model_tier"] = task.model_tier
        payload["task"] = task_payload
    else:
        payload["task"] = None
        payload["reason"] = lookup.reason
        payload["blocked_task_ids"] = list(lookup.blocked_task_ids)
    return json.dumps(payload, indent=2)


def format_show_json(detail: TaskShowDetail, *, task_record: dict[str, Any]) -> str:
    payload = {
        "found": True,
        "task": _show_task_record(task_record),
    }
    return json.dumps(payload, indent=2)


def _list_filter_label(status_filter: str | None) -> str:
    if status_filter is None or status_filter == "all":
        return "all"
    return status_filter


def _phase_display(task: dict[str, Any]) -> str:
    raw = task.get("phase")
    if raw is None:
        return "—"
    text = str(raw).strip()
    return text if text else "—"


def _task_executor(task: dict[str, Any]) -> str | None:
    raw = task.get("executor")
    if raw is None:
        return None
    text = str(raw).strip()
    return text if text else None


def _list_shows_executor_column(tasks: list[dict[str, Any]]) -> bool:
    return any(_task_executor(task) is not None for task in tasks)


def _executor_list_display(task: dict[str, Any]) -> str:
    executor = _task_executor(task)
    return executor if executor is not None else "—"


def _tier_or_complexity_display(task: dict[str, Any]) -> str:
    tier_raw = task.get("modelTier")
    if isinstance(tier_raw, str) and tier_raw.strip():
        tier = tier_raw.strip().lower()
        if task.get("oversized") is True:
            return f"{tier} (oversized)"
        return tier
    complexity_raw = task.get("complexity")
    if complexity_raw is not None:
        return str(complexity_raw)
    return "—"


def format_list_table(
    tasks: list[dict[str, Any]],
    *,
    tag: str,
    status_filter: str | None = None,
) -> Table:
    """Build a Rich table of tasks for terminal output."""
    label = _list_filter_label(status_filter)
    table = Table(
        title=f"Tasks ({tag}) — {label}",
        show_header=True,
        show_lines=False,
    )
    table.add_column("ID", style="bold", no_wrap=True)
    table.add_column("Title", overflow="fold")
    table.add_column("Status", no_wrap=True)
    table.add_column("Phase", no_wrap=True)
    table.add_column("Tier", no_wrap=True)
    table.add_column("Dependencies", no_wrap=True)
    show_executor = _list_shows_executor_column(tasks)
    if show_executor:
        table.add_column("Executor", no_wrap=True)

    if not tasks:
        empty_row = ["—", "(none)", "—", "—", "—", "—"]
        if show_executor:
            empty_row.append("—")
        table.add_row(*empty_row)
        return table

    for task in tasks:
        task_id = str(_numeric_id(task))
        title = str(task.get("title", ""))
        status = _task_status(task)
        phase_display = _phase_display(task)
        tier_display = _tier_or_complexity_display(task)
        deps = _dependencies(task)
        deps_display = ", ".join(deps) if deps else "—"
        row = [task_id, title, status, phase_display, tier_display, deps_display]
        if show_executor:
            row.append(_executor_list_display(task))
        table.add_row(*row)
    return table


def format_list_plain(
    tasks: list[dict[str, Any]],
    *,
    tag: str,
    status_filter: str | None = None,
) -> str:
    """Render task list as plain text (fixed-width table without Rich)."""
    label = _list_filter_label(status_filter)
    header = f"Tasks ({tag}) — {label}"
    if not tasks:
        return f"{header}\n  (none)"

    id_w = max(len("ID"), max(len(str(_numeric_id(task))) for task in tasks))
    status_w = max(
        len("Status"),
        max(len(_task_status(task)) for task in tasks),
    )
    phase_w = max(len("Phase"), max(len(_phase_display(task)) for task in tasks))
    tier_w = max(
        len("Tier"),
        max(len(_tier_or_complexity_display(task)) for task in tasks),
    )
    show_executor = _list_shows_executor_column(tasks)
    executor_w = 0
    if show_executor:
        executor_w = max(
            len("Executor"),
            max(len(_executor_list_display(task)) for task in tasks),
        )
    header_cols = (
        f"{'ID':>{id_w}}  {'Title':<24}  {'Status':<{status_w}}  "
        f"{'Phase':<{phase_w}}  {'Tier':<{tier_w}}  Dependencies"
    )
    rule_cols = (
        f"{'-' * id_w}  {'-' * 24}  {'-' * status_w}  "
        f"{'-' * phase_w}  {'-' * tier_w}  {'-' * 12}"
    )
    if show_executor:
        header_cols += f"  {'Executor':<{executor_w}}"
        rule_cols += f"  {'-' * executor_w}"
    lines = [header, header_cols, rule_cols]
    for task in tasks:
        task_id = str(_numeric_id(task))
        title = str(task.get("title", ""))[:24]
        status = _task_status(task)
        phase_display = _phase_display(task)
        tier_display = _tier_or_complexity_display(task)
        deps = _dependencies(task)
        deps_display = ", ".join(deps) if deps else "—"
        line = (
            f"{task_id:>{id_w}}  {title:<24}  {status:<{status_w}}  "
            f"{phase_display:<{phase_w}}  {tier_display:<{tier_w}}  {deps_display}"
        )
        if show_executor:
            line += f"  {_executor_list_display(task):<{executor_w}}"
        lines.append(line)
    return "\n".join(lines)


def format_next_plain(lookup: NextTaskLookup) -> str:
    if not lookup.found or lookup.task is None:
        tag = lookup.tag or "master"
        message = f"No eligible next task for tag {tag!r}."
        if lookup.reason:
            message += f" Reason: {lookup.reason}"
        return message
    task = lookup.task
    return f"Next task: {task.task_id} — {task.title} [{task.status}]"


def _format_topics_line(task_record: dict[str, Any] | None) -> str | None:
    if task_record is None:
        return None
    topics_raw = task_record.get("topics")
    if not isinstance(topics_raw, list) or not topics_raw:
        return None
    return f"topics: {', '.join(str(topic_id) for topic_id in topics_raw)}"


def _format_tier_or_complexity_line(detail: TaskShowDetail) -> str:
    if detail.model_tier is not None:
        line = f"Model Tier: {detail.model_tier}"
        if detail.oversized:
            line += " (oversized)"
        return line
    if detail.complexity is not None:
        return f"Complexity: {detail.complexity}"
    return "Model Tier: unknown"


def format_show_text(
    detail: TaskShowDetail,
    *,
    task_record: dict[str, Any] | None = None,
) -> str:
    lines = [
        f"Task {detail.task_id}: {detail.title}",
        f"Status: {detail.status}",
        f"Priority: {detail.priority}",
        _format_tier_or_complexity_line(detail),
        f"Dependencies: {', '.join(detail.dependencies) if detail.dependencies else '(none)'}",
    ]
    insert_at = 2
    if detail.phase:
        lines.insert(insert_at, f"Phase: {detail.phase}")
        insert_at += 1
    if detail.attempt is not None:
        lines.insert(insert_at, f"attempt: {detail.attempt}")
    if detail.description:
        lines.append(f"Description: {detail.description}")
    if detail.details:
        lines.append(f"Details: {detail.details}")
    if detail.test_strategy:
        lines.append(f"Test strategy: {detail.test_strategy}")
    if detail.paths:
        lines.append(f"Paths: {', '.join(detail.paths)}")
    topics_line = _format_topics_line(task_record)
    if topics_line is not None:
        lines.append(topics_line)
    if detail.executor is not None:
        lines.append(f"Executor: {detail.executor}")
        if detail.executor_reason is not None:
            lines.append(f"Executor reason: {detail.executor_reason}")
        lines.append(f"Needs repo: {'yes' if detail.needs_repo else 'no'}")
        if detail.result_path is not None:
            lines.append(f"Result path: {detail.result_path}")
    return "\n".join(lines)


def format_show_plain(
    detail: TaskShowDetail,
    *,
    task_record: dict[str, Any] | None = None,
) -> str:
    return format_show_text(detail, task_record=task_record)


@dataclass(frozen=True)
class TagSummary:
    """Per-tag task counts for ``cyclopsctl tasks tags``."""

    name: str
    total: int
    done: int
    pending: int
    active: bool


def list_all_tags(project_root: Path) -> tuple[str, list[TagSummary]]:
    """Return the active tag and a per-tag task-count summary."""
    store = TaskStore(project_root.resolve())
    active_tag = store.current_tag()
    if not store.tasks_path.is_file():
        return active_tag, []
    try:
        document = load_tasks_document(store.tasks_path)
    except (TaskStoreCorruptError, TaskStoreNotFoundError) as exc:
        raise TasksCliError(str(exc)) from exc

    summaries: list[TagSummary] = []
    for tag_name in sorted(document):
        tag_data = document[tag_name]
        tasks = tag_data.get("tasks", []) if isinstance(tag_data, dict) else []
        valid = [task for task in tasks if isinstance(task, dict)]
        done = sum(1 for task in valid if _task_status(task) == DONE_STATUS)
        total = len(valid)
        summaries.append(
            TagSummary(
                name=tag_name,
                total=total,
                done=done,
                pending=total - done,
                active=(tag_name == active_tag),
            )
        )
    return active_tag, summaries


def switch_tag(project_root: Path, name: str) -> str:
    """Set the active tag, validating that it exists in the tasks document."""
    normalized = str(name).strip()
    if not normalized:
        raise TasksCliError("tag name must be non-empty")
    store = TaskStore(project_root.resolve())
    if not store.tasks_path.is_file():
        raise TasksCliError(
            "no tasks document found; run `cyclopsctl init` first"
        )
    try:
        document = load_tasks_document(store.tasks_path)
    except (TaskStoreCorruptError, TaskStoreNotFoundError) as exc:
        raise TasksCliError(str(exc)) from exc
    if normalized not in document:
        available = ", ".join(sorted(document)) or "(none)"
        raise TasksCliError(
            f"tag not found: {normalized}. Available tags: {available}"
        )
    store.set_current_tag(normalized)
    return normalized


def format_tags_json(active_tag: str, summaries: list[TagSummary]) -> str:
    payload = {
        "activeTag": active_tag,
        "tags": [
            {
                "name": summary.name,
                "total": summary.total,
                "done": summary.done,
                "pending": summary.pending,
                "active": summary.active,
            }
            for summary in summaries
        ],
    }
    return json.dumps(payload, indent=2)


def format_tags_table(active_tag: str, summaries: list[TagSummary]) -> Table:
    table = Table(title="Task tags", show_header=True, show_lines=False)
    table.add_column("", no_wrap=True)
    table.add_column("Tag", style="bold", overflow="fold")
    table.add_column("Total", justify="right", no_wrap=True)
    table.add_column("Done", justify="right", no_wrap=True)
    table.add_column("Pending", justify="right", no_wrap=True)
    if not summaries:
        table.add_row("", "(none)", "—", "—", "—")
        return table
    for summary in summaries:
        marker = "►" if summary.active else ""
        table.add_row(
            marker,
            summary.name,
            str(summary.total),
            str(summary.done),
            str(summary.pending),
        )
    return table


def format_tags_plain(active_tag: str, summaries: list[TagSummary]) -> str:
    lines = [f"Task tags (active: {active_tag})"]
    if not summaries:
        lines.append("  (none)")
        return "\n".join(lines)
    for summary in summaries:
        marker = "* " if summary.active else "  "
        lines.append(
            f"{marker}{summary.name}: {summary.total} total, "
            f"{summary.done} done, {summary.pending} pending"
        )
    return "\n".join(lines)


def _emit_output(text: str) -> None:
    print(text)


def _emit_error(message: str) -> None:
    print(message, file=sys.stderr)


def run_list(args: argparse.Namespace) -> int:
    status_filter: str | None = getattr(args, "status_filter", None)
    if status_filter is not None and status_filter not in LIST_STATUS_FILTERS:
        allowed = ", ".join(sorted(LIST_STATUS_FILTERS))
        _emit_error(
            f"invalid status filter {status_filter!r}; allowed values: {allowed}"
        )
        return 1

    try:
        project_root = resolve_project_root(args.project_root)
        tag, tasks = list_tasks(
            project_root,
            tag=args.tag,
            status_filter=status_filter,
        )
    except TasksCliError as exc:
        _emit_error(str(exc))
        return exc.exit_code
    except TaskStoreError as exc:
        _emit_error(str(exc))
        return 1

    if args.format == "json":
        _emit_output(format_list_json(tasks, tag=tag, status_filter=status_filter))
    elif getattr(args, "plain_table", False):
        _emit_output(format_list_plain(tasks, tag=tag, status_filter=status_filter))
    else:
        Console().print(format_list_table(tasks, tag=tag, status_filter=status_filter))
    return 0


def run_show(args: argparse.Namespace) -> int:
    try:
        project_root = resolve_project_root(args.project_root)
        store = TaskStore(project_root)
        active_tag, tasks = _load_tag_tasks(store, args.tag)
        task = _find_task(tasks, args.task_id)
        if task is None:
            raise TasksCliError(f"task not found: {args.task_id}")
        detail = _task_show_detail(task, tag=active_tag)
    except TasksCliError as exc:
        _emit_error(str(exc))
        return exc.exit_code
    except TaskStoreError as exc:
        _emit_error(str(exc))
        return 1

    if args.format == "json":
        _emit_output(format_show_json(detail, task_record=task))
    else:
        _emit_output(format_show_plain(detail, task_record=task))
    return 0


def run_next(args: argparse.Namespace) -> int:
    try:
        project_root = resolve_project_root(args.project_root)
        lookup = get_next_task(project_root, tag=args.tag)
    except TasksCliError as exc:
        _emit_error(str(exc))
        return exc.exit_code
    except TaskStoreError as exc:
        _emit_error(str(exc))
        return 1

    if args.format == "json":
        _emit_output(format_next_json(lookup))
    else:
        _emit_output(format_next_plain(lookup))
    return 0


def run_set_status(args: argparse.Namespace) -> int:
    try:
        project_root = resolve_project_root(args.project_root)
        set_task_status(
            project_root,
            args.task_id,
            args.status,
            tag=args.tag,
        )
    except TasksCliError as exc:
        _emit_error(str(exc))
        return exc.exit_code
    except TaskStoreError as exc:
        _emit_error(str(exc))
        return 1

    if args.format == "json":
        payload = {
            "updated": True,
            "id": str(args.task_id),
            "status": args.status.strip(),
        }
        _emit_output(json.dumps(payload, indent=2))
    else:
        _emit_output(
            f"Updated task {args.task_id} status to {args.status.strip()!r}."
        )
    return 0


def run_tags(args: argparse.Namespace) -> int:
    try:
        project_root = resolve_project_root(args.project_root)
        active_tag, summaries = list_all_tags(project_root)
    except TasksCliError as exc:
        _emit_error(str(exc))
        return exc.exit_code
    except TaskStoreError as exc:
        _emit_error(str(exc))
        return 1

    if args.format == "json":
        _emit_output(format_tags_json(active_tag, summaries))
    elif getattr(args, "plain_table", False):
        _emit_output(format_tags_plain(active_tag, summaries))
    else:
        Console().print(format_tags_table(active_tag, summaries))
    return 0


def run_use_tag(args: argparse.Namespace) -> int:
    try:
        project_root = resolve_project_root(args.project_root)
        switched = switch_tag(project_root, args.name)
    except TasksCliError as exc:
        _emit_error(str(exc))
        return exc.exit_code
    except TaskStoreError as exc:
        _emit_error(str(exc))
        return 1

    if args.format == "json":
        _emit_output(json.dumps({"activeTag": switched}, indent=2))
    else:
        _emit_output(f"Switched active tag to {switched!r}.")
    return 0


def add_tasks_subparser(subparsers: argparse._SubParsersAction) -> None:
    """Register the ``cyclopsctl tasks`` command group."""
    tasks_parser = subparsers.add_parser(
        "tasks",
        help="Native task queue CRUD (list [filter], show, next, set-status, tags, use-tag)",
    )
    tasks_subparsers = tasks_parser.add_subparsers(dest="tasks_command", required=True)

    shared = argparse.ArgumentParser(add_help=False)
    shared.add_argument(
        "--project-root",
        type=Path,
        metavar="PATH",
        help="Project repository root (default: current working directory)",
    )
    shared.add_argument(
        "--tag",
        help="Task tag (default: current tag from native state.json)",
    )
    shared.add_argument(
        "--format",
        choices=["json", "plain"],
        default="plain",
        help="Output format (default: plain)",
    )

    list_parser = tasks_subparsers.add_parser(
        "list",
        parents=[shared],
        help="List tasks (table by default; optional status filter)",
    )
    list_parser.add_argument(
        "status_filter",
        nargs="?",
        default=None,
        metavar="FILTER",
        help=(
            "Optional filter: all (default), pending (non-done), done, or an exact "
            "status (in-progress, review, cancelled, blocked, deferred)"
        ),
    )
    list_parser.add_argument(
        "--plain-table",
        action="store_true",
        help="Use fixed-width text table instead of Rich (plain format only)",
    )
    list_parser.set_defaults(tasks_handler=run_list)

    show_parser = tasks_subparsers.add_parser(
        "show",
        parents=[shared],
        help="Show one task with full fields for handover sync",
    )
    show_parser.add_argument(
        "task_id",
        help="Parent task id",
    )
    show_parser.set_defaults(tasks_handler=run_show)

    next_parser = tasks_subparsers.add_parser(
        "next",
        parents=[shared],
        help="Return the lowest pending task with satisfied dependencies",
    )
    next_parser.set_defaults(tasks_handler=run_next)

    set_status_parser = tasks_subparsers.add_parser(
        "set-status",
        parents=[shared],
        help="Update a task status",
    )
    set_status_parser.add_argument(
        "--id",
        dest="task_id",
        required=True,
        help="Parent task id",
    )
    set_status_parser.add_argument(
        "--status",
        required=True,
        help="New status (pending, in-progress, done, review, cancelled, blocked, deferred)",
    )
    set_status_parser.set_defaults(tasks_handler=run_set_status)

    tags_parser = tasks_subparsers.add_parser(
        "tags",
        parents=[shared],
        help="List task tags with per-tag task counts and the active tag",
    )
    tags_parser.add_argument(
        "--plain-table",
        action="store_true",
        help="Use plain text instead of Rich (plain format only)",
    )
    tags_parser.set_defaults(tasks_handler=run_tags)

    use_tag_parser = tasks_subparsers.add_parser(
        "use-tag",
        parents=[shared],
        help="Switch the active tag context to an existing tag",
    )
    use_tag_parser.add_argument(
        "name",
        help="Tag name to switch to (must already exist)",
    )
    use_tag_parser.set_defaults(tasks_handler=run_use_tag)


def run_tasks_command(args: argparse.Namespace) -> int:
    """Dispatch a parsed ``cyclopsctl tasks`` subcommand."""
    handler = getattr(args, "tasks_handler", None)
    if handler is None:
        _emit_error("missing tasks subcommand")
        return 2
    return int(handler(args))
