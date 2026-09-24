"""Tests for per-phase run budgets (config parsing + runner watchdog)."""

from __future__ import annotations

import threading
import time
from pathlib import Path

import pytest
from cursor_sdk import RunResult

from cyclopsctl.budget import (
    BudgetConfig,
    BudgetConfigError,
    RunBudget,
    format_budget_summary,
    parse_budget_config,
)
from cyclopsctl.config import ConfigError, build_run_config
from cyclopsctl.runner import (
    AgentRunError,
    RunFailureKind,
    is_transient_agent_failure,
    send_and_wait,
    should_continue_same_agent,
    should_retry_with_composer_after_opus_failure,
)
from cyclopsctl.session import CycleSession
from cursor_sdk import ModelSelection


# --- config parsing -------------------------------------------------------


def test_parse_budget_defaults_when_section_missing():
    budget = parse_budget_config({}, {})
    assert budget == BudgetConfig()
    assert budget.implementation_timeout_minutes == 120
    assert budget.update_timeout_minutes == 20
    assert budget.idle_timeout_minutes == 30
    assert budget.test_timeout_minutes == 15


def test_parse_budget_zero_disables_and_cli_wins():
    budget = parse_budget_config(
        {"implementation_timeout_minutes": 45},
        {"budget": {"implementation_timeout_minutes": 10, "idle_timeout_minutes": 0}},
    )
    assert budget.implementation_timeout_minutes == 45
    assert budget.idle_timeout_minutes is None
    assert budget.for_phase("implementation").idle_seconds is None
    assert budget.for_phase("implementation").deadline_seconds == 45 * 60
    assert budget.for_phase("update").deadline_seconds == 20 * 60


@pytest.mark.parametrize(
    "section",
    [
        {"implementation_timeout_minutes": -1},
        {"implementation_timeout_minutes": "soon"},
        {"implementation_timeout_minutes": True},
        {"unknown_key": 3},
    ],
)
def test_parse_budget_rejects_invalid_values(section: dict):
    with pytest.raises(BudgetConfigError):
        parse_budget_config({}, {"budget": section})


def test_parse_budget_rejects_non_table():
    with pytest.raises(BudgetConfigError):
        parse_budget_config({}, {"budget": 5})


def test_build_run_config_carries_budget(tmp_path: Path):
    (tmp_path / "current-handover-prompt.md").write_text("# Task ID: 1\n", encoding="utf-8")
    (tmp_path / "update-handover-prompt.md").write_text("# Update\n", encoding="utf-8")
    (tmp_path / ".cyclopsctl" / "reports").mkdir(parents=True)
    (tmp_path / ".cyclopsctl" / "reports" / "complexity-report.json").write_text(
        '{"complexityAnalysis": []}', encoding="utf-8"
    )
    cfg = build_run_config(
        {
            "cycles": 1,
            "project_root": tmp_path,
            "current_handover": "current-handover-prompt.md",
            "update_handover": "update-handover-prompt.md",
        },
        {"budget": {"implementation_timeout_minutes": 7}},
    )
    assert cfg.budget.implementation_timeout_minutes == 7
    with pytest.raises(ConfigError):
        build_run_config(
            {
                "cycles": 1,
                "project_root": tmp_path,
                "current_handover": "current-handover-prompt.md",
                "update_handover": "update-handover-prompt.md",
            },
            {"budget": {"implementation_timeout_minutes": -2}},
        )


def test_format_budget_summary():
    text = format_budget_summary(BudgetConfig(idle_timeout_minutes=None))
    assert text == "impl 120m / update 20m / idle off / tests 15m"


# --- runner watchdog --------------------------------------------------------


class _SlowRun:
    """A run whose wait() blocks until cancelled or released."""

    def __init__(self, *, activity: list[str] | None = None) -> None:
        self.id = "run-slow"
        self.cancelled = threading.Event()
        self.release = threading.Event()
        self._activity = activity or []

    def stream(self):
        for line in self._activity:
            yield {"type": "tool_call", "name": "Shell", "command": line}

    def wait(self) -> RunResult:
        while not (self.cancelled.is_set() or self.release.is_set()):
            time.sleep(0.01)
        status = "error" if self.cancelled.is_set() else "finished"
        return RunResult(id=self.id, agent_id="agent-1", status=status, result="")

    def cancel(self) -> None:
        self.cancelled.set()


