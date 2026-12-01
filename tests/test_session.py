"""Tests for task 7: per-cycle agent session lifecycle."""

from __future__ import annotations

from pathlib import Path

import pytest
from cursor_sdk import ModelSelection

from cyclopsctl.runner import AgentRunError, RunFailureKind, SendRunResult
from cyclopsctl.session import (
    EMPTY_RUN_ERROR_CONTINUE_PROMPT,
    UPDATE_RUN_ERROR_CONTINUE_PROMPT,
    VERIFY_FIX_RUN_ERROR_CONTINUE_PROMPT,
    CycleSession,
    SessionError,
    continue_prompt_for_phase,
)


class _FakeRun:
    def __init__(self, run_id: str, agent_id: str) -> None:
        self.id = run_id
        self.agent_id = agent_id

    def wait(self):
        from cursor_sdk import RunResult

        return RunResult(id=self.id, agent_id=self.agent_id, status="finished")


class _FakeAgent:
    _counter = 0

    def __init__(self) -> None:
        _FakeAgent._counter += 1
        self.agent_id = f"agent-{_FakeAgent._counter}"
        self.sent: list[str] = []
        self.closed = False

    def send(self, prompt: str) -> _FakeRun:
        self.sent.append(prompt)
        return _FakeRun(f"{self.agent_id}-run-{len(self.sent)}", self.agent_id)

    def close(self) -> None:
        self.closed = True


@pytest.fixture(autouse=True)
def _reset_agent_counter():
    _FakeAgent._counter = 0
    yield
    _FakeAgent._counter = 0


def _session(tmp_path: Path) -> CycleSession:
    return CycleSession(
        project_root=tmp_path,
        model=ModelSelection(id="composer-2.5"),
        create_agent=lambda **_kwargs: _FakeAgent(),
    )


def test_cycle_session_new_agent_per_implementation_cycle(tmp_path: Path):
    session_one = _session(tmp_path)
    session_two = _session(tmp_path)

    impl_one = session_one.start_implementation("cycle-1 impl")
    impl_two = session_two.start_implementation("cycle-2 impl")

    assert impl_one.agent_id == "agent-1"
    assert impl_two.agent_id == "agent-2"
    assert impl_one.agent_id != impl_two.agent_id


def test_cycle_session_reuses_same_agent_for_update(tmp_path: Path):
    session = _session(tmp_path)

    impl = session.start_implementation("do work")
    update = session.run_update("update docs")

    assert impl.agent_id == update.agent_id == "agent-1"
    assert impl.run_id == "agent-1-run-1"
    assert update.run_id == "agent-1-run-2"


def test_cycle_session_passes_prompts_unchanged(tmp_path: Path):
    session = _session(tmp_path)
    impl_prompt = "# Task\n\nImplement only task 6."
    update_prompt = "# Update\n\nMark done."

    session.start_implementation(impl_prompt)
    session.run_update(update_prompt)

    agent = session._agent
    assert agent is not None
    assert agent.sent == [impl_prompt, update_prompt]


def test_cycle_session_start_update_opens_its_own_agent(tmp_path: Path):
    session = _session(tmp_path)

    update = session.start_update("# Update\n\nMark done.")

    agent = session._agent
    assert agent is not None
    assert update.agent_id == agent.agent_id
    assert agent.sent == ["# Update\n\nMark done."]
    assert session.implementation is None
    assert session.update is not None


def test_cycle_session_update_before_implementation_raises(tmp_path: Path):
    session = _session(tmp_path)

    with pytest.raises(SessionError, match="before implementation"):
        session.run_update("too early")


def test_cycle_session_close_disposes_agent(tmp_path: Path):
    session = _session(tmp_path)
    session.start_implementation("impl")

    agent = session._agent
    assert agent is not None
    session.close()

    assert agent.closed is True
    assert session.agent_id is None


def test_cycle_session_context_manager_closes_agent(tmp_path: Path):
    with _session(tmp_path) as session:
        session.start_implementation("impl")
        agent = session._agent
        assert agent is not None

    assert agent.closed is True


def test_cycle_session_restart_implementation_creates_fresh_agent(tmp_path: Path):
    session = _session(tmp_path)

    first = session.start_implementation("first impl")
    first_agent = session._agent
    assert first_agent is not None

    second = session.start_implementation("second impl")

    assert second.agent_id == "agent-2"
    assert first.agent_id != second.agent_id
    assert first_agent.closed is True


