"""Tests for Rich live cycle dashboard (tui module)."""

from __future__ import annotations

import io
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from rich.console import Console
from rich.text import Text

from cyclopsctl.logging import CycleLogRecord, CycleLogger
from cyclopsctl.tasks.types import NextTaskResult
from cyclopsctl.tui import (
    AgentPlanItem,
    AgentPlanItemStatus,
    AgentPlanState,
    DEFAULT_ACTIVITY_MAX_VISUAL_LINES,
    CLOUD_CYCLE_STEPS,
    OPTIONAL_STEPS,
    RichCycleLogger,
    RunDashboardState,
    StepStatus,
    TaskQueueSnapshot,
    TaskQueueStripState,
    activity_callback_for_logger,
    activity_panel_content_width,
    build_task_queue_snapshot,
    DashboardDisplay,
    HEARTBEAT_IDLE_THRESHOLD_SECONDS,
    HEARTBEAT_REFRESH_PER_SECOND,
    format_activity_for_display,
    format_elapsed_short,
    format_launch_menu_plain,
    format_launch_overview_plain,
    format_queue_strip_line,
    format_suite_step_label,
    managed_cycle_display,
    plan_callback_for_logger,
    render_activity_visual_lines,
    render_agent_plan_section,
    render_dashboard,
    render_heartbeat,
    render_launch_menu,
    render_queue_strip_section,
    use_rich_display,
)


def test_use_rich_display_respects_plain_and_tty():
    with patch.object(sys.stderr, "isatty", return_value=True):
        assert use_rich_display(plain=False) is True
        assert use_rich_display(plain=True) is False
    with patch.object(sys.stderr, "isatty", return_value=False):
        assert use_rich_display(plain=False) is False


def test_managed_cycle_display_plain_yields_standard_logger():
    with managed_cycle_display(plain=True) as logger:
        assert isinstance(logger, CycleLogger)
        assert not isinstance(logger, RichCycleLogger)


def test_managed_cycle_display_non_tty_yields_standard_logger():
    with patch.object(sys.stderr, "isatty", return_value=False):
        with managed_cycle_display(plain=False) as logger:
            assert isinstance(logger, CycleLogger)
            assert not isinstance(logger, RichCycleLogger)


def test_managed_cycle_display_tty_yields_rich_logger():
    mock_live = MagicMock()
    mock_live.__enter__ = MagicMock(return_value=mock_live)
    mock_live.__exit__ = MagicMock(return_value=False)

    with patch.object(sys.stderr, "isatty", return_value=True):
        with patch("cyclopsctl.tui.DashboardDisplay", return_value=mock_live) as live_ctor:
            with managed_cycle_display(plain=False) as logger:
                assert isinstance(logger, RichCycleLogger)
                mock_live.refresh.assert_not_called()
            live_ctor.assert_called_once()
            assert live_ctor.call_args.kwargs["refresh_per_second"] == HEARTBEAT_REFRESH_PER_SECOND
            assert live_ctor.call_args.kwargs["get_renderable"] is not None


def test_managed_cycle_display_interrupt_stops_live_without_leaving_running_steps():
    from cyclopsctl.interrupt import RunInterruptController

    mock_live = MagicMock()
    mock_live.__enter__ = MagicMock(return_value=mock_live)
    mock_live.__exit__ = MagicMock(return_value=False)
    interrupt = RunInterruptController()

    with patch.object(sys.stderr, "isatty", return_value=True):
        with patch("cyclopsctl.tui.DashboardDisplay", return_value=mock_live):
            with managed_cycle_display(plain=False, interrupt=interrupt) as logger:
                logger.log_cycle_start(
                    cycle_number=1,
                    total_cycles=1,
                    next_task_id=1,
                    next_task_title="Task",
                    model_id="composer-2.5",
                    handover_task_id=1,
                )
                interrupt.request_stop()

    mock_live.stop.assert_called_once()
    assert logger.state.phase == "interrupted"  # type: ignore[attr-defined]
    assert logger.state.step_status["implementation"] is StepStatus.PENDING  # type: ignore[attr-defined]


def _recording_console(*, width: int = 80, height: int = 24) -> tuple[io.StringIO, Console]:
    buffer = io.StringIO()
    console = Console(
        file=buffer,
        force_terminal=True,
        width=width,
        height=height,
        color_system="truecolor",
        legacy_windows=False,
        highlight=False,
    )
    return buffer, console


def _clear_buffer(buffer: io.StringIO) -> None:
    buffer.seek(0)
    buffer.truncate(0)


def test_dashboard_display_skips_unchanged_frames_and_rewrites_one_line():
    buffer, console = _recording_console()
    frames = [Text("alpha\nbeta\ngamma")]
    display = DashboardDisplay(
        console=console,
        get_renderable=lambda: frames[0],
        refresh_per_second=0,
        redirect_stdio=False,
    )
    display.start()
    try:
        _clear_buffer(buffer)
        display.refresh()
        assert buffer.getvalue() == ""

        frames[0] = Text("alpha\nBETA\ngamma")
        display.refresh()
        output = buffer.getvalue()
        assert output.count("\x1b[2K") == 1
        assert "\x1b[2;1H" in output
        assert "\x1b[1A" not in output
        assert "BETA" in output
        assert "alpha" not in output
        assert "gamma" not in output

        frames[0] = Text("alpha\nBETA\ngamma\ndelta")
        _clear_buffer(buffer)
        display.refresh()
        grown = buffer.getvalue()
        assert "delta" in grown
        assert "alpha" not in grown
        assert "BETA" not in grown

        frames[0] = Text("alpha\nBETA")
        _clear_buffer(buffer)
        display.refresh()
        shrunk = buffer.getvalue()
        assert "alpha" not in shrunk
        assert "BETA" not in shrunk
        assert "gamma" not in shrunk
        assert shrunk.count("\x1b[2K") == 2
    finally:
        display.stop()


def test_dashboard_display_second_tick_does_not_reprint_the_panel():
    buffer, console = _recording_console(width=120, height=40)
    state = RunDashboardState(cycle_number=1, total_cycles=2, phase="verification")
    state.begin_suite(command="pytest", log_name="verify.log", attempt=0, now=1000.0)
    state.set_step("suite", StepStatus.RUNNING)
    now = {"t": 1000.0}

    def render() -> object:
        return render_dashboard(state, console_width=console.width - 1, now=now["t"])

    display = DashboardDisplay(
        console=console,
        get_renderable=render,
        refresh_per_second=0,
        redirect_stdio=False,
    )
    display.start()
    try:
        _clear_buffer(buffer)
        display.refresh()
        assert buffer.getvalue() == ""

        now["t"] = 1001.0
        display.refresh()
        output = buffer.getvalue()
        assert "running 1s" in output
        assert "Cursor Cyclopsctl" not in output
        assert output.count("\x1b[2K") == 1
    finally:
        display.stop()


