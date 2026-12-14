"""FailureClass taxonomy and classify_exception branches."""

from __future__ import annotations

import argparse
import json
import subprocess
from pathlib import Path

import pytest
from cursor_sdk import CursorAgentError

from cyclopsctl.alignment import HandoverAlignmentError
from cyclopsctl.config import ConfigError
from cyclopsctl.errors import GENERAL_EXIT_CODE, FailureClass, classify_exception
from cyclopsctl.failure_report import write_internal_error_bundle
from cyclopsctl.state import RunStateStatus, RunStateTracker, read_state, write_atomic
from cyclopsctl.interrupt import RunInterruptedError
from cyclopsctl.parallel_schedule import (
    DirtyMainCheckoutError,
    ParallelBatchIncompleteError,
    ParallelWorktreeError,
)
from cyclopsctl.phases.definitions import PhasesDefinitionError
from cyclopsctl.preflight import PreflightError
from cyclopsctl.runner import AgentRunError, RunFailureKind
from cyclopsctl.task_commit import (
    PathBreachError,
    ReopenUncommittedOwnerError,
    TaskCommitError,
)
from cyclopsctl.task_selection import TaskQueueBlockedError
from cyclopsctl.tasks.parse_prd import ParseCancelled
from cyclopsctl.verification import VerificationFailedError
from cyclopsctl.verify import (
    AiContextVerificationError,
    HandoverVerificationError,
    ImplementationHandoverViolationError,
)


def _assert_class(exc: BaseException, expected: FailureClass) -> None:
    failure_class, reason = classify_exception(exc)
    assert failure_class is expected
    assert isinstance(reason, str)
    assert reason.strip()


def _agent(
    message: str,
    *,
    kind: RunFailureKind = RunFailureKind.RUN,
    result_detail: str | None = None,
    bridge_error_code: str | None = None,
    cause: BaseException | None = None,
    budget_exceeded: bool = False,
) -> AgentRunError:
    return AgentRunError(
        message,
        kind=kind,
        exit_code=2 if kind == RunFailureKind.RUN else 1,
        result_detail=result_detail,
        bridge_error_code=bridge_error_code,
        cause=cause,
        budget_exceeded=budget_exceeded,
    )


def test_operator_required_configuration_and_queue_errors() -> None:
    from cyclopsctl.env import EnvLoadError
    from cyclopsctl.task_selection import TaskSelectionError

    cases = (
        ConfigError("missing model"),
        EnvLoadError("invalid .env"),
        PreflightError("CURSOR_API_KEY is not set"),
        PhasesDefinitionError("phases.json is invalid"),
        ParseCancelled("operator declined"),
        TaskQueueBlockedError(
            pending_ids=(4,),
            excluded_ids=(),
            blocked_ids=(4,),
            tag="default",
        ),
        TaskSelectionError("pinned task not found"),
    )
    for exc in cases:
        _assert_class(exc, FailureClass.OPERATOR_REQUIRED)


def test_task_execution_errors() -> None:
    cases = (
        PathBreachError(4, ("src/other.py",)),
        TaskCommitError("commit failed"),
        ReopenUncommittedOwnerError(
            4,
            owner_task_ids=(2,),
            breach_paths=("src/other.py",),
        ),
        DirtyMainCheckoutError(("README.md",)),
        ParallelWorktreeError("worktree add failed"),
        ParallelBatchIncompleteError(parked=(3,), failed=()),
        VerificationFailedError(
            "suite still red",
            cycle_number=1,
            task_id=4,
            log_path=Path("verify.log"),
        ),
        HandoverVerificationError("handover did not advance"),
        HandoverAlignmentError("task id mismatch"),
        ImplementationHandoverViolationError("implementation edited handover"),
        AiContextVerificationError("ai-context shrunk"),
    )
    for exc in cases:
        _assert_class(exc, FailureClass.TASK_EXECUTION)


def test_infra_transient_stdlib_errors() -> None:
    from cyclopsctl.sdk_bridge import SdkBridgeError

    cases = (
        SdkBridgeError("bridge exited unexpectedly"),
        OSError("disk full"),
        TimeoutError("timed out"),
        subprocess.TimeoutExpired(cmd="pytest", timeout=5),
    )
    for exc in cases:
        _assert_class(exc, FailureClass.INFRA_TRANSIENT)