def test_cycle_session_close_swallows_sdk_error_from_dead_bridge(tmp_path: Path):
    """Regression: NetworkError on CloseAgent must not crash a finished cycle.

    A successful cycle crashed at ``finally: session.__exit__`` when the
    bridge died before ``agent.close()`` (WinError 10061 -> NetworkError).
    """
    from cursor_sdk.errors import NetworkError

    class _DeadBridgeAgent(_FakeAgent):
        def close(self) -> None:
            raise NetworkError(
                "Bridge request failed: ConnectError: [WinError 10061] "
                "No connection could be made"
            )

    session = CycleSession(
        project_root=tmp_path,
        model=ModelSelection(id="composer-2.5"),
        create_agent=lambda **_kwargs: _DeadBridgeAgent(),
    )
    session.start_implementation("impl")

    session.close()

    assert session.agent_id is None
    # Idempotent after the failed close.
    session.close()


def test_cycle_session_exit_swallows_sdk_error_from_dead_bridge(tmp_path: Path):
    from cursor_sdk.errors import NetworkError

    class _DeadBridgeAgent(_FakeAgent):
        def close(self) -> None:
            raise NetworkError("Bridge request failed: ConnectError")

    with CycleSession(
        project_root=tmp_path,
        model=ModelSelection(id="composer-2.5"),
        create_agent=lambda **_kwargs: _DeadBridgeAgent(),
    ) as session:
        session.start_implementation("impl")

    assert session.agent_id is None


def test_cycle_session_propagates_run_failure(tmp_path: Path):
    class _ErrorAgent(_FakeAgent):
        def send(self, prompt: str) -> _FakeRun:
            run = super().send(prompt)
            run.wait = lambda: __import__("cursor_sdk").RunResult(
                id=run.id,
                agent_id=run.agent_id,
                status="error",
                duration_ms=60_000,  # dropped mid-run, not rejected instantly
            )
            return run

    session = CycleSession(
        project_root=tmp_path,
        model=ModelSelection(id="composer-2.5"),
        create_agent=lambda **_kwargs: _ErrorAgent(),
    )

    with pytest.raises(AgentRunError) as exc_info:
        session.start_implementation("fail")

    assert exc_info.value.kind == RunFailureKind.RUN
    assert exc_info.value.same_agent_continued is True
    agent = session._agent
    assert agent is not None
    assert agent.sent == ["fail", EMPTY_RUN_ERROR_CONTINUE_PROMPT]


def test_cycle_session_continues_same_agent_after_empty_run_error(tmp_path: Path):
    class _ErrorThenOkAgent(_FakeAgent):
        def send(self, prompt: str) -> _FakeRun:
            run = super().send(prompt)
            if len(self.sent) == 1:
                run.wait = lambda: __import__("cursor_sdk").RunResult(
                    id=run.id,
                    agent_id=run.agent_id,
                    status="error",
                    duration_ms=60_000,
                )
            return run

    session = CycleSession(
        project_root=tmp_path,
        model=ModelSelection(id="composer-2.5"),
        create_agent=lambda **_kwargs: _ErrorThenOkAgent(),
    )

    result = session.start_implementation("implement task")

    assert result.status == "finished"
    agent = session._agent
    assert agent is not None
    assert agent.sent == ["implement task", EMPTY_RUN_ERROR_CONTINUE_PROMPT]


def _instant_error_result(run: _FakeRun):
    return __import__("cursor_sdk").RunResult(id=run.id, agent_id=run.agent_id, status="error")


def test_cycle_session_resends_same_prompt_after_instant_rejection(
    tmp_path: Path, session_sleeps: list[float]
):
    """A run the backend refuses before the agent starts is resent unchanged after a pause."""

    class _RejectTwiceAgent(_FakeAgent):
        def send(self, prompt: str) -> _FakeRun:
            run = super().send(prompt)
            if len(self.sent) <= 2:
                run.wait = lambda: _instant_error_result(run)
            return run

    session = CycleSession(
        project_root=tmp_path,
        model=ModelSelection(id="composer-2.5"),
        create_agent=lambda **_kwargs: _RejectTwiceAgent(),
    )

    result = session.start_implementation("implement task")

    assert result.status == "finished"
    agent = session._agent
    assert agent is not None
    # Same prompt three times; no "continue where you left off" nudge.
    assert agent.sent == ["implement task"] * 3
    assert sum(session_sleeps) == 30 + 120