def test_dashboard_display_inserts_external_output_without_erasing():
    buffer, console = _recording_console()
    display = DashboardDisplay(
        console=console,
        get_renderable=lambda: Text("alpha\nbeta"),
        refresh_per_second=0,
        redirect_stdio=False,
    )
    display.start()
    try:
        _clear_buffer(buffer)
        display.inject_above("queue needs a cloud agent")
        output = buffer.getvalue()
        assert "\x1b[1L" not in output
        assert "\x1b[1A" not in output
        assert "queue needs a cloud agent" in output
        assert "alpha" not in output
    finally:
        display.stop()


def test_rich_logger_updates_state_on_cycle_start():
    state = RunDashboardState()
    updates: list[None] = []
    logger = RichCycleLogger(state=state, on_update=lambda: updates.append(None))

    logger.log_cycle_start(
        cycle_number=1,
        total_cycles=3,
        next_task_id=42,
        next_task_title="Build dashboard",
        model_id="composer-2.5",
        handover_task_id=42,
    )

    assert state.cycle_number == 1
    assert state.total_cycles == 3
    assert state.next_task_id == 42
    assert state.next_task_title == "Build dashboard"
    assert state.phase == "implementation"
    assert state.step_status["resolve"] is StepStatus.DONE
    assert state.step_status["implementation"] is StepStatus.RUNNING
    assert len(updates) == 1


def test_rich_logger_advances_steps_through_cycle():
    state = RunDashboardState()
    logger = RichCycleLogger(state=state)

    logger.log_cycle_start(
        cycle_number=1,
        total_cycles=1,
        next_task_id=1,
        next_task_title="Task 1",
        model_id="composer-2.5",
        handover_task_id=1,
    )
    logger.log_run_complete(
        cycle_number=1,
        total_cycles=1,
        phase="implementation",
        agent_id="agent-1",
        run_id="run-1",
        status="finished",
    )
    logger.log_handover_snapshot(
        cycle_number=1,
        total_cycles=1,
        label="before",
        path=Path("handover.md"),
        task_id=1,
        content_hash="a" * 64,
        missing=False,
    )
    logger.log_run_complete(
        cycle_number=1,
        total_cycles=1,
        phase="update",
        agent_id="agent-1",
        run_id="run-2",
        status="finished",
    )
    logger.log_handover_snapshot(
        cycle_number=1,
        total_cycles=1,
        label="after",
        path=Path("handover.md"),
        task_id=2,
        content_hash="b" * 64,
        missing=False,
    )
    logger.log_verification_result(
        cycle_number=1,
        total_cycles=1,
        result="passed",
        before_task_id=1,
        after_task_id=2,
        before_hash="a" * 64,
        after_hash="b" * 64,
    )

    assert state.impl_status == "finished"
    assert state.update_status == "finished"
    assert state.verification_result == "passed"
    assert state.phase == "complete"
    # No cyclopsctl-owned verification ran, so its optional step stays hidden/pending.
    # Cloud steps stay pending on a local cycle and are hidden in the panel.
    assert all(
        status is StepStatus.DONE
        for key, status in state.step_status.items()
        if key not in OPTIONAL_STEPS and key not in CLOUD_CYCLE_STEPS
    )
    assert state.step_status["suite"] is StepStatus.PENDING
    assert all(
        state.step_status[key] is StepStatus.PENDING for key in CLOUD_CYCLE_STEPS
    )
    assert not state.suite_seen


def _start_cycle_and_finish_implementation(logger: RichCycleLogger) -> None:
    logger.log_cycle_start(
        cycle_number=2,
        total_cycles=5,
        next_task_id=7,
        next_task_title="Task 7",
        model_id="composer-2.5",
        handover_task_id=7,
    )
    logger.log_run_complete(
        cycle_number=2,
        total_cycles=5,
        phase="implementation",
        agent_id="agent-1",
        run_id="run-1",
        status="finished",
    )


def test_rich_logger_shows_running_suite_with_elapsed_and_log_name():
    """A long ``cargo test`` owned by cyclopsctl must never look like a hang."""
    clock = [1000.0]
    state = RunDashboardState()
    logger = RichCycleLogger(state=state, _monotonic=lambda: clock[0])
    _start_cycle_and_finish_implementation(logger)
    assert state.step_status["snapshot"] is StepStatus.RUNNING

    logger.log_suite_start(
        cycle_number=2,
        command="cargo test",
        attempt=0,
        log_path=Path(".cyclopsctl/logs/verify-cycle-2.log"),
        timeout_minutes=30,
    )
    assert state.phase == "verification"
    assert state.suite_seen
    assert state.step_status["suite"] is StepStatus.RUNNING
    # Verification runs before the snapshot; the early "snapshot next" guess is undone.
    assert state.step_status["snapshot"] is StepStatus.PENDING
    assert render_heartbeat(state, now=clock[0] + 600) is None

    clock[0] += 275.0
    rendered = _render_to_text(state, now=clock[0])
    assert "Full verification (cyclopsctl) · running 4m 35s · verify-cycle-2.log" in rendered
    assert "cargo test" in rendered

    logger.log_suite_result(
        cycle_number=2,
        attempt=0,
        passed=True,
        detail="passed (exit 0)",
        log_path=Path(".cyclopsctl/logs/verify-cycle-2.log"),
        elapsed_seconds=275.0,
    )
    assert state.step_status["suite"] is StepStatus.DONE
    assert state.step_status["snapshot"] is StepStatus.RUNNING
    assert state.phase == "snapshot"
    rendered = _render_to_text(state, now=clock[0])
    assert "Full verification (cyclopsctl) · passed (exit 0) · verify-cycle-2.log" in rendered