def test_orchestrator_internal_stdlib_errors() -> None:
    cases = (
        AttributeError("missing attr"),
        KeyError("task"),
        TypeError("bad type"),
        ValueError("bad value"),
        RuntimeError("unexpected"),
        Exception("bare"),
    )
    for exc in cases:
        _assert_class(exc, FailureClass.ORCHESTRATOR_INTERNAL)


def test_config_error_is_operator_not_internal_value_error() -> None:
    _assert_class(ConfigError("bad toml"), FailureClass.OPERATOR_REQUIRED)
    _assert_class(ValueError("bad toml"), FailureClass.ORCHESTRATOR_INTERNAL)


def test_agent_host_pressure_is_infra_transient() -> None:
    exc = _agent("memory cap exceeded", result_detail="out of memory")
    exc.is_host_pressure = True
    _assert_class(exc, FailureClass.INFRA_TRANSIENT)


def test_agent_transient_bridge_drop_is_infra_transient() -> None:
    exc = _agent("run failed", result_detail="")
    _assert_class(exc, FailureClass.INFRA_TRANSIENT)


def test_agent_transient_startup_transport_is_infra_transient() -> None:
    exc = _agent(
        "send failed",
        kind=RunFailureKind.STARTUP,
        cause=CursorAgentError("network timeout", is_retryable=True),
    )
    _assert_class(exc, FailureClass.INFRA_TRANSIENT)


def test_agent_billing_is_operator_required() -> None:
    exc = _agent("run failed", result_detail="credit balance is too low")
    _assert_class(exc, FailureClass.OPERATOR_REQUIRED)


def test_agent_startup_is_operator_required() -> None:
    exc = _agent(
        "agent create failed",
        kind=RunFailureKind.STARTUP,
        cause=CursorAgentError("bridge cannot host a second agent", is_retryable=False),
    )
    _assert_class(exc, FailureClass.OPERATOR_REQUIRED)


def test_agent_unrecoverable_auth_is_operator_required() -> None:
    exc = _agent("run failed", bridge_error_code="Authentication error: not logged in")
    _assert_class(exc, FailureClass.OPERATOR_REQUIRED)


def test_agent_task_failure_is_task_execution() -> None:
    exc = _agent("run failed", result_detail="tests failed: test_failure_taxonomy")
    _assert_class(exc, FailureClass.TASK_EXECUTION)


def test_agent_budget_is_task_execution() -> None:
    exc = _agent("budget exceeded", budget_exceeded=True)
    _assert_class(exc, FailureClass.TASK_EXECUTION)


def test_run_interrupted_is_stopped_not_a_failure_class() -> None:
    with pytest.raises(TypeError, match="stopped"):
        classify_exception(RunInterruptedError())


def test_non_exception_base_exception_is_not_classified() -> None:
    with pytest.raises(TypeError, match="KeyboardInterrupt"):
        classify_exception(KeyboardInterrupt())


def test_reason_is_non_empty_for_blank_exception() -> None:
    failure_class, reason = classify_exception(RuntimeError())
    assert failure_class is FailureClass.ORCHESTRATOR_INTERNAL
    assert reason == "RuntimeError"


