"""Split-dashboard header, pane phases, and heartbeats."""

from __future__ import annotations

import io
import json
import logging
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from rich.console import Console

from cursor_sdk import ModelSelection

from cyclopsctl.sdk_bridge import make_session_factory
from cyclopsctl.tasks.types import NextTaskResult
from cyclopsctl.tui import (
    RichCycleLogger,
    RunDashboardState,
    build_task_queue_snapshot,
    render_dashboard,
)
from cyclopsctl.logging import CycleLogger


def _task(task_id: int) -> NextTaskResult:
    return NextTaskResult(
        task_id=str(task_id),
        title=f"Task {task_id}",
        status="pending",
        priority="medium",
        complexity=5,
        tag="master",
    )


def _render(state: RunDashboardState, width: int, *, now: float | None = None) -> str:
    console = Console(width=width, record=True, file=io.StringIO())
    console.print(render_dashboard(state, console_width=width, now=now))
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


def _batch(state: RunDashboardState, *, verification_due: bool) -> None:
    state.begin_parallel(
        1,
        34,
        0,
        [
            {"id": 5, "title": "Alpha pane", "model": "grok"},
            {"id": 6, "title": "Beta pane", "model": "composer"},
        ],
        None,
        verification_due,
    )


def test_verifying_pane_shows_log_and_running_step_while_peer_waits():
    state = RunDashboardState()
    _batch(state, verification_due=True)
    state.set_member_phase(5, "waiting to verify", "")
    state.set_member_phase(6, "verifying", "verify-task-6-cycle-1.log")
    rendered = _render(state, 160)
    assert "waiting to verify" in rendered
    assert "verify-task-6-cycle-1.log" in rendered
    running = [line for line in rendered.splitlines() if "Full verification" in line and "●" in line]
    assert running


def test_breach_park_shows_reason_and_path_without_update():
    state = RunDashboardState()
    _batch(state, verification_due=True)
    state.set_member_phase(5, "parked", "breach\nsrc/cyclopsctl/tui.py")
    state.set_member_phase(6, "implementing", "")
    rendered = _render(state, 120)
    assert "breach" in rendered
    assert "src/cyclopsctl/tui.py" in rendered
    assert "✗" in rendered
    # Breach hides Update. The peer is still implementing, so Update is absent.
    assert "Update" not in rendered


def test_verify_failed_conflict_park_and_not_committing():
    state = RunDashboardState()
    state.begin_parallel(
        1,
        2,
        0,
        [{"id": 5, "title": "Alpha", "model": "grok"}],
        None,
        True,
    )
    state.set_member_phase(5, "ready-to-land", "verify-failed")
    failed = _render(state, 80)
    assert "ready-to-land" in failed
    verify_lines = [line for line in failed.splitlines() if "Full verification" in line]
    impl_lines = [line for line in failed.splitlines() if "Implementation" in line]
    assert verify_lines and all("✗" in line for line in verify_lines)
    assert impl_lines and all("✓" in line and "●" not in line for line in impl_lines)

    state.set_member_phase(5, "parked", "conflict\nsrc/cyclopsctl/loop.py")
    conflict = _render(state, 80)
    assert "conflict" in conflict
    assert "✓" in conflict
    assert "○" in conflict
    update_lines = [line for line in conflict.splitlines() if "Update" in line]
    assert update_lines
    assert all("●" not in line for line in update_lines)

    state.set_member_phase(5, "done", "not committing")
    done = _render(state, 80)
    assert "not committing" in done
    assert "✓" in done


def test_heartbeat_only_for_active_pane_phases():
    state = RunDashboardState()
    state.begin_parallel(
        1,
        2,
        0,
        [{"id": 5, "title": "Alpha", "model": "grok"}],
        None,
        True,
    )
    active = {"implementing", "verifying", "verify-fix", "update"}
    quiet = {"waiting to verify", "ready-to-land", "parked", "done"}
    for phase in active | quiet:
        detail = ""
        if phase == "verifying":
            detail = "verify-task-5-cycle-1.log"
        elif phase == "parked":
            detail = "breach\nsrc/cyclopsctl/tui.py"
        state.set_member_phase(5, phase, detail)
        rendered = _render(state, 80, now=time.monotonic() + 60)
        if phase in active:
            assert "still running" in rendered
        else:
            assert "still running" not in rendered