def test_rich_logger_suite_failure_then_fix_and_rerun():
    state = RunDashboardState()
    logger = RichCycleLogger(state=state, _monotonic=lambda: 50.0)
    _start_cycle_and_finish_implementation(logger)
    log_path = Path("verify-cycle-2.log")
    logger.log_suite_start(
        cycle_number=2, command="cargo test", attempt=0, log_path=log_path, timeout_minutes=30
    )
    logger.log_suite_result(
        cycle_number=2,
        attempt=0,
        passed=False,
        detail="failed (exit 101)",
        log_path=log_path,
        expect_fix=True,
    )
    # Still "running" from the step's point of view: a fix follow-up comes next.
    assert state.step_status["suite"] is StepStatus.RUNNING
    assert state.phase == "verify-fix"
    assert "failed (exit 101)" in _render_to_text(state, now=50.0)

    logger.log_run_complete(
        cycle_number=2,
        total_cycles=5,
        phase="verify-fix",
        agent_id="agent-1",
        run_id="run-fix",
        status="finished",
    )
    assert state.phase == "verification"
    logger.log_suite_start(
        cycle_number=2,
        command="cargo test",
        attempt=1,
        log_path=Path("verify-cycle-2-fix1.log"),
        timeout_minutes=30,
        run_kind="fix",
    )
    rendered = _render_to_text(state, now=50.0)
    assert "fix #1 re-run" in rendered
    assert "verify-cycle-2-fix1.log" in rendered

    # Red after the last fix attempt with on_failure = "continue": the update
    # phase starts and the suite step is closed out instead of spinning forever.
    logger.log_suite_result(
        cycle_number=2, attempt=1, passed=False, detail="failed (exit 101)", log_path=log_path
    )
    logger.log_handover_snapshot(
        cycle_number=2,
        total_cycles=5,
        label="before",
        path=Path("handover.md"),
        task_id=7,
        content_hash="a" * 64,
        missing=False,
    )
    assert state.step_status["suite"] is StepStatus.DONE
    assert state.step_status["update"] is StepStatus.RUNNING


def test_suite_step_hidden_until_verification_starts():
    state = RunDashboardState()
    logger = RichCycleLogger(state=state)
    _start_cycle_and_finish_implementation(logger)
    assert "Full verification (cyclopsctl)" not in _render_to_text(state, now=0.0)
    # The next cycle starts clean even if the previous one ran the suite.
    logger.log_suite_start(
        cycle_number=2, command="cargo test", attempt=0, log_path=Path("v.log"), timeout_minutes=5
    )
    assert state.suite_seen
    logger.log_cycle_start(
        cycle_number=3,
        total_cycles=5,
        next_task_id=8,
        next_task_title="Task 8",
        model_id="composer-2.5",
        handover_task_id=8,
    )
    assert not state.suite_seen
    assert state.step_status["suite"] is StepStatus.PENDING


def test_format_suite_step_label_run_kinds():
    state = RunDashboardState()
    assert format_suite_step_label(state, now=0.0) == "Full verification (cyclopsctl)"
    state.suite_run_kind = "flake"
    assert format_suite_step_label(state, now=0.0) == (
        "Full verification (cyclopsctl) · flake re-run"
    )
    state.suite_run_kind = "fix"
    state.suite_attempt = 2
    assert format_suite_step_label(state, now=0.0) == (
        "Full verification (cyclopsctl) · fix #2 re-run"
    )


def test_rich_logger_suite_failure_without_expect_fix_stays_on_verification():
    state = RunDashboardState()
    logger = RichCycleLogger(state=state, _monotonic=lambda: 1.0)
    _start_cycle_and_finish_implementation(logger)
    log_path = Path("verify.log")
    logger.log_suite_start(
        cycle_number=2,
        command="python -m pytest",
        attempt=0,
        log_path=log_path,
        timeout_minutes=30,
    )
    logger.log_suite_result(
        cycle_number=2,
        attempt=0,
        passed=False,
        detail="failed (exit 1)",
        log_path=log_path,
        run_kind="initial",
        expect_fix=False,
    )
    assert state.phase == "verification"
    assert state.step_status["suite"] is StepStatus.RUNNING


def test_begin_maintenance_dashboard_renders_single_column_view():
    state = RunDashboardState()
    logger = RichCycleLogger(state=state, _monotonic=lambda: 0.0)
    logger.begin_maintenance_dashboard(3, 10, 2, "persistent_red_suite")
    rendered = _render_to_text(state, now=0.0)
    assert "Cycle 3/10" in rendered
    assert "Run-health maintenance" in rendered
    assert "persistent_red_suite" in rendered
    assert "maintenance" in rendered
    assert "Run-health maintenance agent" in rendered
    assert "Resolve next task" not in rendered
    assert "Implementation" not in rendered


def test_begin_context_review_dashboard_renders_single_column_view_and_heartbeat():
    now = [100.0]
    state = RunDashboardState()
    logger = RichCycleLogger(state=state, _monotonic=lambda: now[0])
    logger.begin_context_review_dashboard(
        10,
        10,
        10,
        "2 finding(s): over-budget, index",
        model_id="composer-2.5",
    )
    logger.set_context_review_agent("agent-review-123")
    logger.append_activity("edit · ai-context/topics/upgrade.md")
    rendered = _render_to_text(state, now=100.0)
    assert "Cycle 10/10" in rendered
    assert "Context review" in rendered
    assert "End-of-run context review" in rendered
    assert "2 finding(s): over-budget, index" in rendered
    assert "composer-2.5" in rendered
    assert "agent-review-123" in rendered
    assert "context-review" in rendered
    assert "End-of-run context review agent" in rendered
    assert "edit · ai-context/topics/upgrade.md" in rendered
    assert "Resolve next task" not in rendered
    assert "Implementation" not in rendered

    # Heartbeat activates once the context review agent goes quiet past the idle threshold.
    assert render_heartbeat(state, now=125.0) is not None

    logger.end_context_review_dashboard(ok=True)
    assert render_heartbeat(state, now=140.0) is None
    assert state.context_review_step_status is StepStatus.DONE

    logger.end_context_review_dashboard(ok=False)
    assert state.context_review_step_status is StepStatus.FAILED


def test_plain_logger_emits_suite_events_to_jsonl(tmp_path: Path):
    jsonl = tmp_path / "cycles.jsonl"
    logger = CycleLogger(jsonl_path=jsonl)
    logger.log_suite_start(
        cycle_number=2,
        command="cargo test",
        attempt=0,
        log_path=tmp_path / "verify-cycle-2.log",
        timeout_minutes=30,
    )
    logger.log_suite_result(
        cycle_number=2,
        attempt=0,
        passed=False,
        detail="timed out after 1800s",
        log_path=tmp_path / "verify-cycle-2.log",
        elapsed_seconds=1800.0,
    )
    events = [json.loads(line) for line in jsonl.read_text(encoding="utf-8").splitlines()]
    assert [event["event"] for event in events] == ["suite_start", "suite_result"]
    assert events[0]["command"] == "cargo test"
    assert events[0]["timeout_minutes"] == 30
    assert events[1]["passed"] is False
    assert events[1]["elapsed_seconds"] == 1800.0
    assert events[1]["log_path"].endswith("verify-cycle-2.log")
    assert events[0]["run_kind"] == "initial"
    assert events[1]["run_kind"] == "initial"


