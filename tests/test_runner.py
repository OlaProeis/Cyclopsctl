"""Tests for task 7: Cursor SDK run execution wrapper."""

from __future__ import annotations

import logging
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from cursor_sdk import CursorAgentError, ModelSelection, RunResult

from cyclopsctl.cloud_executor import CloudSdk
from cyclopsctl.config import build_run_config
from cyclopsctl.logging import CycleLogger
from cyclopsctl.loop import run_cycles
from cyclopsctl.models import COMPOSER_MODEL_ID, ModelCapabilities
from cyclopsctl.routing import ComplexityReport, ModelRouter
from cyclopsctl.runner import (
    RUN_FAILURE_EXIT_CODE,
    STARTUP_EXIT_CODE,
    AgentRunError,
    RunFailureKind,
    create_local_agent,
    extract_run_error_detail,
    invoke_send,
    is_instant_infrastructure_failure,
    is_opus_billing_failure,
    is_transient_agent_failure,
    is_transient_cursor_agent_error,
    looks_like_productive_run_drop,
    retry_delay_seconds,
    should_continue_same_agent,
    send_and_wait,
    should_retry_transient_failure,
    should_retry_with_composer_after_opus_failure,
    should_retry_with_fallback_model,
)
from cyclopsctl.session import CycleSession
from cyclopsctl.tasks.store import save_tag_tasks

from tests.test_loop import _FakeAgent
from tests.test_phase_loop import _config as _phase_loop_config
from tests.test_phase_loop import _seed_repo, _seed_tasks, _write_phases


class _FakeRun:
    def __init__(
        self,
        run_id: str,
        *,
        agent_id: str = "agent-1",
        status: str = "finished",
        result: str = "done",
        wait_error: CursorAgentError | None = None,
    ) -> None:
        self.id = run_id
        self.agent_id = agent_id
        self._status = status
        self._result = result
        self._wait_error = wait_error

    def wait(self) -> RunResult:
        if self._wait_error is not None:
            raise self._wait_error
        return RunResult(
            id=self.id,
            agent_id=self.agent_id,
            status=self._status,
            result=self._result,
        )


class _FakeAgent:
    def __init__(self, agent_id: str = "agent-1") -> None:
        self.agent_id = agent_id
        self.sent: list[str] = []
        self.closed = False
        self._send_error: CursorAgentError | None = None
        self._run_status = "finished"
        self._run_result = "done"

    def send(self, prompt: str) -> _FakeRun:
        if self._send_error is not None:
            raise self._send_error
        self.sent.append(prompt)
        return _FakeRun(
            f"run-{len(self.sent)}",
            agent_id=self.agent_id,
            status=self._run_status,
            result=self._run_result,
        )

    def close(self) -> None:
        self.closed = True


def test_create_local_agent_passes_model_and_cwd(tmp_path: Path):
    captured: dict[str, object] = {}

    def fake_create(**kwargs: object) -> _FakeAgent:
        captured.update(kwargs)
        return _FakeAgent("agent-new")

    model = ModelSelection(id="composer-2.5")
    agent = create_local_agent(
        model=model,
        project_root=tmp_path,
        api_key="test-key",
        create_agent=fake_create,
    )

    assert agent.agent_id == "agent-new"
    assert captured["model"] == model
    assert captured["api_key"] == "test-key"
    assert captured["local"].cwd == str(tmp_path)


def test_create_local_agent_startup_failure():
    def fake_create(**_kwargs: object) -> _FakeAgent:
        raise CursorAgentError("auth failed", is_retryable=False)

    with pytest.raises(AgentRunError) as exc_info:
        create_local_agent(
            model=ModelSelection(id="composer-2.5"),
            project_root=Path("/project"),
            create_agent=fake_create,
        )

    err = exc_info.value
    assert err.kind == RunFailureKind.STARTUP
    assert err.exit_code == STARTUP_EXIT_CODE


def test_invoke_send_passes_prompt_to_bound_method_not_options():
    class _BoundAgent:
        def __init__(self) -> None:
            self.message: str | None = None
            self.options: object = "unset"

        def send(self, message: str, options: object = None) -> str:
            self.message = message
            self.options = options
            return "run"

    agent = _BoundAgent()
    assert invoke_send(agent, "the prompt") == "run"
    assert agent.message == "the prompt"
    assert agent.options is None