def _pane_section(rendered: str, task_id: int, *, next_task_id: int | None = None) -> str:
    """Slice rendered dashboard text for one stacked pane (narrow console)."""
    start = rendered.index(f"Task {task_id}")
    end = len(rendered)
    if next_task_id is not None:
        end = rendered.index(f"Task {next_task_id}", start + 1)
    return rendered[start:end]


def test_member_activity_stays_in_its_pane():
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
    state.append_member_activity(5, "Read · alpha.py")
    state.append_member_activity(6, "Composing")
    state.append_member_activity(6, " summary text")
    rendered = _render(state, 80)
    pane_5 = _pane_section(rendered, 5, next_task_id=6)
    pane_6 = _pane_section(rendered, 6)
    assert "Read · alpha.py" in pane_5
    assert "Read · alpha.py" not in pane_6
    assert "Composing summary text" in pane_6
    assert "Composing summary text" not in pane_5
    assert state.activity_lines == []


def test_member_plan_and_empty_pane_sections():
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
    state.set_member_plan(
        6,
        [{"id": "beta", "content": "Wire pane plan", "status": "in_progress"}],
        merge=False,
    )
    state.append_member_activity(6, "Shell · pytest")
    rendered = _render(state, 80)
    pane_5 = _pane_section(rendered, 5, next_task_id=6)
    pane_6 = _pane_section(rendered, 6)
    assert "Agent plan" not in pane_5
    assert "Recent activity" not in pane_5
    assert "Wire pane plan" in pane_6
    assert "Agent plan" in pane_6
    assert "Recent activity" in pane_6
    assert "Shell · pytest" in pane_6
    assert "Wire pane plan" not in pane_5
    assert state.agent_plan.items == []


def test_begin_clean_main_single_column_before_split():
    state = RunDashboardState()
    state.begin_clean_main(1, 34, 0, [5, 6])
    rendered = _render(state, 120)
    assert "Cycle 1/34" in rendered
    assert "Tasks 5, 6" in rendered
    assert "clean-main" in rendered
    assert "Clean main checkout" in rendered
    assert "●" in rendered
    assert "Task 5 —" not in rendered
    assert "Resolve next task" not in rendered
    assert "Implementation" not in rendered
    assert "Snapshot handover" not in rendered
    assert "Update phase" not in rendered
    assert "Verify handover" not in rendered
    assert "●5" not in rendered
    assert state.parallel_active is False


def test_begin_parallel_clears_clean_main_activity():
    state = RunDashboardState()
    state.begin_clean_main(1, 34, 0, [5, 6])
    state.append_activity("Shell · git status")
    mid = _render(state, 120)
    assert "git status" in mid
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
    after = _render(state, 120)
    assert "git status" not in after
    assert "●5" in after


def test_clean_main_heartbeat_idle_and_not_when_idle_panel():
    state = RunDashboardState()
    state.begin_clean_main(1, 34, 0, [5, 6])
    rendered_active = _render(state, 80, now=time.monotonic() + 60)
    assert "still running" in rendered_active

    idle = RunDashboardState()
    rendered_idle = _render(idle, 80, now=time.monotonic() + 60)
    assert "still running" not in rendered_idle


def test_plain_logger_note_parallel_phase(caplog):
    logger = CycleLogger()
    with caplog.at_level(logging.WARNING, logger="cyclopsctl.cycle"):
        logger.note_parallel_phase(6, "verifying")
    assert len(caplog.records) == 1
    assert caplog.records[0].message == "parallel pane task=6 phase=verifying"


