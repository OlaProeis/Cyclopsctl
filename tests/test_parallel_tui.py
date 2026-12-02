"""Split-dashboard header and empty panes."""

from __future__ import annotations

import io

from rich.console import Console

from cyclopsctl.tasks.types import NextTaskResult
from cyclopsctl.tui import (
    RunDashboardState,
    build_task_queue_snapshot,
    render_dashboard,
)


def _task(task_id: int) -> NextTaskResult:
    return NextTaskResult(
        task_id=str(task_id),
        title=f"Task {task_id}",
        status="pending",
        priority="medium",
        complexity=5,
        tag="master",
    )


def _render(state: RunDashboardState, width: int) -> str:
    console = Console(width=width, record=True, file=io.StringIO())
    console.print(render_dashboard(state, console_width=width))
    return console.export_text()


def test_dashboard_without_batch_stays_single_column():
    rendered = _render(RunDashboardState(), 80)
    assert "Cycle 0/0" in rendered
    assert "idle" in rendered
    assert "Waiting for next task…" in rendered


def test_begin_parallel_header_queue_and_panes():
    state = RunDashboardState()
    queue = build_task_queue_snapshot(
        [_task(5), _task(6), _task(7)],
        current_task_id=5,
        completed_ids=[4],
    )
    state.begin_parallel(
        1,
        34,
        0,
        [
            {"id": 5, "title": "Alpha pane", "model": "grok"},
            {"id": 6, "title": "Beta pane", "model": "composer"},
        ],
        queue,
        False,
    )
    rendered = _render(state, 120)
    assert "Cycle 1/34" in rendered
    assert "Tasks 5, 6" in rendered
    assert "Waiting for next task…" not in rendered
    assert "●5" in rendered
    assert "●6" in rendered
    assert "Model" in rendered
    assert "grok" in rendered
    assert "implementing" in rendered
    assert state.parallel_completed_cycles == 0
    assert state.parallel_verification_due is False


def test_width_80_stacks_panes_and_120_shares_a_row():
    state = RunDashboardState()
    state.begin_parallel(
        1,
        34,
        0,
        [
            {"id": 5, "title": "Alpha pane", "model": "grok"},
            {"id": 6, "title": "Beta pane", "model": "composer"},
        ],
        None,
        False,
    )
    stacked = _render(state, 80).splitlines()
    row_5 = next(index for index, line in enumerate(stacked) if "Task 5" in line)
    row_6 = next(index for index, line in enumerate(stacked) if "Task 6" in line)
    assert row_5 < row_6
    assert not any("Task 5" in line and "Task 6" in line for line in stacked)

    shared = _render(state, 120).splitlines()
    assert any("Task 5" in line and "Task 6" in line for line in shared)


def test_long_pane_title_truncates_on_one_line():
    state = RunDashboardState()
    title = "A very long pane title that must not wrap onto a second line in the pane"
    state.begin_parallel(
        1,
        2,
        0,
        [{"id": 5, "title": title, "model": "grok"}],
        None,
        True,
    )
    lines = _render(state, 80).splitlines()
    heading_lines = [line for line in lines if "Task 5" in line]
    assert len(heading_lines) == 1
    assert title not in heading_lines[0]
    assert "…" in heading_lines[0]


def test_end_parallel_returns_to_single_column_defaults():
    state = RunDashboardState()
    state.begin_parallel(
        1,
        34,
        0,
        [{"id": 5, "title": "Alpha", "model": "grok"}],
        build_task_queue_snapshot([_task(5)], current_task_id=5),
        True,
    )
    state.end_parallel()
    rendered = _render(state, 80)
    assert "Cycle 0/0" in rendered
    assert "idle" in rendered
    assert "Waiting for next task…" in rendered
    assert "Tasks 5" not in rendered
    assert state.parallel_active is False
    assert state.parallel_members == []


def test_progress_uses_completed_cycles_not_member_phase():
    state = RunDashboardState()
    state.phase = "complete"
    state.begin_parallel(
        4,
        34,
        2,
        [{"id": 5, "title": "Alpha", "model": "grok"}],
        None,
        False,
    )
    rendered = _render(state, 80)
    assert "6%" in rendered
    assert "12%" not in rendered
