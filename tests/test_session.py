"""Tests for task 7: per-cycle agent session lifecycle."""

from __future__ import annotations

from pathlib import Path

import pytest
from cursor_sdk import ModelSelection

from cyclopsctl.runner import AgentRunError, RunFailureKind, SendRunResult
from cyclopsctl.session import (
    EMPTY_RUN_ERROR_CONTINUE_PROMPT,
    UPDATE_RUN_ERROR_CONTINUE_PROMPT,
    CycleSession,
    SessionError,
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