def test_rich_logger_note_parallel_phase(tmp_path: Path):
    jsonl = tmp_path / "cycles.jsonl"
    state = RunDashboardState()
    state.begin_parallel(
        1,
        34,
        0,
        [{"id": 6, "title": "Beta pane", "model": "composer"}],
        None,
        True,
    )
    logger = RichCycleLogger(state=state, jsonl_path=jsonl, suppress_plain_logs=True)
    logger.note_parallel_phase(6, "verifying", "verify-task-6-cycle-1.log")

    payload = json.loads(jsonl.read_text(encoding="utf-8").strip())
    assert payload["event"] == "warning"
    assert payload["message"] == "parallel pane task=6 phase=verifying"
    pane = state.parallel_panes[6]
    assert pane.phase == "verifying"
    assert pane.log_name == "verify-task-6-cycle-1.log"


def test_make_session_honors_per_session_on_activity():
    default_calls: list[str] = []
    member_calls: list[str] = []
    root = Path(".")
    make_session = make_session_factory(
        project_root=root,
        api_key=None,
        on_activity=default_calls.append,
        on_plan_update=None,
        budget=None,
        stop_requested=None,
    )
    model = ModelSelection(id="composer-2.5")
    member_session = make_session(
        model=model,
        project_root=root,
        on_activity=member_calls.append,
    )
    default_session = make_session(model=model)

    member_session.emit_activity_line("Shell · member")
    assert member_calls == ["Shell · member"]
    assert default_calls == []

    default_session.emit_activity_line("Shell · main")
    assert default_calls == ["Shell · main"]
    assert member_calls == ["Shell · member"]


def test_member_sink_factory_emits_only_in_target_pane(tmp_path: Path) -> None:
    from cyclopsctl.loop import parallel_member_sinks_for_logger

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
    logger = RichCycleLogger(
        state=state,
        jsonl_path=tmp_path / "cycles.jsonl",
        suppress_plain_logs=True,
    )
    sinks = parallel_member_sinks_for_logger(logger)
    on_activity = sinks.activity_for(5)
    on_plan = sinks.plan_for(5)
    assert on_activity is not None
    assert on_plan is not None

    on_activity("Composing")
    on_activity(" pane prose")
    on_plan(
        [{"id": "alpha", "content": "Sink-only plan", "status": "in_progress"}],
        False,
    )

    rendered = _render(state, 80)
    pane_5 = _pane_section(rendered, 5, next_task_id=6)
    pane_6 = _pane_section(rendered, 6)
    assert "Composing pane prose" in pane_5
    assert "Sink-only plan" in pane_5
    assert "Composing pane prose" not in pane_6
    assert "Sink-only plan" not in pane_6
    assert state.activity_lines == []
    assert state.agent_plan.items == []


def test_member_sink_start_agent_reuses_same_callbacks_for_verify_fix(
    tmp_path: Path,
) -> None:
    from cyclopsctl.loop import parallel_member_sinks_for_logger

    state = RunDashboardState()
    state.begin_parallel(
        1,
        34,
        0,
        [{"id": 5, "title": "Alpha pane", "model": "grok"}],
        None,
        False,
    )
    logger = RichCycleLogger(
        state=state,
        jsonl_path=tmp_path / "cycles.jsonl",
        suppress_plain_logs=True,
    )
    member_sinks = parallel_member_sinks_for_logger(logger)
    make_session_calls: list[dict[str, Any]] = []

    class Session:
        agent_id = "agent-5"

        def start_implementation(self, _prompt: str) -> None:
            return None

        def start_verify_fix(self, _prompt: str) -> None:
            return None

        def run_verify_fix(self, _prompt: str) -> None:
            return None

        def cancel_active_run(self) -> None:
            return None

    def make_session(**kwargs: Any) -> Session:
        make_session_calls.append(kwargs)
        return Session()

    def start_agent(task_id: int, worktree: Path):
        routing = SimpleNamespace(model=ModelSelection(id="composer-2.5"))
        session = make_session(
            model=routing.model,
            project_root=worktree,
            on_activity=member_sinks.activity_for(task_id),
            on_plan_update=member_sinks.plan_for(task_id),
        )

        class _Handle:
            def wait(self) -> None:
                session.start_implementation("prompt")

            def cancel(self) -> None:
                session.cancel_active_run()

            def run_verify_fix(self, fix_prompt: str) -> None:
                if session.agent_id is None:
                    session.start_verify_fix(fix_prompt)
                else:
                    session.run_verify_fix(fix_prompt)

        return _Handle()

    handle = start_agent(5, tmp_path / "wt-5")
    handle.wait()
    handle.run_verify_fix("fix")

    assert len(make_session_calls) == 1
    kwargs = make_session_calls[0]
    assert kwargs["on_activity"] is member_sinks.activity_for(5)
    assert kwargs["on_plan_update"] is member_sinks.plan_for(5)


