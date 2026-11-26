"""Known cyclopsctl errors and PRD exit-code mapping (task 12)."""

from __future__ import annotations

from cyclopsctl.bootstrap import BootstrapError
from cyclopsctl.config import ConfigError
from cyclopsctl.preflight import PreflightError
from cyclopsctl.prompt import PromptError
from cyclopsctl.interrupt import INTERRUPT_EXIT_CODE, RunInterruptedError
from cyclopsctl.runner import AgentRunError, RUN_FAILURE_EXIT_CODE, STARTUP_EXIT_CODE
from cyclopsctl.sdk_bridge import SdkBridgeError
from cyclopsctl.session import SessionError
from cyclopsctl.task_selection import TaskQueueBlockedError, TaskSelectionError
from cyclopsctl.tasks.cli import TasksCliError
from cyclopsctl.alignment import HandoverAlignmentError
from cyclopsctl.verification import VerificationFailedError
from cyclopsctl.phases.definitions import PhasesDefinitionError
from cyclopsctl.verify import (
    AiContextVerificationError,
    HandoverVerificationError,
    ImplementationHandoverViolationError,
)

GENERAL_EXIT_CODE = RUN_FAILURE_EXIT_CODE

from cyclopsctl.phase_exit import (  # noqa: E402
    PHASE_EXIT_ERROR,
    PHASE_EXIT_FAILED,
    PHASE_EXIT_STUCK,
    PHASE_EXIT_WAITING,
    resolve_run_exit_code,
)

KNOWN_RUN_ERRORS = (
    AgentRunError,
    AiContextVerificationError,
    BootstrapError,
    ConfigError,
    HandoverAlignmentError,
    HandoverVerificationError,
    ImplementationHandoverViolationError,
    PhasesDefinitionError,
    PreflightError,
    PromptError,
    RunInterruptedError,
    SdkBridgeError,
    SessionError,
    TaskQueueBlockedError,
    TaskSelectionError,
    TasksCliError,
    VerificationFailedError,
)

__all__ = [
    "GENERAL_EXIT_CODE",
    "INTERRUPT_EXIT_CODE",
    "KNOWN_RUN_ERRORS",
    "PHASE_EXIT_ERROR",
    "PHASE_EXIT_FAILED",
    "PHASE_EXIT_STUCK",
    "PHASE_EXIT_WAITING",
    "STARTUP_EXIT_CODE",
    "exit_code_for",
    "resolve_run_exit_code",
]


def exit_code_for(exc: BaseException) -> int:
    """Map a known cyclopsctl failure to a process exit code."""
    if isinstance(exc, AgentRunError):
        return exc.exit_code
    if isinstance(exc, RunInterruptedError):
        return exc.exit_code
    return GENERAL_EXIT_CODE