def test_plain_logger_suite_run_kind_in_jsonl(tmp_path: Path):
    jsonl = tmp_path / "cycles.jsonl"
    logger = CycleLogger(jsonl_path=jsonl)
    logger.log_suite_start(
        cycle_number=1,
        command="pytest",
        attempt=0,
        log_path=tmp_path / "v.log",
        timeout_minutes=5,
        run_kind="flake",
    )
    logger.log_suite_result(
        cycle_number=1,
        attempt=0,
        passed=True,
        detail="passed",
        log_path=tmp_path / "v.log",
        run_kind="flake",
    )
    events = [json.loads(line) for line in jsonl.read_text(encoding="utf-8").splitlines()]
    assert events[0]["run_kind"] == "flake"
    assert events[1]["run_kind"] == "flake"


def _render_to_text(state: RunDashboardState, *, now: float) -> str:
    console = Console(width=140, record=True, file=io.StringIO())
    console.print(render_dashboard(state, now=now))
    return console.export_text()


def test_rich_logger_suppresses_plain_logs_but_keeps_jsonl(tmp_path: Path, caplog):
    import logging

    jsonl_path = tmp_path / "cycles.jsonl"
    logger = RichCycleLogger(jsonl_path=jsonl_path, suppress_plain_logs=True)

    with caplog.at_level(logging.INFO, logger="cyclopsctl.cycle"):
        logger.log_cycle_start(
            cycle_number=1,
            total_cycles=1,
            next_task_id=1,
            next_task_title="Task 1",
            model_id="composer-2.5",
            handover_task_id=1,
        )

    assert caplog.text == ""
    payload = json.loads(jsonl_path.read_text(encoding="utf-8").strip())
    assert payload["event"] == "cycle_start"
    assert payload["next_task_id"] == 1


def test_render_dashboard_produces_panel():
    state = RunDashboardState(
        cycle_number=2,
        total_cycles=5,
        next_task_id=3,
        next_task_title="Wire CLI",
        model_id="composer-2.5",
        phase="implementation",
    )
    state.set_step("resolve", StepStatus.DONE)
    state.set_step("implementation", StepStatus.RUNNING)

    rendered = render_dashboard(state)
    assert rendered is not None


def test_dashboard_model_row_uses_display_name_from_log_cycle_start() -> None:
    logger = RichCycleLogger(suppress_plain_logs=True)
    logger.log_cycle_start(
        cycle_number=1,
        total_cycles=1,
        next_task_id=8,
        next_task_title="Display model",
        model_id="composer-2.5-fast",
        handover_task_id=8,
    )
    console = Console(record=True, width=120)
    console.print(render_dashboard(logger.state, console_width=120))
    text = console.export_text()
    assert "composer-2.5-fast" in text


def test_render_dashboard_shows_complexity_warning():
    from rich.console import Console

    state = RunDashboardState(
        cycle_number=1,
        total_cycles=1,
        complexity_warning=(
            "Complexity report is missing; unscored tasks route to Composer"
        ),
    )
    console = Console(record=True, width=100)
    console.print(render_dashboard(state))
    assert "Complexity report is missing" in console.export_text()


@pytest.mark.parametrize(
    ("seconds", "expected"),
    [
        (0, "0s"),
        (45, "45s"),
        (59, "59s"),
        (60, "1m"),
        (90, "1m 30s"),
        (3600, "1h"),
        (3660, "1h 1m"),
        (-5, "0s"),
    ],
)
def test_format_elapsed_short(seconds, expected):
    assert format_elapsed_short(seconds) == expected


def test_render_heartbeat_none_outside_active_phase():
    state = RunDashboardState(phase="verify", last_activity_monotonic=0.0)
    assert render_heartbeat(state, now=1000.0) is None


def test_render_heartbeat_none_when_recently_active():
    state = RunDashboardState(phase="implementation", last_activity_monotonic=100.0)
    now = 100.0 + HEARTBEAT_IDLE_THRESHOLD_SECONDS - 1
    assert render_heartbeat(state, now=now) is None


def test_render_heartbeat_shows_idle_and_elapsed():
    state = RunDashboardState(
        phase="implementation",
        last_activity_monotonic=100.0,
        phase_started_monotonic=40.0,
    )
    heartbeat = render_heartbeat(state, now=130.0)
    assert heartbeat is not None
    text = heartbeat.plain
    assert "still running" in text
    assert "30s" in text
    assert "1m 30s elapsed" in text


def test_render_dashboard_includes_heartbeat_when_idle():
    from rich.console import Console

    state = RunDashboardState(
        phase="implementation",
        last_activity_monotonic=0.0,
        phase_started_monotonic=0.0,
    )
    console = Console(width=120, record=True)
    console.print(render_dashboard(state, console_width=120, now=120.0))
    rendered_text = console.export_text()
    assert "still running" in rendered_text


def test_rich_logger_tracks_activity_timestamps():
    clock = iter([10.0, 11.0, 12.0, 13.0, 14.0, 15.0])
    logger = RichCycleLogger(_monotonic=lambda: next(clock))
    logger.log_cycle_start(
        cycle_number=1,
        total_cycles=1,
        next_task_id=1,
        next_task_title="t",
        model_id="m",
        handover_task_id=None,
    )
    assert logger.state.phase_started_monotonic == 10.0
    assert logger.state.last_activity_monotonic == 10.0
    logger.append_activity("shell · pytest")
    assert logger.state.last_activity_monotonic == 11.0


def test_render_agent_plan_section_hidden_when_empty():
    assert render_agent_plan_section(AgentPlanState()) is None


def test_render_agent_plan_section_shows_status_icons():
    from rich.console import Console

    plan = AgentPlanState()
    plan.items = [
        AgentPlanItem(id="1", content="Done step", status=AgentPlanItemStatus.COMPLETED),
        AgentPlanItem(id="2", content="Active step", status=AgentPlanItemStatus.IN_PROGRESS),
        AgentPlanItem(id="3", content="Pending step", status=AgentPlanItemStatus.PENDING),
        AgentPlanItem(id="4", content="Cancelled step", status=AgentPlanItemStatus.CANCELLED),
    ]
    console = Console(width=120, record=True)
    console.print(render_agent_plan_section(plan))
    rendered_text = console.export_text()

    assert "Agent plan" in rendered_text
    assert "Done step" in rendered_text
    assert "Active step" in rendered_text
    assert "Pending step" in rendered_text
    assert "Cancelled step" in rendered_text


def test_render_dashboard_includes_agent_plan_above_recent_activity():
    from rich.console import Console

    state = RunDashboardState(
        cycle_number=1,
        total_cycles=1,
        next_task_id=1,
        next_task_title="Stream activity",
        model_id="composer-2.5",
        phase="implementation",
    )
    state.agent_plan.items = [
        AgentPlanItem(id="1", content="Explore codebase", status=AgentPlanItemStatus.IN_PROGRESS),
        AgentPlanItem(id="2", content="Run pytest", status=AgentPlanItemStatus.PENDING),
    ]
    state.append_activity("Read · runner.py")

    console = Console(width=120, record=True)
    console.print(render_dashboard(state, console_width=120))
    rendered_text = console.export_text()

    assert "Agent plan" in rendered_text
    assert "Explore codebase" in rendered_text
    assert "Recent activity" in rendered_text
    assert rendered_text.index("Agent plan") < rendered_text.index("Recent activity")