def test_ready_to_land_from_the_start_marks_implementation_done():
    state = RunDashboardState()
    state.begin_parallel(
        1,
        2,
        0,
        [{"id": 5, "title": "Alpha", "model": "grok"}],
        None,
        False,
    )
    state.set_member_phase(5, "ready-to-land", "")
    rendered = _render(state, 80)
    assert "Full verification" not in rendered
    impl = [line for line in rendered.splitlines() if "Implementation" in line]
    assert impl
    assert all("✓" in line and "●" not in line for line in impl)


class _FakeParallelDashboardLog:
    def __init__(self) -> None:
        self.begin_calls: list[tuple[tuple[Any, ...], dict[str, Any]]] = []
        self.clean_main_calls: list[tuple[tuple[Any, ...], dict[str, Any]]] = []
        self.end_count = 0

    def begin_parallel_dashboard(self, *args: Any, **kwargs: Any) -> None:
        self.begin_calls.append((args, kwargs))

    def begin_clean_main_dashboard(self, *args: Any, **kwargs: Any) -> None:
        self.clean_main_calls.append((args, kwargs))

    def end_parallel_dashboard(self) -> None:
        self.end_count += 1

    def log_warning(self, *_args: Any, **_kwargs: Any) -> None:
        return None


def _bracket_members() -> list[dict[str, str | int]]:
    return [
        {"id": 5, "title": "Alpha pane", "model": "grok"},
        {"id": 6, "title": "Beta pane", "model": "composer"},
    ]


def test_parallel_dashboard_brackets_begin_and_end_on_success():
    from cyclopsctl.loop import _parallel_dashboard_brackets_batch

    log = _FakeParallelDashboardLog()
    ran = False

    def run_batch() -> None:
        nonlocal ran
        ran = True

    _parallel_dashboard_brackets_batch(
        log,  # type: ignore[arg-type]
        dry_run=False,
        task_ids=(5, 6),
        cycle_number=1,
        total_cycles=34,
        completed_cycles=0,
        members=_bracket_members(),
        queue_snapshot=None,
        verification_due=False,
        run_batch=run_batch,
    )
    assert ran
    assert len(log.begin_calls) == 1
    args, _kwargs = log.begin_calls[0]
    assert args[0] == 1
    assert args[1] == 34
    assert [member["id"] for member in args[3]] == [5, 6]
    assert log.end_count == 1


def test_parallel_dashboard_brackets_end_after_batch_raises():
    from cyclopsctl.loop import _parallel_dashboard_brackets_batch

    log = _FakeParallelDashboardLog()

    def run_batch() -> None:
        raise RuntimeError("batch failed")

    try:
        _parallel_dashboard_brackets_batch(
            log,  # type: ignore[arg-type]
            dry_run=False,
            task_ids=(5, 6),
            cycle_number=1,
            total_cycles=34,
            completed_cycles=0,
            members=_bracket_members(),
            queue_snapshot=None,
            verification_due=False,
            run_batch=run_batch,
        )
    except RuntimeError:
        pass
    else:
        raise AssertionError("expected RuntimeError")
    assert len(log.begin_calls) == 1
    assert log.end_count == 1