def test_write_internal_error_bundle_writes_logs_and_failed_state(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project_root = tmp_path / "repo"
    project_root.mkdir()
    state_path = project_root / ".cyclopsctl" / "state.json"
    tracker = RunStateTracker(state_path, project_root=project_root, tag="phase-a")
    tracker.persist(
        cycle_number=2,
        total_cycles=5,
        phase="implementation",
        last_event="cycle active",
        task_id=5,
        task_title="Task 5",
    )

    atomic_calls: list[tuple[Path, str]] = []
    original_write_atomic = write_atomic

    def recording_write_atomic(path: Path, content: str, **kwargs: object) -> None:
        atomic_calls.append((path, content))
        original_write_atomic(path, content, **kwargs)

    import cyclopsctl.failure_report as failure_report_mod

    monkeypatch.setattr(failure_report_mod, "write_atomic", recording_write_atomic)

    def fake_git_status(root: Path) -> str:
        assert root == project_root.resolve()
        return " M src/example.py\n?? notes.txt\n"

    exc = RuntimeError("unexpected orchestrator bug")
    try:
        raise exc
    except RuntimeError as raised:
        bundle_path = write_internal_error_bundle(
            project_root,
            raised,
            git_status_fn=fake_git_status,
            now_fn=lambda: "20261213T120000Z",
        )

    assert bundle_path == project_root / ".cyclopsctl" / "logs" / "internal-error-20261213T120000Z.txt"
    assert bundle_path.is_file()
    text = bundle_path.read_text(encoding="utf-8")
    assert "unexpected orchestrator bug" in text
    assert "RuntimeError" in text
    assert " M src/example.py" in text
    assert "task_id: 5" in text
    assert "phase: implementation" in text
    assert "tag: phase-a" in text

    assert len(atomic_calls) == 2
    bundle_atomic = next(call for call in atomic_calls if call[0] == bundle_path)
    assert bundle_atomic[1] == text

    state_result = read_state(state_path)
    assert state_result.kind == "ok"
    assert state_result.state is not None
    assert state_result.state.status is RunStateStatus.FAILED

    raw_state = json.loads(state_path.read_text(encoding="utf-8"))
    assert raw_state["error_type"] == "RuntimeError"
    assert raw_state["internal_error_bundle"] == "internal-error-20261213T120000Z.txt"
    assert raw_state["cycle_number"] == 2
    assert raw_state["task_id"] == 5


def test_write_internal_error_bundle_caps_git_status_to_four_kib(tmp_path: Path) -> None:
    project_root = tmp_path / "repo"
    project_root.mkdir()
    huge_line = " M " + ("x" * 500) + "\n"
    payload = huge_line * 20
    assert len(payload.encode("utf-8")) > 4096

    bundle_path = write_internal_error_bundle(
        project_root,
        ValueError("boom"),
        tag="t",
        task_id="1",
        phase="update",
        git_status_fn=lambda _root: payload,
        now_fn=lambda: "20261213T120001Z",
    )
    text = bundle_path.read_text(encoding="utf-8")
    git_section = text.split("git status --short:", 1)[1].strip()
    assert len(git_section.encode("utf-8")) <= 4096
    assert "git status truncated" in git_section

    state = json.loads((project_root / ".cyclopsctl" / "state.json").read_text())
    assert state["status"] == RunStateStatus.FAILED.value


def test_execute_loaded_run_writes_internal_error_bundle(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from cyclopsctl.cli import _execute_loaded_run
    from cyclopsctl.config import CyclopsctlConfig

    def _boom(*_args, **_kwargs):
        raise RuntimeError("orchestrator blew up")

    monkeypatch.setattr("cyclopsctl.cli.run_preflight", lambda: "test-key")
    monkeypatch.setattr("cyclopsctl.cli.run_cycles", _boom)
    config = CyclopsctlConfig(
        project_root=tmp_path,
        cycles=1,
        first_prompt=tmp_path / "prompts" / "setup-ai-workflow.md",
        current_handover=tmp_path / "current-handover-prompt.md",
        update_handover=tmp_path / "update-handover-prompt.md",
        complexity_report=tmp_path / ".cyclopsctl" / "reports" / "complexity-report.json",
        ai_context=tmp_path / "ai-context.md",
        dry_run=True,
        tag="phase-a",
    )
    code = _execute_loaded_run(argparse.Namespace(no_env=True), config)
    assert code == GENERAL_EXIT_CODE
    err = capsys.readouterr().err
    assert "internal error (RuntimeError)" in err
    assert ".cyclopsctl/logs/internal-error-" in err.replace("\\", "/")
    bundles = list((tmp_path / ".cyclopsctl" / "logs").glob("internal-error-*.txt"))
    assert len(bundles) == 1
    text = bundles[0].read_text(encoding="utf-8")
    assert "RuntimeError" in text
    assert "orchestrator blew up" in text
    state = json.loads((tmp_path / ".cyclopsctl" / "state.json").read_text(encoding="utf-8"))
    assert state["status"] == RunStateStatus.FAILED.value
    assert state["error_type"] == "RuntimeError"
    assert state["internal_error_bundle"] == bundles[0].name