def test_invoke_send_forwards_agent_and_prompt_to_injected_callable():
    seen: dict[str, object] = {}

    def send_fn(agent: object, prompt: str) -> str:
        seen["agent"] = agent
        seen["prompt"] = prompt
        return "injected"

    assert invoke_send("agent-obj", "the prompt", send_fn) == "injected"
    assert seen == {"agent": "agent-obj", "prompt": "the prompt"}


def test_send_and_wait_returns_metadata():
    agent = _FakeAgent()
    result = send_and_wait(agent, "implement task")

    assert result.agent_id == "agent-1"
    assert result.run_id == "run-1"
    assert result.status == "finished"
    assert agent.sent == ["implement task"]


def test_send_and_wait_startup_failure_on_send():
    agent = _FakeAgent()
    agent._send_error = CursorAgentError("network down")

    with pytest.raises(AgentRunError) as exc_info:
        send_and_wait(agent, "prompt")

    err = exc_info.value
    assert err.kind == RunFailureKind.STARTUP
    assert err.exit_code == STARTUP_EXIT_CODE
    assert err.agent_id == "agent-1"


def test_send_and_wait_startup_failure_on_wait():
    agent = _FakeAgent()

    def failing_wait(_run: _FakeRun) -> RunResult:
        raise CursorAgentError("wait rpc failed")

    with pytest.raises(AgentRunError) as exc_info:
        send_and_wait(agent, "prompt", wait_fn=failing_wait)

    err = exc_info.value
    assert err.kind == RunFailureKind.STARTUP
    assert err.run_id == "run-1"


def test_send_and_wait_run_failure_on_error_status():
    agent = _FakeAgent()
    agent._run_status = "error"

    with pytest.raises(AgentRunError) as exc_info:
        send_and_wait(agent, "prompt")

    err = exc_info.value
    assert err.kind == RunFailureKind.RUN
    assert err.exit_code == RUN_FAILURE_EXIT_CODE
    assert err.run_id == "run-1"


def test_extract_run_error_detail_prefers_error_keys():
    class _ConversationRun:
        def conversation_json(self) -> str:
            return (
                '[{"turn": {"steps": [{"text": "working on it"},'
                ' {"errorMessage": "ConnectError: stream closed"}]}}]'
            )

    assert (
        extract_run_error_detail(_ConversationRun())
        == "ConnectError: stream closed"
    )


def test_extract_run_error_detail_falls_back_to_last_text():
    class _ConversationRun:
        def conversation_json(self) -> str:
            return '[{"text": "first"}, {"text": "last words"}]'

    assert (
        extract_run_error_detail(_ConversationRun())
        == "last agent output: last words"
    )


def test_extract_run_error_detail_never_raises():
    class _BrokenRun:
        def conversation_json(self) -> str:
            raise RuntimeError("conversation unavailable")

    assert extract_run_error_detail(_BrokenRun()) == ""
    assert extract_run_error_detail(object()) == ""


def test_send_and_wait_attaches_diagnostic_detail_on_empty_error_result():
    agent = _FakeAgent()
    agent._run_status = "error"
    agent._run_result = ""

    def send_with_conversation(target_agent: _FakeAgent, prompt: str) -> _FakeRun:
        run = target_agent.send(prompt)
        run.conversation_json = lambda: '[{"error": "model connection dropped"}]'
        return run

    with pytest.raises(AgentRunError) as exc_info:
        send_and_wait(agent, "prompt", send_fn=send_with_conversation)

    err = exc_info.value
    assert err.result_detail is None
    assert err.diagnostic_detail == "model connection dropped"
    assert "model connection dropped" in str(err)
    # Diagnostic context must not affect retry classification.
    assert is_transient_agent_failure(err) is True


def test_send_and_wait_records_duration_activity_and_bridge_error(monkeypatch):
    from cyclopsctl import runner

    agent = _FakeAgent()
    agent._run_status = "error"
    agent._run_result = ""
    monkeypatch.setattr(
        runner,
        "lookup_run_error_code",
        lambda run_id: "Authentication error If you are logged in, try logging out and back in."
        if run_id == "run-1"
        else None,
    )

    with pytest.raises(AgentRunError) as exc_info:
        send_and_wait(agent, "prompt", on_activity=lambda _line: None)

    err = exc_info.value
    assert err.bridge_error_code.startswith("Authentication error")
    assert "bridge: Authentication error" in str(err)
    assert err.run_duration_seconds is not None and err.run_duration_seconds < 5
    assert err.activity_seen is False  # a stream callback was installed, nothing arrived
    assert is_instant_infrastructure_failure(err) is True