def test_parallel_dashboard_skips_begin_for_dry_run():
    from cyclopsctl.loop import _parallel_dashboard_brackets_batch

    log = _FakeParallelDashboardLog()
    _parallel_dashboard_brackets_batch(
        log,  # type: ignore[arg-type]
        dry_run=True,
        task_ids=(5, 6),
        cycle_number=1,
        total_cycles=34,
        completed_cycles=0,
        members=_bracket_members(),
        queue_snapshot=None,
        verification_due=False,
        run_batch=lambda: None,
    )
    assert log.begin_calls == []
    assert log.end_count == 0


def test_parallel_dashboard_skips_begin_for_one_member_batch():
    from cyclopsctl.loop import _parallel_dashboard_brackets_batch

    log = _FakeParallelDashboardLog()
    _parallel_dashboard_brackets_batch(
        log,  # type: ignore[arg-type]
        dry_run=False,
        task_ids=(9,),
        cycle_number=1,
        total_cycles=34,
        completed_cycles=0,
        members=[{"id": 9, "title": "Solo", "model": "grok"}],
        queue_snapshot=None,
        verification_due=False,
        run_batch=lambda: None,
    )
    assert log.begin_calls == []
    assert log.end_count == 0


def test_clean_main_recover_dashboard_before_implementation(tmp_path: Path) -> None:
    from unittest.mock import patch

    from cyclopsctl.budget import BudgetConfig
    from cyclopsctl.loop import _recover_dirty_main_checkout

    call_order: list[str] = []

    class Session:
        closed = False

        def start_implementation(self, _prompt: str) -> None:
            call_order.append("implementation")

        def close(self) -> None:
            self.closed = True

    log = _FakeParallelDashboardLog()

    def make_session(**_kwargs: Any) -> Session:
        call_order.append("session")
        return Session()

    with patch(
        "cyclopsctl.parallel_schedule.dirty_main_paths",
        return_value=(),
    ):
        _recover_dirty_main_checkout(
            SimpleNamespace(
                project_root=tmp_path,
                cycles=34,
                budget=BudgetConfig(update_timeout_minutes=20),
            ),
            task_ids=(5, 6),
            paths=("src/dirt.py",),
            model_router=SimpleNamespace(
                route=lambda _task_id, min_tier=None: SimpleNamespace(model="composer")
            ),
            make_session=make_session,
            log=log,  # type: ignore[arg-type]
            cycle_number=2,
            completed_cycles=3,
        )

    assert call_order == ["session", "implementation"]
    assert len(log.clean_main_calls) == 1
    args, _kwargs = log.clean_main_calls[0]
    assert args == (2, 34, 3, [5, 6])


def test_clean_main_recover_skips_dashboard_when_session_fails(
    tmp_path: Path,
) -> None:
    from unittest.mock import patch

    from cyclopsctl.budget import BudgetConfig
    from cyclopsctl.loop import _recover_dirty_main_checkout

    log = _FakeParallelDashboardLog()

    def make_session(**_kwargs: Any) -> None:
        raise RuntimeError("no session")

    with patch(
        "cyclopsctl.parallel_schedule.dirty_main_paths",
        return_value=("src/dirt.py",),
    ):
        _recover_dirty_main_checkout(
            SimpleNamespace(
                project_root=tmp_path,
                cycles=34,
                budget=BudgetConfig(update_timeout_minutes=20),
            ),
            task_ids=(5, 6),
            paths=("src/dirt.py",),
            model_router=SimpleNamespace(
                route=lambda _task_id, min_tier=None: SimpleNamespace(model="composer")
            ),
            make_session=make_session,
            log=log,  # type: ignore[arg-type]
            cycle_number=1,
        )

    assert log.clean_main_calls == []