def test_cycle_session_gives_up_after_backoff_then_continues_and_reports(
    tmp_path: Path, session_sleeps: list[float]
):
    class _AlwaysRejectAgent(_FakeAgent):
        def send(self, prompt: str) -> _FakeRun:
            run = super().send(prompt)
            run.wait = lambda: _instant_error_result(run)
            return run

    session = CycleSession(
        project_root=tmp_path,
        model=ModelSelection(id="composer-2.5"),
        create_agent=lambda **_kwargs: _AlwaysRejectAgent(),
        instant_failure_backoff_seconds=(1, 2),
    )

    with pytest.raises(AgentRunError) as exc_info:
        session.start_implementation("update task")

    agent = session._agent
    assert agent is not None
    # original + 2 resends, then the existing same-agent continue.
    assert agent.sent == ["update task"] * 3 + [EMPTY_RUN_ERROR_CONTINUE_PROMPT]
    assert sum(session_sleeps) == 3
    assert exc_info.value.same_agent_continued is True
    assert exc_info.value.instant_retries == 2
    assert exc_info.value.run_duration_seconds is not None


def test_cycle_session_instant_retry_can_be_disabled(tmp_path: Path, session_sleeps: list[float]):
    class _AlwaysRejectAgent(_FakeAgent):
        def send(self, prompt: str) -> _FakeRun:
            run = super().send(prompt)
            run.wait = lambda: _instant_error_result(run)
            return run

    session = CycleSession(
        project_root=tmp_path,
        model=ModelSelection(id="composer-2.5"),
        create_agent=lambda **_kwargs: _AlwaysRejectAgent(),
        instant_failure_backoff_seconds=(),
    )
    with pytest.raises(AgentRunError):
        session.start_implementation("x")
    assert session._agent is not None
    assert session._agent.sent == ["x", EMPTY_RUN_ERROR_CONTINUE_PROMPT]
    assert session_sleeps == []


def test_cycle_session_backoff_stops_early_on_operator_stop(tmp_path: Path, session_sleeps):
    class _AlwaysRejectAgent(_FakeAgent):
        def send(self, prompt: str) -> _FakeRun:
            run = super().send(prompt)
            run.wait = lambda: _instant_error_result(run)
            return run

    stop = {"requested": False}

    def _sleep(seconds: float) -> None:
        session_sleeps.append(seconds)
        stop["requested"] = True  # operator hits Ctrl+C during the pause

    session = CycleSession(
        project_root=tmp_path,
        model=ModelSelection(id="composer-2.5"),
        create_agent=lambda **_kwargs: _AlwaysRejectAgent(),
        stop_requested=lambda: stop["requested"],
        sleep_fn=_sleep,
        instant_failure_backoff_seconds=(30,),
    )
    with pytest.raises(AgentRunError):
        session.start_implementation("x")
    # One 1 s slice, then the stop flag ends the pause and the error propagates
    # without another resend.
    assert session_sleeps == [1.0]
    assert session._agent is not None
    assert session._agent.sent == ["x"]


def test_cycle_session_update_continue_keeps_handover_with_cyclopsctl(tmp_path: Path):
    class _UpdateErrorThenOkAgent(_FakeAgent):
        def send(self, prompt: str) -> _FakeRun:
            run = super().send(prompt)
            if prompt == "update task":
                run.wait = lambda: __import__("cursor_sdk").RunResult(
                    id=run.id,
                    agent_id=run.agent_id,
                    status="error",
                )
            return run

    session = CycleSession(
        project_root=tmp_path,
        model=ModelSelection(id="composer-2.5"),
        create_agent=lambda **_kwargs: _UpdateErrorThenOkAgent(),
    )
    session.start_implementation("implement task")
    session.run_update("update task")

    agent = session._agent
    assert agent is not None
    assert agent.sent[-1] == UPDATE_RUN_ERROR_CONTINUE_PROMPT
    assert "cyclopsctl memory add" in agent.sent[-1]
    assert "Do not rewrite `current-handover-prompt.md`" in agent.sent[-1]


def test_continue_prompt_for_phase_covers_verify_fix():
    assert continue_prompt_for_phase("implementation") is EMPTY_RUN_ERROR_CONTINUE_PROMPT
    assert continue_prompt_for_phase("update") is UPDATE_RUN_ERROR_CONTINUE_PROMPT
    assert continue_prompt_for_phase("verify-fix") is VERIFY_FIX_RUN_ERROR_CONTINUE_PROMPT
    assert "cyclopsctl re-runs the full suite" in VERIFY_FIX_RUN_ERROR_CONTINUE_PROMPT