def test_send_and_wait_activity_seen_is_unknown_without_stream_callback():
    agent = _FakeAgent()
    agent._run_status = "error"
    agent._run_result = ""
    with pytest.raises(AgentRunError) as exc_info:
        send_and_wait(agent, "prompt")
    err = exc_info.value
    assert err.activity_seen is None
    assert err.bridge_error_code is None  # no bridge store on this box / run
    # Instant, empty, no output: still classified as an up-front rejection.
    assert is_instant_infrastructure_failure(err) is True


def _run_error(**overrides) -> AgentRunError:
    kwargs = dict(
        kind=RunFailureKind.RUN,
        exit_code=RUN_FAILURE_EXIT_CODE,
        agent_id="agent-1",
        run_id="run-1",
        run_duration_seconds=0.4,
        activity_seen=False,
    )
    kwargs.update(overrides)
    return AgentRunError("run failed", **kwargs)


def test_is_instant_infrastructure_failure_rules():
    assert is_instant_infrastructure_failure(_run_error()) is True
    # Long run or streamed activity: the agent was working -> not instant.
    assert is_instant_infrastructure_failure(_run_error(run_duration_seconds=120.0)) is False
    assert is_instant_infrastructure_failure(_run_error(activity_seen=True)) is False
    # Agent output in the conversation: same conclusion.
    assert (
        is_instant_infrastructure_failure(_run_error(diagnostic_detail="last agent output: hi"))
        is False
    )
    # A backend refusal code wins even when the run took a while.
    assert (
        is_instant_infrastructure_failure(
            _run_error(run_duration_seconds=40.0, bridge_error_code="[resource_exhausted] Error")
        )
        is True
    )
    # Transport drop codes do not: the agent may have been mid-work.
    assert (
        is_instant_infrastructure_failure(
            _run_error(run_duration_seconds=40.0, bridge_error_code="Connection stalled")
        )
        is False
    )
    # SDK-explained, budget, interrupt and startup failures are never "instant".
    assert is_instant_infrastructure_failure(_run_error(result_detail="tests failed")) is False
    assert is_instant_infrastructure_failure(_run_error(budget_exceeded=True)) is False
    assert is_instant_infrastructure_failure(_run_error(interrupted=True)) is False
    assert (
        is_instant_infrastructure_failure(
            _run_error(kind=RunFailureKind.STARTUP, exit_code=STARTUP_EXIT_CODE)
        )
        is False
    )
    assert is_instant_infrastructure_failure(RuntimeError("x")) is False
    # Unknown duration (e.g. re-wrapped error) is not assumed instant.
    assert is_instant_infrastructure_failure(_run_error(run_duration_seconds=None)) is False


def test_failure_report_shows_bridge_error_and_resend_count(tmp_path: Path):
    from cyclopsctl.failure_report import format_failure_report

    err = _run_error(
        phase="update",
        bridge_error_code="Authentication error If you are logged in, try logging out and back in.",
        same_agent_continued=True,
    )
    err.instant_retries = 3
    report = format_failure_report(err, project_root=tmp_path, home=tmp_path)
    assert "bridge:     Authentication error" in report
    assert "refused the run before the agent started" in report
    assert "same prompt resent 3x" in report
    assert "same-agent continue already attempted" in report


def test_send_and_wait_run_failure_includes_result_detail():
    agent = _FakeAgent()
    agent._run_status = "error"
    agent._run_result = "Your credit balance is too low to access the Opus API"

    with pytest.raises(AgentRunError) as exc_info:
        send_and_wait(agent, "prompt")

    err = exc_info.value
    assert "credit balance is too low" in str(err)
    assert err.result_detail == agent._run_result


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        ("Your credit balance is too low", True),
        ("Insufficient credits for this model", True),
        ("network timeout", False),
        ("implementation run failed", False),
    ],
)
def test_is_opus_billing_failure(message: str, expected: bool):
    assert is_opus_billing_failure(message) is expected


