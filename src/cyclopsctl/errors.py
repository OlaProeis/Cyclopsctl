"""Known cyclopsctl errors and PRD exit-code mapping (task 12)."""

from __future__ import annotations

import subprocess
from enum import Enum

from cyclopsctl.bootstrap import BootstrapError
from cyclopsctl.config import ConfigError
from cyclopsctl.env import EnvLoadError
from cyclopsctl.preflight import PreflightError
from cyclopsctl.prompt import PromptError
from cyclopsctl.interrupt import INTERRUPT_EXIT_CODE, RunInterruptedError
from cyclopsctl.runner import (
    RUN_FAILURE_EXIT_CODE,
    STARTUP_EXIT_CODE,
    AgentRunError,
    RunFailureKind,
    is_opus_billing_failure,
    is_transient_agent_failure,
)
from cyclopsctl.sdk_bridge import SdkBridgeError
from cyclopsctl.session import SessionError
from cyclopsctl.task_selection import TaskQueueBlockedError, TaskSelectionError
from cyclopsctl.tasks.cli import TasksCliError
from cyclopsctl.tasks.parse_prd import ParseCancelled, ParsePrdError
from cyclopsctl.alignment import HandoverAlignmentError
from cyclopsctl.verification import VerificationFailedError
from cyclopsctl.phases.definitions import PhasesDefinitionError
from cyclopsctl.parallel_schedule import (
    DirtyMainCheckoutError,
    ParallelBatchIncompleteError,
    ParallelWorktreeError,
)
from cyclopsctl.task_commit import (
    PathBreachError,
    ReopenUncommittedOwnerError,
    TaskCommitError,
)
from cyclopsctl.verify import (
    AiContextVerificationError,
    HandoverVerificationError,
    ImplementationHandoverViolationError,
)

GENERAL_EXIT_CODE = RUN_FAILURE_EXIT_CODE
PARSE_CANCELLED_EXIT_CODE = 1

from cyclopsctl.phase_exit import (  # noqa: E402
    PHASE_EXIT_ERROR,
    PHASE_EXIT_FAILED,
    PHASE_EXIT_STUCK,
    PHASE_EXIT_WAITING,
    resolve_run_exit_code,
)

KNOWN_RUN_ERRORS = (
    AgentRunError,
    DirtyMainCheckoutError,
    ParallelBatchIncompleteError,
    ParallelWorktreeError,
    AiContextVerificationError,
    BootstrapError,
    ConfigError,
    HandoverAlignmentError,
    HandoverVerificationError,
    ImplementationHandoverViolationError,
    PhasesDefinitionError,
    ParsePrdError,
    PreflightError,
    PromptError,
    RunInterruptedError,
    SdkBridgeError,
    SessionError,
    TaskQueueBlockedError,
    TaskSelectionError,
    TasksCliError,
    TaskCommitError,
    VerificationFailedError,
)

class FailureClass(str, Enum):
    """Unified class for every failure the loop, crash reporter, and desk share."""

    INFRA_TRANSIENT = "infra_transient"
    TASK_EXECUTION = "task_execution"
    ORCHESTRATOR_INTERNAL = "orchestrator_internal"
    OPERATOR_REQUIRED = "operator_required"


_OPERATOR_REQUIRED_TYPES = (
    ConfigError,
    EnvLoadError,
    PreflightError,
    PhasesDefinitionError,
    ParseCancelled,
    TaskQueueBlockedError,
    TaskSelectionError,
)

_TASK_EXECUTION_TYPES = (
    PathBreachError,
    TaskCommitError,
    ReopenUncommittedOwnerError,
    DirtyMainCheckoutError,
    ParallelWorktreeError,
    ParallelBatchIncompleteError,
    VerificationFailedError,
    HandoverVerificationError,
    HandoverAlignmentError,
    ImplementationHandoverViolationError,
    AiContextVerificationError,
)

_UNRECOVERABLE_AUTH_HINTS: tuple[str, ...] = (
    "authentication error",
    "unauthenticated",
    "not logged in",
    "unauthorized",
    "invalid api key",
    "api key",
    "forbidden",
    "permission_denied",
)


