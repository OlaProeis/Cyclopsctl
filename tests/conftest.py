"""Shared pytest helpers."""

from __future__ import annotations

from pathlib import Path

import pytest

from cyclopsctl.tasks.store import save_tag_tasks
from cyclopsctl.tasks.types import NextTaskLookup, NextTaskResult

DEFAULT_LOOP_TASK_IDS: tuple[int, ...] = (3, 5, 8, 9, 10, 16, 17, 21, 22)


@pytest.fixture(autouse=True)
def _reset_bridge_process_globals():
    """``cyclopsctl run`` configures process-wide bridge settings; isolate tests."""
    from cyclopsctl import sdk_bridge

    sdk_bridge.configure_bridge_timeout_floor(None)
    sdk_bridge.configure_bridge_memory_cap(None)
    yield
    sdk_bridge.configure_bridge_timeout_floor(None)
    sdk_bridge.configure_bridge_memory_cap(None)


def seed_native_tasks(
    root: Path,
    task_ids: tuple[int, ...] = DEFAULT_LOOP_TASK_IDS,
    *,
    tag: str = "master",
) -> None:
    """Seed native ``.cyclopsctl/tasks/tasks.json`` for loop integration tests."""
    tasks = [
        {
            "id": task_id,
            "title": f"Task {task_id}",
            "status": "pending",
            "dependencies": [],
        }
        for task_id in task_ids
    ]
    path = root / ".cyclopsctl" / "tasks" / "tasks.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    save_tag_tasks(path, tasks, tag=tag, merge=False)


def scripted_next_task(*task_ids: int):
    """Fake ``get_next`` that walks ``task_ids`` and then repeats the last id.

    A successful cycle calls next once for the mismatch check and once to write
    the following handover, so a two-cycle run needs four ids.
    """
    queue = list(task_ids)

    def _next(_root: Path, tag: str | None = None, exclude_task_ids=None):
        _ = tag, exclude_task_ids
        if not queue:
            return NextTaskLookup.empty()
        task_id = queue.pop(0) if len(queue) > 1 else queue[0]
        return NextTaskLookup.from_task(
            NextTaskResult(
                task_id=str(task_id),
                title=f"Task {task_id}",
                status="pending",
                priority="high",
                complexity=8,
                tag="master",
            )
        )

    return _next