class _Agent:
    def __init__(self, run: _SlowRun) -> None:
        self.agent_id = "agent-1"
        self._run = run
        self.closed = False

    def send(self, _prompt: str) -> _SlowRun:
        return self._run

    def close(self) -> None:
        self.closed = True


def test_watchdog_cancels_on_deadline_and_error_is_not_retryable(monkeypatch):
    monkeypatch.setattr("cyclopsctl.runner.BUDGET_POLL_SECONDS", 0.02)
    run = _SlowRun()
    budget = RunBudget(phase="implementation", deadline_seconds=0.05, idle_seconds=None)

    with pytest.raises(AgentRunError) as exc_info:
        send_and_wait(_Agent(run), "go", phase="implementation", budget=budget)

    err = exc_info.value
    assert run.cancelled.is_set()
    assert err.kind == RunFailureKind.RUN
    assert err.budget_exceeded is True
    assert err.interrupted is False
    assert "time budget exceeded" in (err.result_detail or "")
    assert not is_transient_agent_failure(err)
    assert not should_continue_same_agent(err)
    assert not should_retry_with_composer_after_opus_failure(err)


def test_watchdog_cancels_on_idle(monkeypatch):
    monkeypatch.setattr("cyclopsctl.runner.BUDGET_POLL_SECONDS", 0.02)
    run = _SlowRun()
    budget = RunBudget(phase="update", deadline_seconds=None, idle_seconds=0.05)

    with pytest.raises(AgentRunError) as exc_info:
        send_and_wait(
            _Agent(run),
            "go",
            phase="update",
            budget=budget,
            on_activity=lambda _line: None,
        )
    assert exc_info.value.budget_exceeded
    assert "idle budget exceeded" in (exc_info.value.result_detail or "")
    assert "update" in (exc_info.value.result_detail or "")


def test_watchdog_honors_stop_requested(monkeypatch):
    monkeypatch.setattr("cyclopsctl.runner.BUDGET_POLL_SECONDS", 0.02)
    run = _SlowRun()
    flag = threading.Event()
    threading.Timer(0.05, flag.set).start()

    with pytest.raises(AgentRunError) as exc_info:
        send_and_wait(
            _Agent(run),
            "go",
            phase="implementation",
            stop_requested=flag.is_set,
        )
    assert exc_info.value.interrupted is True
    assert exc_info.value.budget_exceeded is False
    assert run.cancelled.is_set()


def test_watchdog_returns_normally_when_run_finishes_in_time(monkeypatch):
    monkeypatch.setattr("cyclopsctl.runner.BUDGET_POLL_SECONDS", 0.02)
    run = _SlowRun()
    threading.Timer(0.03, run.release.set).start()
    budget = RunBudget(phase="implementation", deadline_seconds=5.0, idle_seconds=5.0)

    result = send_and_wait(_Agent(run), "go", budget=budget)
    assert result.status == "finished"
    assert not run.cancelled.is_set()


def test_no_budget_uses_synchronous_path():
    run = _SlowRun()
    run.release.set()
    disabled = RunBudget(phase="implementation")
    assert not disabled.enabled
    result = send_and_wait(_Agent(run), "go", budget=disabled)
    assert result.status == "finished"


def test_cycle_session_passes_phase_budget_and_tracks_active_run(tmp_path: Path, monkeypatch):
    monkeypatch.setattr("cyclopsctl.runner.BUDGET_POLL_SECONDS", 0.02)
    run = _SlowRun()
    agent = _Agent(run)
    session = CycleSession(
        project_root=tmp_path,
        model=ModelSelection(id="composer-2.5"),
        create_agent=lambda **_kw: agent,
        budget=BudgetConfig(
            implementation_timeout_minutes=None,
            update_timeout_minutes=None,
            idle_timeout_minutes=None,
        ),
    )
    # Disabled budget: the session should still complete normally.
    run.release.set()
    result = session.start_implementation("implement")
    assert result.status == "finished"
    assert session.cancel_active_run() is False  # cleared after the send
    session.close()
    assert agent.closed
