"""Shared task dataclasses used by all task backends."""

from __future__ import annotations

import inspect
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
CLOUD_EXECUTOR = "cloud"


def accepts_exclude_task_ids(fn: Callable[..., object]) -> bool:
    """Return True when ``fn`` can take an ``exclude_task_ids`` keyword.

    Injected ``get_next_task`` callables (tests, custom backends) may predate
    the exclusion feature; callers use this to fall back to the 2-arg form.
    """
    try:
        params = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return True  # builtins / C callables: assume permissive
    if "exclude_task_ids" in params:
        return True
    return any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values())


def call_get_next_task(
    fn: Callable[..., object],
    project_root: Path,
    *,
    tag: str | None,
    exclude_task_ids: set[int] | None,
) -> object:
    """Invoke a ``get_next_task``-style callable, passing exclusions when supported."""
    if exclude_task_ids and accepts_exclude_task_ids(fn):
        return fn(project_root, tag=tag, exclude_task_ids=exclude_task_ids)
    return fn(project_root, tag=tag)


@dataclass(frozen=True)
class NextTaskResult:
    """Parsed parent task from task backend ``next`` output."""

    task_id: str
    title: str
    status: str | None
    priority: str | None
    complexity: int | None
    tag: str | None
    description: str | None = None
    model_tier: str | None = None
    oversized: bool = False

    @property
    def numeric_id(self) -> int:
        """Parent task id as integer (for complexity report lookup)."""
        return int(self.task_id)


@dataclass(frozen=True)
class TaskShowDetail:
    """Full parent task fields from task backend ``show`` output."""

    task_id: str
    title: str
    description: str | None
    details: str | None
    test_strategy: str | None
    priority: str | None
    dependencies: tuple[str, ...]
    status: str | None
    complexity: int | None
    # Heavy checks (VMs, containers, e2e/soak suites) a human runs later.
    # Never executed by the implementation agent.
    manual_verification: str | None = None
    phase: str | None = None
    attempt: int | None = None
    executor: str | None = None
    executor_reason: str | None = None
    needs_repo: bool = False
    result_path: str | None = None
    paths: tuple[str, ...] | None = None
    model_tier: str | None = None
    oversized: bool = False

    @property
    def numeric_id(self) -> int:
        return int(self.task_id)


@dataclass(frozen=True)
class NextTaskLookup:
    """Outcome of task backend ``next`` — task found or empty queue."""

    found: bool
    task: NextTaskResult | None = None
    tag: str | None = None
    # Human-readable explanation when ``found`` is False (why nothing is
    # eligible: all done, blocked deps, excluded ids, ...). ``None`` when found.
    reason: str | None = None
    # Ids of non-done tasks that were skipped because a dependency is not
    # satisfied, so callers can surface "blocked" work.
    blocked_task_ids: tuple[int, ...] = ()

    @classmethod
    def from_task(cls, task: NextTaskResult, *, tag: str | None = None) -> NextTaskLookup:
        return cls(found=True, task=task, tag=tag if tag is not None else task.tag)

    @classmethod
    def empty(
        cls,
        *,
        tag: str | None = None,
        reason: str | None = None,
        blocked_task_ids: tuple[int, ...] = (),
    ) -> NextTaskLookup:
        return cls(
            found=False,
            task=None,
            tag=tag,
            reason=reason,
            blocked_task_ids=blocked_task_ids,
        )