def test_should_retry_with_composer_after_opus_failure():
    billing = AgentRunError(
        "implementation run failed: agent=a run=r: credit balance is too low",
        kind=RunFailureKind.RUN,
        exit_code=RUN_FAILURE_EXIT_CODE,
        result_detail="Your credit balance is too low",
    )
    startup = AgentRunError(
        "send failed",
        kind=RunFailureKind.STARTUP,
        exit_code=STARTUP_EXIT_CODE,
    )
    assert should_retry_with_composer_after_opus_failure(billing) is True
    assert should_retry_with_composer_after_opus_failure(startup) is False


@pytest.mark.parametrize(
    ("message", "is_retryable", "expected"),
    [
        ("network timeout", True, True),
        ("connection reset by peer", False, True),
        ("auth failed", False, False),
        ("invalid api key", False, False),
        ("rpc unavailable", False, True),
    ],
)
def test_is_transient_cursor_agent_error(message: str, is_retryable: bool, expected: bool):
    exc = CursorAgentError(message, is_retryable=is_retryable)
    assert is_transient_cursor_agent_error(exc) is expected


def test_is_transient_agent_failure_startup_with_transient_cause():
    cause = CursorAgentError("network down", is_retryable=True)
    err = AgentRunError(
        "send failed",
        kind=RunFailureKind.STARTUP,
        exit_code=STARTUP_EXIT_CODE,
        cause=cause,
    )
    assert is_transient_agent_failure(err) is True


def test_is_transient_agent_failure_accepts_run_kind_without_detail():
    """Errored run with no SDK detail = upstream blip; retryable."""
    err = AgentRunError(
        "run failed",
        kind=RunFailureKind.RUN,
        exit_code=RUN_FAILURE_EXIT_CODE,
    )
    assert is_transient_agent_failure(err) is True


def test_is_transient_agent_failure_rejects_run_kind_with_detail():
    err = AgentRunError(
        "run failed: tests failed",
        kind=RunFailureKind.RUN,
        exit_code=RUN_FAILURE_EXIT_CODE,
        result_detail="tests failed",
    )
    assert is_transient_agent_failure(err) is False


def test_is_transient_agent_failure_rejects_non_agent_errors():
    assert is_transient_agent_failure(ValueError("network down")) is False


def test_should_continue_same_agent_only_for_empty_detail_run_errors():
    empty = AgentRunError(
        "run failed",
        kind=RunFailureKind.RUN,
        exit_code=RUN_FAILURE_EXIT_CODE,
    )
    detailed = AgentRunError(
        "run failed: tests failed",
        kind=RunFailureKind.RUN,
        exit_code=RUN_FAILURE_EXIT_CODE,
        result_detail="tests failed",
    )
    already = AgentRunError(
        "run failed",
        kind=RunFailureKind.RUN,
        exit_code=RUN_FAILURE_EXIT_CODE,
        same_agent_continued=True,
    )
    startup = AgentRunError(
        "send failed",
        kind=RunFailureKind.STARTUP,
        exit_code=STARTUP_EXIT_CODE,
    )
    assert should_continue_same_agent(empty) is True
    assert should_continue_same_agent(detailed) is False
    assert should_continue_same_agent(already) is False
    assert should_continue_same_agent(startup) is False


def test_should_continue_same_agent_false_on_provider_content_refusal():
    refusal_msg = (
        "Unauthorized request. The provider refused to serve this request "
        "based on the content"
    )
    exc = AgentRunError(
        refusal_msg,
        kind=RunFailureKind.RUN,
        exit_code=RUN_FAILURE_EXIT_CODE,
        bridge_error_code=refusal_msg,
    )
    assert should_retry_with_fallback_model(exc) is True
    assert should_continue_same_agent(exc) is False


def test_productive_run_drop_skips_fresh_retry_after_same_agent_continue():
    err = AgentRunError(
        "implementation run failed",
        kind=RunFailureKind.RUN,
        exit_code=RUN_FAILURE_EXIT_CODE,
        diagnostic_detail=(
            "last agent output: Running the phase 13 integration test "
            "and the full cargo test suite."
        ),
        same_agent_continued=True,
    )
    assert looks_like_productive_run_drop(err) is True
    assert is_transient_agent_failure(err) is False


def test_empty_detail_without_midwork_hint_stays_transient_after_continue():
    err = AgentRunError(
        "run failed",
        kind=RunFailureKind.RUN,
        exit_code=RUN_FAILURE_EXIT_CODE,
        same_agent_continued=True,
    )
    assert looks_like_productive_run_drop(err) is False
    assert is_transient_agent_failure(err) is True