def test_render_dashboard_hides_agent_plan_when_empty():
    from rich.console import Console

    state = RunDashboardState(
        cycle_number=1,
        total_cycles=1,
        next_task_id=1,
        next_task_title="No plan",
        model_id="composer-2.5",
        phase="implementation",
    )
    state.append_activity("Read · runner.py")

    console = Console(width=120, record=True)
    console.print(render_dashboard(state, console_width=120))
    rendered_text = console.export_text()

    assert "Agent plan" not in rendered_text
    assert "Recent activity" in rendered_text


def test_render_agent_plan_section_caps_visible_items():
    from rich.console import Console

    plan = AgentPlanState()
    plan.items = [
        AgentPlanItem(id=str(index), content=f"Task {index}", status=AgentPlanItemStatus.PENDING)
        for index in range(14)
    ]
    console = Console(width=120, record=True)
    console.print(render_agent_plan_section(plan, max_visible=12))
    rendered_text = console.export_text()

    assert "Task 0" in rendered_text
    assert "Task 11" in rendered_text
    assert "Task 12" not in rendered_text
    assert "+2 more" in rendered_text


def test_agent_plan_persists_through_update_phase():
    state = RunDashboardState()
    logger = RichCycleLogger(state=state)
    logger.log_cycle_start(
        cycle_number=1,
        total_cycles=1,
        next_task_id=1,
        next_task_title="Task 1",
        model_id="composer-2.5",
        handover_task_id=1,
    )
    logger.apply_plan_update(
        [{"id": "1", "content": "Implement", "status": "in_progress"}],
        False,
    )
    logger.log_run_complete(
        cycle_number=1,
        total_cycles=1,
        phase="implementation",
        agent_id="agent-1",
        run_id="run-1",
        status="finished",
    )
    logger.log_handover_snapshot(
        cycle_number=1,
        total_cycles=1,
        label="before",
        path=Path("handover.md"),
        task_id=1,
        content_hash="a" * 64,
        missing=False,
    )
    logger.apply_plan_update(
        [{"id": "1", "content": "Implement", "status": "completed"}],
        True,
    )

    assert len(state.agent_plan.items) == 1
    assert state.agent_plan.items[0].status is AgentPlanItemStatus.COMPLETED


def test_plan_callback_for_logger_returns_rich_sink():
    assert plan_callback_for_logger(RichCycleLogger()) is not None
    assert plan_callback_for_logger(CycleLogger()) is None


def test_render_dashboard_includes_recent_activity():
    from rich.console import Console

    state = RunDashboardState(
        cycle_number=1,
        total_cycles=1,
        next_task_id=1,
        next_task_title="Stream activity",
        model_id="composer-2.5",
        phase="implementation",
    )
    state.append_activity("Read · runner.py")
    state.append_activity("Write · tui.py · dashboard update")

    console = Console(width=120, record=True)
    console.print(render_dashboard(state, console_width=120))
    rendered_text = console.export_text()

    assert "Recent activity" in rendered_text
    assert "Read · runner.py" in rendered_text
    assert "Write · tui.py" in rendered_text


def test_render_dashboard_wraps_long_prose_within_terminal_width():
    prose = " ".join(["word"] * 80)
    wrapped = format_activity_for_display(
        prose,
        width=activity_panel_content_width(120),
    )
    visual_lines = wrapped.splitlines()

    assert len(visual_lines) <= 4
    assert all(len(line) <= activity_panel_content_width(120) for line in visual_lines)


def test_render_activity_visual_lines_keeps_fixed_height():
    width = activity_panel_content_width(120)
    prose = " ".join(["word"] * 80)
    visual_lines = render_activity_visual_lines([prose], width=width)

    assert len(visual_lines) == DEFAULT_ACTIVITY_MAX_VISUAL_LINES
    assert all(len(line) <= width for line in visual_lines if line)


def test_render_activity_visual_lines_preserves_tool_lines():
    width = activity_panel_content_width(120)
    tool_line = "Read · runner.py · open file"
    visual_lines = render_activity_visual_lines([tool_line], width=width)

    assert tool_line in visual_lines


def test_rich_logger_clears_activity_on_cycle_start():
    state = RunDashboardState()
    logger = RichCycleLogger(state=state)
    state.append_activity("stale line")

    logger.log_cycle_start(
        cycle_number=1,
        total_cycles=1,
        next_task_id=1,
        next_task_title="Fresh cycle",
        model_id="composer-2.5",
        handover_task_id=1,
    )

    assert state.activity_lines == []


def test_managed_cycle_display_plain_has_no_activity_callback():
    with managed_cycle_display(plain=True) as logger:
        assert activity_callback_for_logger(logger) is None


def test_render_launch_menu_lists_actions():
    rendered = render_launch_menu()
    assert rendered is not None
    plain = format_launch_menu_plain()
    assert "Run cyclopsctl cycles" in plain
    assert "Bootstrap from PRD" in plain
    assert "Run doctor diagnostics" in plain
    assert "Inspect available models" in plain


def test_format_launch_overview_includes_profile_and_routing():
    status = type(
        "S",
        (),
        {
            "config": type("C", (), {"project_root": Path("/tmp/project")})(),
            "handover_task_id": 14,
            "next_task": None,
            "pending_count": 2,
            "suggested_cycles": 2,
            "resume_available": True,
            "profile_names": ("daytime-fast", "overnight-quality"),
            "default_composer_tier": "fast",
            "default_grok_tier": "standard",
            "default_fable_enabled": False,
            "next_task_error": None,
            "checks": [],
        },
    )()
    plain = format_launch_overview_plain(status)
    assert "Profiles: daytime-fast, overnight-quality" in plain
    assert "Composer tier: fast" in plain
    assert "Grok tier: standard" in plain
    assert "Fable enabled: no" in plain