def test_cycle_session_verify_fix_continues_same_agent_after_drop(tmp_path: Path):
    """Regression: a 44-minute verify-fix run dropped with ``WritableIterable is
    closed`` and ended the whole overnight run, because ``run_followup`` had no
    same-agent continue. The fix round must recover like implementation does."""

    class _FixDropsOnceAgent(_FakeAgent):
        def send(self, prompt: str) -> _FakeRun:
            run = super().send(prompt)
            if prompt == "fix the suite":
                run.wait = lambda: __import__("cursor_sdk").RunResult(
                    id=run.id,
                    agent_id=run.agent_id,
                    status="error",
                    duration_ms=2_657_000,
                )
            return run

    session = CycleSession(
        project_root=tmp_path,
        model=ModelSelection(id="composer-2.5"),
        create_agent=lambda **_kwargs: _FixDropsOnceAgent(),
    )
    session.start_implementation("implement task")

    result = session.run_verify_fix("fix the suite")

    assert result.status == "finished"
    agent = session._agent
    assert agent is not None
    assert agent.sent == [
        "implement task",
        "fix the suite",
        VERIFY_FIX_RUN_ERROR_CONTINUE_PROMPT,
    ]


def test_cycle_session_verify_fix_resends_after_instant_rejection(
    tmp_path: Path, session_sleeps: list[float]
):
    class _RejectFixOnceAgent(_FakeAgent):
        def send(self, prompt: str) -> _FakeRun:
            run = super().send(prompt)
            if prompt == "fix the suite" and self.sent.count(prompt) == 1:
                run.wait = lambda: _instant_error_result(run)
            return run

    session = CycleSession(
        project_root=tmp_path,
        model=ModelSelection(id="composer-2.5"),
        create_agent=lambda **_kwargs: _RejectFixOnceAgent(),
    )
    session.start_implementation("implement task")

    result = session.run_verify_fix("fix the suite")

    assert result.status == "finished"
    agent = session._agent
    assert agent is not None
    assert agent.sent == ["implement task", "fix the suite", "fix the suite"]
    assert session_sleeps and sum(session_sleeps) == 30


def test_cycle_session_verify_fix_before_implementation_raises(tmp_path: Path):
    with pytest.raises(SessionError, match="before implementation"):
        _session(tmp_path).run_verify_fix("too early")


def test_cycle_session_does_not_continue_when_run_has_detail(tmp_path: Path):
    class _DetailedErrorAgent(_FakeAgent):
        def send(self, prompt: str) -> _FakeRun:
            run = super().send(prompt)
            run.wait = lambda: __import__("cursor_sdk").RunResult(
                id=run.id,
                agent_id=run.agent_id,
                status="error",
                result="agent reported: tests failed",
            )
            return run

    session = CycleSession(
        project_root=tmp_path,
        model=ModelSelection(id="composer-2.5"),
        create_agent=lambda **_kwargs: _DetailedErrorAgent(),
    )

    with pytest.raises(AgentRunError) as exc_info:
        session.start_implementation("fail")

    assert exc_info.value.result_detail == "agent reported: tests failed"
    assert exc_info.value.same_agent_continued is False
    agent = session._agent
    assert agent is not None
    assert agent.sent == ["fail"]


def test_cycle_session_continue_preserves_original_midwork_diagnostic(tmp_path: Path):
    class _ProductiveDropAgent(_FakeAgent):
        def send(self, prompt: str) -> _FakeRun:
            run = super().send(prompt)

            def conversation_json() -> str:
                return (
                    '[{"text": "Running the phase 13 integration test '
                    'and the full cargo test suite."}]'
                )

            run.conversation_json = conversation_json
            run.wait = lambda: __import__("cursor_sdk").RunResult(
                id=run.id,
                agent_id=run.agent_id,
                status="error",
            )
            return run

    session = CycleSession(
        project_root=tmp_path,
        model=ModelSelection(id="composer-2.5"),
        create_agent=lambda **_kwargs: _ProductiveDropAgent(),
    )

    with pytest.raises(AgentRunError) as exc_info:
        session.start_implementation("implement task")

    err = exc_info.value
    assert err.same_agent_continued is True
    assert "full cargo test suite" in (err.diagnostic_detail or "")