def test_retry_delay_seconds_uses_backoff_sequence():
    assert retry_delay_seconds((5, 15), failed_attempt=1) == 5
    assert retry_delay_seconds((5, 15), failed_attempt=2) == 15
    assert retry_delay_seconds((5, 15), failed_attempt=3) == 15


def _dry_run_router() -> ModelRouter:
    return ModelRouter(
        default_model=COMPOSER_MODEL_ID,
        complexity_report=ComplexityReport(scores={}),
        capabilities=ModelCapabilities(
            composer=ModelSelection(id=COMPOSER_MODEL_ID),
            composer_standard=ModelSelection(id=COMPOSER_MODEL_ID),
            opus_available=False,
            opus=None,
        ),
    )


def _dry_run_session_factory(root: Path):
    def factory(**kwargs) -> CycleSession:
        return CycleSession(
            project_root=root,
            model=kwargs["model"],
            create_agent=lambda **_kw: _FakeAgent(),
        )

    return factory


def test_dry_run_lists_cycles_until_gate_g0_pending(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    root = tmp_path / "repo"
    _seed_repo(root)
    _write_phases(root, replan=False, mechanical="python -c pass")
    _seed_tasks(root)

    def _gate_must_not_run(*_args, **_kwargs):
        raise AssertionError("dry-run must not invoke gate mechanical commands")

    monkeypatch.setattr(
        "cyclopsctl.phases.evaluate.run_gate_mechanical_command",
        _gate_must_not_run,
    )

    jsonl_path = root / ".cyclopsctl" / "cycles.jsonl"
    logger = CycleLogger(jsonl_path=jsonl_path)
    with caplog.at_level("INFO", logger="cyclopsctl.cycle"):
        cfg = replace(_phase_loop_config(root, cycles=3), dry_run=True)
        result = run_cycles(
            cfg,
            router=_dry_run_router(),
            session_factory=_dry_run_session_factory(root),
            cycle_logger=logger,
        )

    assert result.dry_run is True
    assert result.completed_cycles == 0
    assert result.dry_run_gate_id == "G0"
    combined = caplog.text + jsonl_path.read_text(encoding="utf-8")
    assert "G0" in combined


def test_dry_run_simulates_done_tasks_before_stopping_at_gate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "repo"
    _seed_repo(root)
    _write_phases(root, replan=False, mechanical="python -c pass")
    save_tag_tasks(
        root / ".cyclopsctl" / "tasks" / "tasks.json",
        [
            {
                "id": 1,
                "title": "Orient A",
                "status": "pending",
                "dependencies": [],
                "phase": "orient",
            },
            {
                "id": 2,
                "title": "Orient B",
                "status": "pending",
                "dependencies": [],
                "phase": "orient",
            },
            {
                "id": 3,
                "title": "Calibrate task",
                "status": "pending",
                "dependencies": [],
                "phase": "calibrate",
            },
        ],
        tag="master",
        merge=False,
    )

    def _gate_must_not_run(*_args, **_kwargs):
        raise AssertionError("dry-run must not invoke gate mechanical commands")

    monkeypatch.setattr(
        "cyclopsctl.phases.evaluate.run_gate_mechanical_command",
        _gate_must_not_run,
    )

    cfg = replace(_phase_loop_config(root, cycles=5), dry_run=True)
    result = run_cycles(
        cfg,
        router=_dry_run_router(),
        session_factory=_dry_run_session_factory(root),
    )

    assert result.dry_run_gate_id == "G0"
    assert [outcome.task_id for outcome in result.outcomes] == [1, 2]
    assert result.completed_cycles == 2


def _seed_cloud_dry_run_repo(root: Path, tasks: list[dict[str, object]]) -> None:
    _seed_repo(root)
    (root / ".cyclopsctl" / "tasks").mkdir(parents=True, exist_ok=True)
    save_tag_tasks(
        root / ".cyclopsctl" / "tasks" / "tasks.json",
        tasks,
        tag="master",
        merge=False,
    )


def _cloud_dry_run_config(root: Path, *, cloud_enabled: bool) -> object:
    return build_run_config(
        {
            "cycles": 1,
            "project_root": root,
            "first_prompt": root / "prompts" / "first.md",
            "current_handover": root / "current-handover-prompt.md",
            "update_handover": root / "update-handover-prompt.md",
            "task_source": "sequential",
            "tag": "master",
            "verification_run_by": "off",
            "dry_run": True,
        },
        {"cloud": {"enabled": cloud_enabled, "poll_seconds": 1, "timeout_seconds": 30}},
    )


def _rejecting_cloud_sdk() -> CloudSdk:
    def _reject(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("cloud SDK must not be called during dry-run")

    return CloudSdk(
        create_agent=_reject,
        send=_reject,
        get_run=_reject,
        cancel_run=_reject,
        resume_agent=_reject,
        list_runs=_reject,
    )


def test_dry_run_cloud_task_reports_preconditions_when_disabled(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, capsys: pytest.CaptureFixture[str]
) -> None:
    root = tmp_path / "repo"
    _seed_cloud_dry_run_repo(
        root,
        [
            {
                "id": 1,
                "title": "Cloud task",
                "status": "pending",
                "dependencies": [],
                "executor": "cloud",
                "executorReason": "needs cloud",
            },
        ],
    )

    with caplog.at_level(logging.INFO, logger="cyclopsctl.cycle"):
        result = run_cycles(
            _cloud_dry_run_config(root, cloud_enabled=False),
            router=_dry_run_router(),
            session_factory=_dry_run_session_factory(root),
            cloud_sdk=_rejecting_cloud_sdk(),
        )

    assert result.dry_run is True
    assert result.completed_cycles == 1
    combined = caplog.text + capsys.readouterr().err
    assert "executor: cloud" in combined
    assert "cloud executor is not enabled" in combined
    assert not (root / ".cyclopsctl" / "cloud").exists()


def test_dry_run_cloud_task_preconditions_ok_when_enabled(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, capsys: pytest.CaptureFixture[str]
) -> None:
    root = tmp_path / "repo"
    _seed_cloud_dry_run_repo(
        root,
        [
            {
                "id": 1,
                "title": "Cloud task",
                "status": "pending",
                "dependencies": [],
                "executor": "cloud",
                "executorReason": "needs cloud",
            },
        ],
    )

    with caplog.at_level(logging.INFO, logger="cyclopsctl.cycle"):
        run_cycles(
            _cloud_dry_run_config(root, cloud_enabled=True),
            router=_dry_run_router(),
            session_factory=_dry_run_session_factory(root),
            cloud_sdk=_rejecting_cloud_sdk(),
        )

    combined = caplog.text + capsys.readouterr().err
    assert "executor: cloud" in combined
    assert "preconditions: ok" in combined


def test_dry_run_local_task_omits_cloud_precondition_lines(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, capsys: pytest.CaptureFixture[str]
) -> None:
    root = tmp_path / "repo"
    _seed_cloud_dry_run_repo(
        root,
        [
            {
                "id": 1,
                "title": "Local task",
                "status": "pending",
                "dependencies": [],
            },
        ],
    )

    with caplog.at_level(logging.INFO, logger="cyclopsctl.cycle"):
        result = run_cycles(
            _cloud_dry_run_config(root, cloud_enabled=True),
            router=_dry_run_router(),
            session_factory=_dry_run_session_factory(root),
        )

    assert result.dry_run is True
    assert result.completed_cycles == 1
    combined = caplog.text + capsys.readouterr().err
    assert "dry-run plan" in combined
    assert "executor: cloud" not in combined
    assert "preconditions:" not in combined


def test_cli_phase_failed_mechanical_returns_four_and_stderr_gate_id(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = tmp_path / "repo"
    _seed_repo(root)
    _write_phases(root, replan=False, mechanical="python -c fail")
    _seed_tasks(root)
    from cyclopsctl.phases.gate_runner import GateRunResult

    calls: list[int] = []

    def _mechanical(exit_code: int):
        def run(command: str, **kwargs):
            calls.append(1)
            return GateRunResult(
                command=command,
                gate_id=kwargs["gate_id"],
                phase_name=kwargs["phase_name"],
                skipped_task_ids=tuple(kwargs.get("skipped_task_ids") or ()),
                exit_code=exit_code,
                duration_seconds=0.0,
                log_path=kwargs["project_root"] / ".cyclopsctl" / "logs" / "gate.log",
                output_tail="",
            )

        return run

    monkeypatch.setattr(
        "cyclopsctl.phases.evaluate.run_gate_mechanical_command",
        _mechanical(1),
    )
    from unittest.mock import MagicMock, patch

    from cyclopsctl.cli import main
    from cyclopsctl.phase_exit import format_phase_run_stop_line, resolve_run_exit_code
    from tests.test_phase_loop import _session_factory

    run_result = run_cycles(
        _phase_loop_config(root, cycles=3),
        router=_dry_run_router(),
        session_factory=_session_factory(root),
    )
    assert resolve_run_exit_code(run_result) == 4
    assert run_result.phase_run_stop is not None
    assert "gate G0" in format_phase_run_stop_line(run_result.phase_run_stop)

    monkeypatch.setenv("CURSOR_API_KEY", "test-api-key")
    monkeypatch.setattr(
        "cyclopsctl.routing.ModelRouter.from_paths",
        lambda *args, **kwargs: _dry_run_router(),
    )
    with patch("cyclopsctl.cli.managed_sdk_bridge") as mock_bridge:
        mock_bridge.return_value.__enter__ = MagicMock(return_value=None)
        mock_bridge.return_value.__exit__ = MagicMock(return_value=False)
        with patch("cyclopsctl.cli.managed_cycle_display") as mock_display:
            from contextlib import contextmanager

            @contextmanager
            def _plain_logger(**_kwargs):
                yield CycleLogger()

            mock_display.side_effect = _plain_logger
            code = main(
                [
                    "run",
                    "--cycles",
                    "3",
                    "--project-root",
                    str(root),
                    "--first-prompt",
                    str(root / "prompts" / "first.md"),
                    "--current-handover",
                    str(root / "current-handover-prompt.md"),
                    "--update-handover",
                    str(root / "update-handover-prompt.md"),
                    "--plain",
                    "--verification-run-by",
                    "off",
                    "--tag",
                    "master",
                ]
            )

    err = capsys.readouterr().err
    import re

    assert code == 4
    assert re.search(r"\bgate G0\b", err)


def test_cli_human_gate_waiting_returns_three(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import json

    from cyclopsctl.phases.definitions import resolve_phases_json_path
    from cyclopsctl.phases.gate_runner import GateRunResult

    root = tmp_path / "repo"
    _seed_repo(root)
    path = resolve_phases_json_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "master": {
                    "phases": [
                        {
                            "name": "orient",
                            "gate": {
                                "id": "G0",
                                "replan": False,
                                "human": True,
                                "mechanical": "python -c pass",
                            },
                        },
                        {"name": "calibrate"},
                    ]
                }
            }
        ),
        encoding="utf-8",
    )
    _seed_tasks(root)

    def _mechanical_ok(command: str, **kwargs):
        return GateRunResult(
            command=command,
            gate_id=kwargs["gate_id"],
            phase_name=kwargs["phase_name"],
            skipped_task_ids=tuple(kwargs.get("skipped_task_ids") or ()),
            exit_code=0,
            duration_seconds=0.0,
            log_path=kwargs["project_root"] / ".cyclopsctl" / "logs" / "gate.log",
            output_tail="",
        )

    monkeypatch.setattr(
        "cyclopsctl.phases.evaluate.run_gate_mechanical_command",
        _mechanical_ok,
    )
    from unittest.mock import MagicMock, patch

    from cyclopsctl.cli import main
    from cyclopsctl.phase_exit import resolve_run_exit_code
    from tests.test_phase_loop import _session_factory

    run_result = run_cycles(
        _phase_loop_config(root, cycles=3),
        router=_dry_run_router(),
        session_factory=_session_factory(root),
    )
    assert resolve_run_exit_code(run_result) == 3
    assert run_result.phase_run_stop is not None

    monkeypatch.setenv("CURSOR_API_KEY", "test-api-key")
    monkeypatch.setattr(
        "cyclopsctl.routing.ModelRouter.from_paths",
        lambda *args, **kwargs: _dry_run_router(),
    )
    with patch("cyclopsctl.cli.managed_sdk_bridge") as mock_bridge:
        mock_bridge.return_value.__enter__ = MagicMock(return_value=None)
        mock_bridge.return_value.__exit__ = MagicMock(return_value=False)
        with patch("cyclopsctl.cli.managed_cycle_display") as mock_display:
            from contextlib import contextmanager

            @contextmanager
            def _plain_logger(**_kwargs):
                yield CycleLogger()

            mock_display.side_effect = _plain_logger
            code = main(
                [
                    "run",
                    "--cycles",
                    "3",
                    "--project-root",
                    str(root),
                    "--first-prompt",
                    str(root / "prompts" / "first.md"),
                    "--current-handover",
                    str(root / "current-handover-prompt.md"),
                    "--update-handover",
                    str(root / "update-handover-prompt.md"),
                    "--plain",
                    "--verification-run-by",
                    "off",
                    "--tag",
                    "master",
                ]
            )

    err = capsys.readouterr().err
    assert code == 3
    assert "gate G0" in err
    assert "state waiting" in err


def test_cli_stuck_cap_returns_five(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from cyclopsctl.phases.replan_stuck import StuckReplanResult
    from cyclopsctl.tasks.store import save_tag_tasks

    root = tmp_path / "repo"
    _seed_repo(root)
    _write_phases(root, replan=False, mechanical=None)
    save_tag_tasks(
        root / ".cyclopsctl" / "tasks" / "tasks.json",
        [
            {
                "id": 1,
                "title": "Orient task",
                "status": "done",
                "dependencies": [],
                "phase": "orient",
                "modelTier": "low",
            },
            {
                "id": 2,
                "title": "Calibrate task",
                "status": "pending",
                "dependencies": [99],
                "phase": "calibrate",
                "modelTier": "low",
            },
        ],
        tag="master",
        merge=False,
    )
    monkeypatch.setattr(
        "cyclopsctl.phases.replan_stuck.run_stuck_replan",
        lambda *args, **kwargs: StuckReplanResult(
            ran=False,
            stopped=True,
            reason="stuck in phase 'calibrate' on task 2 (stuckReplans 3/3)",
            phase="calibrate",
            outcome=None,
            attempts=0,
            stuck_replans=3,
            pending_task_id=2,
        ),
    )
    from cyclopsctl.phases.state import GateRuntimeState, PhaseTagState, resolve_phase_state_path, save_phase_state
    from cyclopsctl.phase_exit import resolve_run_exit_code
    from tests.test_phase_loop import _session_factory

    save_phase_state(
        resolve_phase_state_path(root),
        PhaseTagState(tag="master", gates={"G0": GateRuntimeState(state="passed")}),
        merge=False,
    )

    run_result = run_cycles(
        _phase_loop_config(root, cycles=3),
        router=_dry_run_router(),
        session_factory=_session_factory(root),
    )
    assert resolve_run_exit_code(run_result) == 5
    assert run_result.phase_run_stop is not None

    from unittest.mock import MagicMock, patch

    from cyclopsctl.cli import main

    monkeypatch.setenv("CURSOR_API_KEY", "test-api-key")
    monkeypatch.setattr(
        "cyclopsctl.routing.ModelRouter.from_paths",
        lambda *args, **kwargs: _dry_run_router(),
    )
    with patch("cyclopsctl.cli.managed_sdk_bridge") as mock_bridge:
        mock_bridge.return_value.__enter__ = MagicMock(return_value=None)
        mock_bridge.return_value.__exit__ = MagicMock(return_value=False)
        with patch("cyclopsctl.cli.managed_cycle_display") as mock_display:
            from contextlib import contextmanager

            @contextmanager
            def _plain_logger(**_kwargs):
                yield CycleLogger()

            mock_display.side_effect = _plain_logger
            code = main(
                [
                    "run",
                    "--cycles",
                    "3",
                    "--project-root",
                    str(root),
                    "--first-prompt",
                    str(root / "prompts" / "first.md"),
                    "--current-handover",
                    str(root / "current-handover-prompt.md"),
                    "--update-handover",
                    str(root / "update-handover-prompt.md"),
                    "--plain",
                    "--verification-run-by",
                    "off",
                    "--tag",
                    "master",
                ]
            )

    err = capsys.readouterr().err
    assert code == 5
    assert "state stuck" in err


def test_should_retry_transient_failure_respects_attempt_budget():
    cause = CursorAgentError("network down", is_retryable=True)
    err = AgentRunError(
        "send failed",
        kind=RunFailureKind.STARTUP,
        exit_code=STARTUP_EXIT_CODE,
        cause=cause,
    )
    assert should_retry_transient_failure(
        err,
        retry_on_transient=True,
        failed_attempt=1,
        max_attempts=3,
    )
    assert not should_retry_transient_failure(
        err,
        retry_on_transient=True,
        failed_attempt=3,
        max_attempts=3,
    )
    assert not should_retry_transient_failure(
        err,
        retry_on_transient=False,
        failed_attempt=1,
        max_attempts=3,
    )