def test_log_cycle_record_still_emits_jsonl(tmp_path: Path):
    jsonl_path = tmp_path / "cycles.jsonl"
    logger = RichCycleLogger(jsonl_path=jsonl_path)
    started = datetime(2026, 6, 5, 10, 0, 0, tzinfo=timezone.utc)
    completed = datetime(2026, 6, 5, 10, 5, 0, tzinfo=timezone.utc)
    record = CycleLogRecord(
        cycle_number=1,
        total_cycles=1,
        next_task_id=1,
        next_task_title="Task 1",
        model_id="composer-2.5",
        agent_id="agent-1",
        impl_run_id="run-1",
        impl_status="finished",
        update_run_id="run-2",
        update_status="finished",
        handover_before_task_id=1,
        handover_after_task_id=2,
        handover_before_hash="a" * 64,
        handover_after_hash="b" * 64,
        verification_result="passed",
        started_at=started,
        completed_at=completed,
    )

    logger.log_cycle(record)

    lines = jsonl_path.read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 1
    assert json.loads(lines[0])["event"] == "cycle_complete"


def _task(task_id: int) -> NextTaskResult:
    return NextTaskResult(
        task_id=str(task_id),
        title=f"Task {task_id}",
        status="pending",
        priority="medium",
        complexity=5,
        tag="master",
    )


def test_build_task_queue_snapshot_from_pending_tasks():
    pending = [_task(6), _task(7), _task(8)]
    snapshot = build_task_queue_snapshot(
        pending,
        current_task_id=6,
        completed_ids=[4, 5],
        upcoming_cap=2,
    )
    assert snapshot.completed_ids == (4, 5)
    assert snapshot.current_task_id == 6
    assert snapshot.pending_ids == (6, 7, 8)
    assert snapshot.total_pending == 3
    assert snapshot.upcoming_cap == 2


def test_format_queue_strip_line_matches_expected_layout():
    strip = TaskQueueStripState()
    strip.apply_snapshot(
        build_task_queue_snapshot(
            [_task(index) for index in range(6, 18)],
            current_task_id=6,
            completed_ids=[4, 5],
            upcoming_cap=3,
        )
    )
    assert (
        format_queue_strip_line(strip)
        == "Queue: [✓4] [✓5] [●6] [7] [8] [9] … (12 pending)"
    )


def test_format_queue_strip_line_respects_upcoming_cap():
    strip = TaskQueueStripState()
    strip.apply_snapshot(
        build_task_queue_snapshot(
            [_task(1), _task(2), _task(3), _task(4), _task(5)],
            current_task_id=1,
            upcoming_cap=2,
        )
    )
    assert format_queue_strip_line(strip) == "Queue: [●1] [2] [3] … (5 pending)"


def test_task_queue_strip_mark_completed_advances_display():
    strip = TaskQueueStripState()
    strip.apply_snapshot(
        build_task_queue_snapshot([_task(6), _task(7), _task(8)], current_task_id=6)
    )
    strip.mark_task_completed(6)
    assert strip.completed_ids == [6]
    assert strip.current_task_id is None
    assert strip.pending_ids == [7, 8]
    assert strip.total_pending == 2
    assert format_queue_strip_line(strip) == "Queue: [✓6] [7] [8] (2 pending)"


def test_rich_logger_applies_queue_snapshot_at_cycle_start():
    state = RunDashboardState()
    logger = RichCycleLogger(state=state)
    snapshot = build_task_queue_snapshot([_task(6), _task(7)], current_task_id=6)

    logger.log_cycle_start(
        cycle_number=1,
        total_cycles=2,
        next_task_id=6,
        next_task_title="Queue strip",
        model_id="composer-2.5",
        handover_task_id=6,
        queue_snapshot=snapshot,
    )

    assert state.queue_strip.current_task_id == 6
    assert state.queue_strip.pending_ids == [6, 7]
    assert format_queue_strip_line(state.queue_strip) == "Queue: [●6] [7] (2 pending)"


def test_rich_logger_marks_queue_strip_complete_on_verify():
    state = RunDashboardState()
    logger = RichCycleLogger(state=state)
    snapshot = build_task_queue_snapshot([_task(6), _task(7)], current_task_id=6)
    logger.log_cycle_start(
        cycle_number=1,
        total_cycles=1,
        next_task_id=6,
        next_task_title="Queue strip",
        model_id="composer-2.5",
        handover_task_id=6,
        queue_snapshot=snapshot,
    )

    logger.log_verification_result(
        cycle_number=1,
        total_cycles=1,
        result="passed",
        before_task_id=6,
        after_task_id=7,
        before_hash="a" * 64,
        after_hash="b" * 64,
    )

    assert state.queue_strip.completed_ids == [6]
    assert state.queue_strip.current_task_id is None
    assert format_queue_strip_line(state.queue_strip) == "Queue: [✓6] [7] (1 pending)"


def test_render_dashboard_includes_queue_strip():
    from rich.console import Console

    state = RunDashboardState(
        cycle_number=1,
        total_cycles=3,
        next_task_id=6,
        next_task_title="Queue strip",
        model_id="composer-2.5",
        phase="implementation",
    )
    state.queue_strip.apply_snapshot(
        build_task_queue_snapshot([_task(6), _task(7), _task(8)], current_task_id=6)
    )

    console = Console(width=120, record=True)
    console.print(render_dashboard(state, console_width=120))
    rendered_text = console.export_text()

    assert "Queue:" in rendered_text
    assert "(3 pending)" in rendered_text
    assert "7" in rendered_text
    assert "8" in rendered_text


def test_render_queue_strip_section_highlights_current_task():
    from rich.console import Console

    strip = TaskQueueStripState()
    strip.apply_snapshot(
        build_task_queue_snapshot([_task(6), _task(7)], current_task_id=6)
    )
    console = Console(width=80, record=True)
    console.print(render_queue_strip_section(strip))
    rendered_text = console.export_text()

    assert "Queue:" in rendered_text
    assert "6" in rendered_text
    assert "7" in rendered_text


def test_plain_cycle_logger_emits_queue_summary_line(caplog):
    import logging

    from cyclopsctl.logging import CycleLogger

    logger = CycleLogger()
    snapshot = TaskQueueSnapshot(
        completed_ids=(4, 5),
        current_task_id=6,
        pending_ids=tuple(range(6, 18)),
        total_pending=12,
        upcoming_cap=3,
    )

    with caplog.at_level(logging.INFO, logger="cyclopsctl.cycle"):
        logger.log_cycle_start(
            cycle_number=1,
            total_cycles=3,
            next_task_id=6,
            next_task_title="Queue strip",
            model_id="composer-2.5",
            handover_task_id=6,
            queue_snapshot=snapshot,
        )

    assert "Queue: [✓4] [✓5] [●6] [7] [8] [9] … (12 pending)" in caplog.text