def test_clean_main_recover_then_parallel_begin_once(tmp_path: Path) -> None:
    from unittest.mock import patch

    from cyclopsctl.budget import BudgetConfig
    from cyclopsctl.loop import (
        _parallel_dashboard_brackets_batch,
        _recover_dirty_main_checkout,
    )

    class Session:
        def start_implementation(self, _prompt: str) -> None:
            return None

        def close(self) -> None:
            return None

    log = _FakeParallelDashboardLog()

    with patch(
        "cyclopsctl.parallel_schedule.dirty_main_paths",
        return_value=(),
    ):
        _recover_dirty_main_checkout(
            SimpleNamespace(
                project_root=tmp_path,
                cycles=34,
                budget=BudgetConfig(update_timeout_minutes=20),
            ),
            task_ids=(5, 6),
            paths=("src/dirt.py",),
            model_router=SimpleNamespace(
                route=lambda _task_id, min_tier=None: SimpleNamespace(model="composer")
            ),
            make_session=lambda **_kwargs: Session(),
            log=log,  # type: ignore[arg-type]
            cycle_number=1,
            completed_cycles=0,
        )
        _parallel_dashboard_brackets_batch(
            log,  # type: ignore[arg-type]
            dry_run=False,
            task_ids=(5, 6),
            cycle_number=1,
            total_cycles=34,
            completed_cycles=0,
            members=_bracket_members(),
            queue_snapshot=None,
            verification_due=False,
            run_batch=lambda: None,
        )

    assert len(log.clean_main_calls) == 1
    assert len(log.begin_calls) == 1
    assert log.end_count == 1


class _PhaseTrackingLog:
    def __init__(self) -> None:
        self.phase_calls: list[tuple[int, str, str]] = []

    def note_parallel_phase(self, task_id: int, phase: str, detail: str = "") -> None:
        self.phase_calls.append((task_id, phase, detail))

    def log_warning(self, *_args: Any, **_kwargs: Any) -> None:
        return None

    def begin_parallel_dashboard(self, *args: Any, **kwargs: Any) -> None:
        return None

    def end_parallel_dashboard(self) -> None:
        return None


def test_parallel_batch_on_phase_forwards_detail_unchanged():
    from cyclopsctl.loop import _parallel_batch_on_phase

    log = _PhaseTrackingLog()
    hook = _parallel_batch_on_phase(log, dry_run=False, task_ids=(5, 6))
    assert hook is not None
    hook("5", "implementing", "")
    hook("6", "verifying", "verify-task-6-cycle-1.log")
    hook("5", "update", "")
    assert log.phase_calls == [
        (5, "implementing", ""),
        (6, "verifying", "verify-task-6-cycle-1.log"),
        (5, "update", ""),
    ]


def test_parallel_batch_on_phase_omitted_for_solo_or_dry_run():
    from cyclopsctl.loop import _parallel_batch_on_phase

    log = _PhaseTrackingLog()
    assert _parallel_batch_on_phase(log, dry_run=False, task_ids=(9,)) is None
    assert _parallel_batch_on_phase(log, dry_run=True, task_ids=(5, 6)) is None


