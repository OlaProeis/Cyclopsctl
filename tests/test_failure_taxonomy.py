"""FailureClass taxonomy and classify_exception branches."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
from cursor_sdk import CursorAgentError

from cyclopsctl.alignment import HandoverAlignmentError
from cyclopsctl.config import ConfigError
from cyclopsctl.errors import FailureClass, classify_exception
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
    cases = (
        ConfigError("missing model"),
        PreflightError("CURSOR_API_KEY is not set"),
        PhasesDefinitionError("phases.json is invalid"),
        ParseCancelled("operator declined"),
        TaskQueueBlockedError(
            pending_ids=(4,),
            excluded_ids=(),
            blocked_ids=(4,),
            tag="default",
        ),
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
    cases = (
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