def _classify_reason(exc: BaseException) -> str:
    message = str(exc).strip()
    name = type(exc).__name__
    if message:
        return f"{name}: {message}"
    return name


def _is_unrecoverable_auth(exc: AgentRunError) -> bool:
    blob = " ".join(
        part
        for part in (
            exc.bridge_error_code or "",
            exc.result_detail or "",
            str(exc),
        )
        if part
    ).lower()
    return any(hint in blob for hint in _UNRECOVERABLE_AUTH_HINTS)


def _classify_agent_run(exc: AgentRunError) -> tuple[FailureClass, str]:
    reason = _classify_reason(exc)
    if getattr(exc, "is_host_pressure", False):
        return FailureClass.INFRA_TRANSIENT, reason
    detail = exc.result_detail or str(exc)
    if is_opus_billing_failure(detail):
        return FailureClass.OPERATOR_REQUIRED, reason
    if _is_unrecoverable_auth(exc):
        return FailureClass.OPERATOR_REQUIRED, reason
    if is_transient_agent_failure(exc):
        return FailureClass.INFRA_TRANSIENT, reason
    if exc.kind == RunFailureKind.STARTUP:
        return FailureClass.OPERATOR_REQUIRED, reason
    return FailureClass.TASK_EXECUTION, reason


def classify_exception(exc: BaseException) -> tuple[FailureClass, str]:
    """Map ``exc`` to a failure class and a non-empty reason.

    ``RunInterruptedError`` is not a failure class. Callers map it to
    ``"stopped"`` before calling this function.
    """
    if isinstance(exc, RunInterruptedError):
        raise TypeError("RunInterruptedError is handled separately as stopped")
    if not isinstance(exc, Exception):
        raise TypeError(
            f"{type(exc).__name__} is not a FailureClass; handle it before classify_exception"
        )
    if isinstance(exc, _OPERATOR_REQUIRED_TYPES):
        return FailureClass.OPERATOR_REQUIRED, _classify_reason(exc)
    if isinstance(exc, AgentRunError):
        return _classify_agent_run(exc)
    if isinstance(exc, _TASK_EXECUTION_TYPES):
        return FailureClass.TASK_EXECUTION, _classify_reason(exc)
    if isinstance(exc, (SdkBridgeError, OSError, subprocess.TimeoutExpired)):
        return FailureClass.INFRA_TRANSIENT, _classify_reason(exc)
    return FailureClass.ORCHESTRATOR_INTERNAL, _classify_reason(exc)


__all__ = [
    "GENERAL_EXIT_CODE",
    "INTERRUPT_EXIT_CODE",
    "PARSE_CANCELLED_EXIT_CODE",
    "KNOWN_RUN_ERRORS",
    "PHASE_EXIT_ERROR",
    "PHASE_EXIT_FAILED",
    "PHASE_EXIT_STUCK",
    "FailureClass",
    "ParsePrdError",
    "PHASE_EXIT_WAITING",
    "STARTUP_EXIT_CODE",
    "classify_exception",
    "exit_code_for",
    "resolve_run_exit_code",
]


def exit_code_for(exc: BaseException) -> int:
    """Map a known cyclopsctl failure to a process exit code."""
    from cyclopsctl.tasks.parse_prd import ParseCancelled

    if isinstance(exc, ParseCancelled):
        return PARSE_CANCELLED_EXIT_CODE
    if isinstance(exc, AgentRunError):
        return exc.exit_code
    if isinstance(exc, RunInterruptedError):
        return exc.exit_code
    if isinstance(exc, TaskCommitError):
        return exc.exit_code
    if isinstance(exc, DirtyMainCheckoutError):
        return exc.exit_code
    if isinstance(exc, ParallelWorktreeError):
        return exc.exit_code
    if isinstance(exc, ParallelBatchIncompleteError):
        return exc.exit_code
    return GENERAL_EXIT_CODE