def test_run_parallel_worktree_batch_forwards_on_phase_to_scheduler(tmp_path: Path) -> None:
    from unittest.mock import patch

    from cursor_sdk import ModelSelection

    from cyclopsctl.config import build_run_config
    from cyclopsctl.loop import _run_parallel_worktree_batch
    from cyclopsctl.models import COMPOSER_MODEL_ID, ModelCapabilities
    from cyclopsctl.routing import ComplexityReport, ModelRouter
    from cyclopsctl.tui import TaskQueueSnapshot

    captured: dict[str, Any] = {}

    def fake_run_batch(*_args: Any, **kwargs: Any) -> None:
        captured["batch"] = kwargs.get("on_phase")
        hook = captured["batch"]
        assert hook is not None
        hook("5", "implementing", "")
        hook("5", "verifying", "verify-task-5-cycle-2.log")

    def fake_land(*_args: Any, **kwargs: Any) -> None:
        captured["land"] = kwargs.get("on_phase")

    def fake_finish(*_args: Any, **kwargs: Any) -> None:
        captured["finish"] = kwargs.get("on_phase")
        hook = captured["finish"]
        assert hook is not None
        hook("5", "update", "")

    root = tmp_path
    (root / "current-handover-prompt.md").write_text("# Task ID: 5\n", encoding="utf-8")
    (root / "update-handover-prompt.md").write_text("# Update\n", encoding="utf-8")
    (root / ".cyclopsctl" / "reports").mkdir(parents=True)
    (root / ".cyclopsctl" / "reports" / "complexity-report.json").write_text(
        '{"complexityAnalysis": []}',
        encoding="utf-8",
    )
    cfg = build_run_config(
        {
            "project_root": root,
            "cycles": 2,
            "current_handover": root / "current-handover-prompt.md",
            "update_handover": root / "update-handover-prompt.md",
            "tag": "master",
            "dry_run": False,
        },
        {},
    )
    router = ModelRouter(
        default_model=COMPOSER_MODEL_ID,
        complexity_report=ComplexityReport(scores={}),
        capabilities=ModelCapabilities(
            composer=ModelSelection(id=COMPOSER_MODEL_ID),
            composer_standard=ModelSelection(id=COMPOSER_MODEL_ID),
            opus_available=False,
            opus=None,
        ),
    )
    log = _PhaseTrackingLog()
    queue = TaskQueueSnapshot(
        completed_ids=(),
        current_task_id=5,
        pending_ids=(5, 6),
        total_pending=2,
    )

    with (
        patch(
            "cyclopsctl.parallel_schedule.run_parallel_worktree_batch",
            fake_run_batch,
        ),
        patch("cyclopsctl.parallel_schedule.land_ready_worktrees", fake_land),
        patch("cyclopsctl.parallel_schedule.finish_landed_tasks", fake_finish),
        patch(
            "cyclopsctl.loop._parallel_batch_dashboard_members",
            return_value=[{"id": 5}, {"id": 6}],
        ),
    ):
        _run_parallel_worktree_batch(
            cfg,
            task_ids=(5, 6),
            cycle_number=2,
            completed_cycles=0,
            queue_snapshot=queue,
            model_router=router,
            make_session=lambda **_kwargs: None,
            log=log,  # type: ignore[arg-type]
            interrupt=None,
        )

    assert captured["batch"] is not None
    assert captured["land"] is captured["batch"]
    assert captured["finish"] is captured["batch"]
    assert log.phase_calls == [
        (5, "implementing", ""),
        (5, "verifying", "verify-task-5-cycle-2.log"),
        (5, "update", ""),
    ]


def test_run_parallel_worktree_batch_omits_on_phase_for_solo_batch(tmp_path: Path) -> None:
    from unittest.mock import patch

    from cursor_sdk import ModelSelection

    from cyclopsctl.config import build_run_config
    from cyclopsctl.loop import _run_parallel_worktree_batch
    from cyclopsctl.models import COMPOSER_MODEL_ID, ModelCapabilities
    from cyclopsctl.routing import ComplexityReport, ModelRouter
    from cyclopsctl.tui import TaskQueueSnapshot

    seen: list[Any] = []

    def fake_run_batch(*_args: Any, **kwargs: Any) -> None:
        seen.append(kwargs.get("on_phase"))

    root = tmp_path
    (root / "current-handover-prompt.md").write_text("# Task ID: 9\n", encoding="utf-8")
    (root / "update-handover-prompt.md").write_text("# Update\n", encoding="utf-8")
    (root / ".cyclopsctl" / "reports").mkdir(parents=True)
    (root / ".cyclopsctl" / "reports" / "complexity-report.json").write_text(
        '{"complexityAnalysis": []}',
        encoding="utf-8",
    )
    cfg = build_run_config(
        {
            "project_root": root,
            "cycles": 1,
            "current_handover": root / "current-handover-prompt.md",
            "update_handover": root / "update-handover-prompt.md",
            "tag": "master",
            "dry_run": False,
        },
        {},
    )
    router = ModelRouter(
        default_model=COMPOSER_MODEL_ID,
        complexity_report=ComplexityReport(scores={}),
        capabilities=ModelCapabilities(
            composer=ModelSelection(id=COMPOSER_MODEL_ID),
            composer_standard=ModelSelection(id=COMPOSER_MODEL_ID),
            opus_available=False,
            opus=None,
        ),
    )
    log = _PhaseTrackingLog()
    queue = TaskQueueSnapshot(
        completed_ids=(),
        current_task_id=9,
        pending_ids=(9,),
        total_pending=1,
    )

    with (
        patch(
            "cyclopsctl.parallel_schedule.run_parallel_worktree_batch",
            fake_run_batch,
        ),
        patch("cyclopsctl.parallel_schedule.land_ready_worktrees"),
        patch("cyclopsctl.parallel_schedule.finish_landed_tasks"),
        patch(
            "cyclopsctl.loop._parallel_batch_dashboard_members",
            return_value=[{"id": 9, "title": "Solo", "model": "grok"}],
        ),
    ):
        _run_parallel_worktree_batch(
            cfg,
            task_ids=(9,),
            cycle_number=1,
            completed_cycles=0,
            queue_snapshot=queue,
            model_router=router,
            make_session=lambda **_kwargs: None,
            log=log,  # type: ignore[arg-type]
            interrupt=None,
        )

    assert seen == [None]
    assert log.phase_calls == []