def test_cloud_cycle_rich_logger_records_activity_and_phase(tmp_path: Path) -> None:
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
    state = RunDashboardState()
    logger = RichCycleLogger(state=state)
    clock = _Clock(jump=1.0)
    sdk = _sdk([_Run("running"), _Run("finished", "done")])

    run_cloud_cycle(
        CloudCycleContext(
            config=cfg,
            log=logger,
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

    assert state.model_id == "cloud"
    assert state.phase == "complete"
    joined = "\n".join(state.activity_lines)
    assert "started" in joined
    assert "running" in joined
    assert "finished" in joined
    assert state.run_id == "run-1"


def test_cloud_cycle_dashboard_names_the_missing_switch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from cyclopsctl.cloud_executor import PreconditionCheck
    from cyclopsctl.config import build_run_config
    from cyclopsctl.loop import CloudCycleContext, run_cloud_cycle
    from cyclopsctl.tasks.store import save_tag_tasks

    def fake_list(_task, _cloud_config, _project_root, **_kwargs):
        return [
            PreconditionCheck(
                name="[cloud] enabled",
                ok=False,
                detail="cloud executor is not enabled",
                advice="set [cloud] enabled = true in cyclopsctl.toml",
            ),
            PreconditionCheck(name="origin remote", ok=True),
            PreconditionCheck(name="working tree", ok=True),
            PreconditionCheck(name="HEAD on origin", ok=True),
        ]

    monkeypatch.setattr(
        "cyclopsctl.cloud_executor.list_precondition_checks",
        fake_list,
    )

    root = tmp_path / "repo"
    root.mkdir()
    (root / "prompts").mkdir()
    (root / "prompts" / "first.md").write_text("# First\n", encoding="utf-8")
    (root / "current-handover-prompt.md").write_text(
        "# Task ID: 3\n\nWalk through.\n",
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
                "id": 3,
                "title": "Walk through greeting and empty-name behavior in Firefox",
                "status": "pending",
                "dependencies": [],
                "executor": "cloud",
                "executorReason": "browser",
                "needsRepo": True,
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
        {"cloud": {"enabled": False}},
    )
    state = RunDashboardState()
    logger = RichCycleLogger(state=state)
    run_cloud_cycle(
        CloudCycleContext(config=cfg, log=logger, cycle_number=1),
        NextTaskResult(
            task_id="3",
            title="Walk through greeting and empty-name behavior in Firefox",
            status="pending",
            priority="high",
            complexity=2,
            tag="master",
        ),
    )

    console = Console(width=160, record=True)
    console.print(render_dashboard(state, console_width=160))
    rendered = console.export_text()

    assert "Cloud checks" in rendered
    assert "cloud executor is not enabled" in rendered
    assert "cyclopsctl.toml" in rendered
    assert "origin remote" in rendered
    assert "working tree" in rendered
    assert "HEAD on origin" in rendered
    assert "Cloud preconditions" in rendered
    assert "Implementation" not in rendered
    assert "PreconditionFailure: cloud executor is not enabled" in rendered
    assert state.activity_lines[0] == "started"
    assert state.activity_lines[-1].startswith("held ·")
    assert "PreconditionFailure" not in state.activity_lines[-1]
    assert state.step_status["cloud_preconditions"] is StepStatus.FAILED


def test_cloud_cycle_dashboard_explains_a_hidden_github_repo(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from cyclopsctl.cloud_executor import CloudSdk, PreconditionCheck, RepoInfo
    from cyclopsctl.config import build_run_config
    from cyclopsctl.loop import CloudCycleContext, run_cloud_cycle
    from cyclopsctl.tasks.store import save_tag_tasks

    repo = RepoInfo(
        head_sha="a" * 40,
        repo_url="https://github.com/OlaProeis/test",
        branch="main",
    )

    def fake_list(_task, _cloud_config, _project_root, **_kwargs):
        return [
            PreconditionCheck(name="[cloud] enabled", ok=True),
            PreconditionCheck(name="origin remote", ok=True),
            PreconditionCheck(name="working tree", ok=True),
            PreconditionCheck(name="HEAD on origin", ok=True),
        ]

    monkeypatch.setattr("cyclopsctl.cloud_executor.publish_repo_for_cloud", lambda *_a, **_k: repo)
    monkeypatch.setattr("cyclopsctl.cloud_executor.check_preconditions", lambda *_a, **_k: repo)
    monkeypatch.setattr("cyclopsctl.cloud_executor.list_precondition_checks", fake_list)

    class _Agent:
        id = "agent-1"

    def create_agent(**_kwargs):
        return _Agent()

    def send(_agent, _brief):
        raise RuntimeError(
            "invalid_argument: [validation_error] Failed to verify existence of "
            "branch 'main' in repository OlaProeis/test. Please ensure the branch "
            "name is correct."
        )

    sdk = CloudSdk(
        create_agent=create_agent,
        send=send,
        get_run=lambda *_a, **_k: None,
        cancel_run=lambda *_a, **_k: None,
        resume_agent=lambda *_a, **_k: None,
        list_runs=lambda *_a, **_k: [],
    )

    root = tmp_path / "repo"
    root.mkdir()
    (root / "prompts").mkdir()
    (root / "prompts" / "first.md").write_text("# First\n", encoding="utf-8")
    (root / "current-handover-prompt.md").write_text("# Task ID: 3\n", encoding="utf-8")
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
                "id": 3,
                "title": "Walk through greeting and empty-name behavior in Firefox",
                "status": "pending",
                "dependencies": [],
                "executor": "cloud",
                "executorReason": "browser",
                "needsRepo": True,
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
    state = RunDashboardState()
    logger = RichCycleLogger(state=state)
    run_cloud_cycle(
        CloudCycleContext(config=cfg, log=logger, cycle_number=1, cloud_sdk=sdk),
        NextTaskResult(
            task_id="3",
            title="Walk through greeting and empty-name behavior in Firefox",
            status="pending",
            priority="high",
            complexity=2,
            tag="master",
        ),
    )

    console = Console(width=160, record=True)
    console.print(render_dashboard(state, console_width=160))
    rendered = console.export_text()

    assert "Error: Cursor cannot see main on https://github.com/OlaProeis/test" in rendered
    assert "Cursor GitHub app" in rendered
    assert "https://cursor.com/dashboard?tab=integrations" in rendered
    assert "Failed to verify existence" not in rendered
    assert state.step_status["cloud_agent"] is StepStatus.FAILED


def test_dashboard_snapshot_is_frozen_and_isolated():
    import dataclasses
    from cyclopsctl.tui import (
        DashboardSnapshot,
        PaneSnapshot,
        ParallelPaneMember,
        PlanItemSnapshot,
    )

    state = RunDashboardState()
    state.cycle_number = 2
    state.total_cycles = 5
    state.next_task_id = 10
    state.next_task_title = "Thread-safe TUI"
    state.append_activity("first line")
    state.agent_plan.apply_todo_write(
        [{"id": "1", "content": "Add RLock", "status": "in_progress"}],
        merge=False,
    )
    state.begin_parallel(
        cycle_number=2,
        total_cycles=5,
        completed_cycles=1,
        members=[ParallelPaneMember(id=10, title="Task 10", model="composer-2.5")],
        queue=None,
        verification_due=True,
    )
    state.append_member_activity(10, "pane line 1")
    state.set_member_plan(
        10,
        [{"id": "p1", "content": "Pane step", "status": "completed"}],
        merge=False,
    )

    snap = state.snapshot()
    assert isinstance(snap, DashboardSnapshot)
    assert len(snap.parallel_panes) == 1
    assert isinstance(snap.parallel_panes[0], PaneSnapshot)
    assert isinstance(snap.parallel_panes[0].agent_plan_items[0], PlanItemSnapshot)

    # Frozen dataclasses reject mutation.
    with pytest.raises(dataclasses.FrozenInstanceError):
        snap.phase = "mutated"  # type: ignore[misc]
    with pytest.raises(dataclasses.FrozenInstanceError):
        snap.parallel_panes[0].phase = "mutated"  # type: ignore[misc]
    with pytest.raises(dataclasses.FrozenInstanceError):
        snap.parallel_panes[0].agent_plan_items[0].content = "mutated"  # type: ignore[misc]

    # Mutating live state afterwards does not affect the captured snapshot.
    state.append_member_activity(10, "pane line 2")
    state.set_member_phase(10, "done")
    state.end_parallel()
    assert snap.parallel_active is True
    assert snap.parallel_panes[0].phase == "implementing"
    assert snap.parallel_panes[0].activity_lines == ("pane line 1",)

    # Rendering directly from the frozen snapshot succeeds without touching live state.
    console = Console(width=120, record=True)
    console.print(render_dashboard(snap, console_width=120, now=0.0))
    rendered = console.export_text()
    assert "Task 10" in rendered
    assert "pane line 1" in rendered
    assert "pane line 2" not in rendered


def test_format_suite_step_label_verification_tiers():
    state = RunDashboardState()

    state.begin_suite(
        command="pytest tests/test_tui.py",
        log_name="verify-cycle-1.log",
        attempt=0,
        tier="targeted",
        targeted_files=3,
        now=10.0,
    )
    assert format_suite_step_label(state, now=25.0) == (
        "Targeted verification (3 file(s)) · running 15s · verify-cycle-1.log"
    )

    state.begin_suite(
        command="python -m pytest",
        log_name="verify-cycle-2.log",
        attempt=0,
        tier="full",
        now=10.0,
    )
    assert format_suite_step_label(state, now=20.0) == (
        "Full verification (cyclopsctl) · running 10s · verify-cycle-2.log"
    )

    state.begin_suite(
        command="python -m pytest",
        log_name="verify-tag-final.log",
        attempt=0,
        tier="tag-final",
        now=10.0,
    )
    state.end_suite("passed")
    assert format_suite_step_label(state, now=20.0) == (
        "Tag-final full verification · passed · verify-tag-final.log"
    )


def test_concurrent_mutations_and_background_repaints_never_raise():
    import io
    import threading
    from cyclopsctl.tui import DashboardDisplay, ParallelPaneMember

    state = RunDashboardState()
    logger = RichCycleLogger(state=state)
    buf = io.StringIO()
    console = Console(file=buf, width=120, height=40, force_terminal=False)
    errors: list[BaseException] = []

    def renderable():
        return render_dashboard(state.snapshot(), console_width=119)

    def on_disable(exc: Exception) -> None:
        errors.append(exc)

    display = DashboardDisplay(
        console=console,
        get_renderable=renderable,
        refresh_per_second=60.0,
        redirect_stdio=False,
        on_disable=on_disable,
    )
    logger.on_update = display.refresh

    stop_event = threading.Event()

    def single_column_worker() -> None:
        try:
            for i in range(40):
                if stop_event.is_set():
                    return
                logger.log_cycle_start(
                    cycle_number=1,
                    total_cycles=4,
                    next_task_id=10,
                    next_task_title=f"Task {i}",
                    model_id="composer-2.5",
                    handover_task_id=10,
                )
                logger.append_activity(f"activity line {i}")
                logger.apply_plan_update(
                    [{"id": str(i % 5), "content": f"step {i}", "status": "in_progress"}],
                    merge=True,
                )
                logger.note_run_warning(f"warn {i % 3}")
        except BaseException as exc:
            errors.append(exc)

    def parallel_worker() -> None:
        try:
            members = [
                ParallelPaneMember(id=1, title="One", model="composer-2.5"),
                ParallelPaneMember(id=2, title="Two", model="grok-4.7"),
            ]
            for i in range(30):
                if stop_event.is_set():
                    return
                state.begin_parallel(1, 4, 0, members, None, True)
                state.append_member_activity(1, f"m1-{i}")
                state.append_member_activity(2, f"m2-{i}")
                state.set_member_plan(
                    1,
                    [{"id": "a", "content": f"plan {i}", "status": "completed"}],
                    merge=False,
                )
                state.set_member_phase(2, "verifying", f"v-{i}.log")
        except BaseException as exc:
            errors.append(exc)

    with display:
        threads = [
            threading.Thread(target=single_column_worker),
            threading.Thread(target=parallel_worker),
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=10.0)
        stop_event.set()

    assert errors == []
    assert not display.live_disabled


def test_dashboard_display_repaint_error_boundary_disables_live_and_falls_back():
    import io
    import time
    from cyclopsctl.tui import DashboardDisplay

    buf = io.StringIO()
    console = Console(file=buf, width=80, height=24, force_terminal=False)
    calls = 0
    disabled_errors: list[Exception] = []

    def flaky_renderable():
        nonlocal calls
        calls += 1
        if calls >= 2:
            raise RuntimeError("simulated render crash")
        return render_dashboard(RunDashboardState().snapshot(), console_width=79)

    display = DashboardDisplay(
        console=console,
        get_renderable=flaky_renderable,
        refresh_per_second=40.0,
        redirect_stdio=False,
        on_disable=disabled_errors.append,
    )

    with display:
        deadline = time.monotonic() + 2.0
        while not display.live_disabled and time.monotonic() < deadline:
            time.sleep(0.02)
        assert display.live_disabled is True
        calls_after_disable = calls
        # Subsequent refreshes must be no-ops.
        display.refresh()
        display.refresh()
        assert calls == calls_after_disable
        # Subsequent inject_above writes plain fallback lines directly to stderr/file.
        display.inject_above("plain status line after fallback")

    assert len(disabled_errors) == 1
    assert isinstance(disabled_errors[0], RuntimeError)
    output = buf.getvalue()
    assert "Live dashboard disabled after render error" in output
    assert "simulated render crash" in output
    assert "plain status line after fallback" in output