def test_cloud_cycle_does_not_begin_parallel_dashboard(tmp_path: Path) -> None:
    from cyclopsctl.config import build_run_config
    from cyclopsctl.loop import CloudCycleContext, run_cloud_cycle
    from cyclopsctl.tasks.store import save_tag_tasks

    from tests.test_cloud_cycle import _Clock, _Run, _sdk

    root = tmp_path / "repo"
    root.mkdir()
    (root / "prompts").mkdir()
    (root / "prompts" / "first.md").write_text("# First\n", encoding="utf-8")
    (root / "current-handover-prompt.md").write_text(
        "# Task ID: 1\n\nWork.\n",
        encoding="utf-8",
    )
    (root / "update-handover-prompt.md").write_text("# Update\n", encoding="utf-8")
    (root / ".cyclopsctl" / "reports").mkdir(parents=True)
    (root / ".cyclopsctl" / "reports" / "complexity-report.json").write_text(
        '{"complexityAnalysis": []}',
        encoding="utf-8",
    )
    save_tag_tasks(
        root / ".cyclopsctl" / "tasks" / "tasks.json",
        [
            {
                "id": 1,
                "title": "Cloud task",
                "status": "pending",
                "dependencies": [],
                "executor": "cloud",
                "executorReason": "remote",
                "needsRepo": False,
            },
        ],
        tag="master",
        merge=False,
    )
    cfg = build_run_config(
        {
            "cycles": 1,
            "project_root": root,
            "first_prompt": root / "prompts" / "first.md",
            "current_handover": root / "current-handover-prompt.md",
            "update_handover": root / "update-handover-prompt.md",
            "tag": "master",
        },
        {"cloud": {"enabled": True, "timeout_seconds": 30, "poll_seconds": 1}},
    )
    class _CloudCycleGuardLog(_FakeParallelDashboardLog):
        def log_cycle_start(self, **_kwargs: Any) -> None:
            return None

        def log_cycle(self, *_args: Any, **_kwargs: Any) -> None:
            return None

        def note_cloud_checks(self, _checks: Any) -> None:
            return None

    log = _CloudCycleGuardLog()
    clock = _Clock(jump=1.0)
    sdk = _sdk([_Run("running"), _Run("finished", "done")])

    run_cloud_cycle(
        CloudCycleContext(
            config=cfg,
            log=log,  # type: ignore[arg-type]
            cycle_number=1,
            cloud_sdk=sdk,
            clock=clock,
            sleep_fn=clock.sleep,
        ),
        NextTaskResult(
            task_id="1",
            title="Cloud task",
            status="pending",
            priority="high",
            complexity=4,
            tag="master",
        ),
    )

    assert log.begin_calls == []
