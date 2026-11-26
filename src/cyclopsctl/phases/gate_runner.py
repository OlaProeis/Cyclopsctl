"""Run a gate's ``mechanical`` command (see ``docs/archive/prd-math.md`` gate evaluation).

Uses the same subprocess path as orchestrator verification: low priority,
memory-capped job on Windows, hidden console. Mechanical check scripts receive
``CYCLOPSCTL_GATE_ID``, ``CYCLOPSCTL_PHASE``, and comma-separated
``CYCLOPSCTL_SKIPPED_TASK_IDS``.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from cyclopsctl.verification import VerificationResult, run_verification_command

ENV_GATE_ID = "CYCLOPSCTL_GATE_ID"
ENV_PHASE = "CYCLOPSCTL_PHASE"
ENV_SKIPPED_TASK_IDS = "CYCLOPSCTL_SKIPPED_TASK_IDS"


class GateMechanicalOutcome(str, Enum):
    """How cyclopsctl classifies a mechanical run (``docs/archive/prd-math.md``)."""

    PASS = "pass"
    FAIL = "fail"
    ERROR = "error"


@dataclass(frozen=True)
class GateRunResult:
    """Result of one gate mechanical command."""

    command: str
    gate_id: str
    phase_name: str
    skipped_task_ids: tuple[int, ...]
    exit_code: int | None
    duration_seconds: float
    log_path: Path
    output_tail: str
    timed_out: bool = False
    interrupted: bool = False
    launch_error: str | None = None

    @property
    def outcome(self) -> GateMechanicalOutcome:
        if self.launch_error is not None or self.timed_out or self.interrupted:
            return GateMechanicalOutcome.ERROR
        if self.exit_code == 0:
            return GateMechanicalOutcome.PASS
        return GateMechanicalOutcome.FAIL

    @property
    def passed(self) -> bool:
        return self.outcome == GateMechanicalOutcome.PASS

    @property
    def is_error(self) -> bool:
        return self.outcome == GateMechanicalOutcome.ERROR

    @property
    def is_fail_verdict(self) -> bool:
        return self.outcome == GateMechanicalOutcome.FAIL

    def describe(self) -> str:
        if self.launch_error:
            return f"could not start gate `{self.gate_id}` mechanical check: {self.launch_error}"
        if self.interrupted:
            return (
                f"gate `{self.gate_id}` mechanical check was interrupted "
                f"after {int(self.duration_seconds)}s"
            )
        if self.timed_out:
            return (
                f"gate `{self.gate_id}` mechanical check timed out "
                f"after {int(self.duration_seconds)}s"
            )
        if self.exit_code == 0:
            return (
                f"gate `{self.gate_id}` mechanical check passed "
                f"in {int(self.duration_seconds)}s"
            )
        return (
            f"gate `{self.gate_id}` mechanical check failed "
            f"(exit {self.exit_code}) in {int(self.duration_seconds)}s"
        )


def gate_log_path(project_root: Path, gate_id: str, run_number: int) -> Path:
    """``.cyclopsctl/logs/gate-<id>-<n>.log`` for the *n*th mechanical run."""
    return project_root / ".cyclopsctl" / "logs" / f"gate-{gate_id}-{run_number}.log"


def build_gate_mechanical_env(
    *,
    gate_id: str,
    phase_name: str,
    skipped_task_ids: Sequence[int],
    base: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Gate-specific environment merged onto ``base`` (default: ``os.environ``)."""
    env = dict(os.environ if base is None else base)
    env[ENV_GATE_ID] = gate_id
    env[ENV_PHASE] = phase_name
    env[ENV_SKIPPED_TASK_IDS] = ",".join(str(task_id) for task_id in skipped_task_ids)
    return env


def _result_from_verification(
    verification: VerificationResult,
    *,
    gate_id: str,
    phase_name: str,
    skipped_task_ids: tuple[int, ...],
    log_path: Path,
) -> GateRunResult:
    return GateRunResult(
        command=verification.command,
        gate_id=gate_id,
        phase_name=phase_name,
        skipped_task_ids=skipped_task_ids,
        exit_code=verification.exit_code,
        duration_seconds=verification.duration_seconds,
        log_path=log_path,
        output_tail=verification.output_tail,
        timed_out=verification.timed_out,
        interrupted=verification.interrupted,
        launch_error=verification.launch_error,
    )


def run_gate_mechanical_command(
    command: str,
    *,
    project_root: Path,
    gate_id: str,
    phase_name: str,
    skipped_task_ids: Sequence[int] = (),
    log_path: Path | None = None,
    run_number: int = 1,
    timeout_seconds: float | None = None,
    max_memory_bytes: int | None = None,
    max_process_memory_bytes: int | None = None,
    stop_requested: Callable[[], bool] | None = None,
    poll_seconds: float = 2.0,
    env: Mapping[str, str] | None = None,
    runner: Callable[..., VerificationResult] | None = None,
) -> GateRunResult:
    """Run ``command`` as a gate mechanical check; never raises for red runs."""
    skipped = tuple(skipped_task_ids)
    resolved_log = log_path or gate_log_path(project_root, gate_id, run_number)
    merged_env = build_gate_mechanical_env(
        gate_id=gate_id,
        phase_name=phase_name,
        skipped_task_ids=skipped,
        base=env,
    )
    invoke: Callable[..., VerificationResult] = runner or run_verification_command
    verification = invoke(
        command,
        project_root=project_root,
        log_path=resolved_log,
        timeout_seconds=timeout_seconds,
        max_memory_bytes=max_memory_bytes,
        max_process_memory_bytes=max_process_memory_bytes,
        env=merged_env,
        stop_requested=stop_requested,
        poll_seconds=poll_seconds,
    )
    return _result_from_verification(
        verification,
        gate_id=gate_id,
        phase_name=phase_name,
        skipped_task_ids=skipped,
        log_path=resolved_log,
    )


__all__ = [
    "ENV_GATE_ID",
    "ENV_PHASE",
    "ENV_SKIPPED_TASK_IDS",
    "GateMechanicalOutcome",
    "GateRunResult",
    "build_gate_mechanical_env",
    "gate_log_path",
    "run_gate_mechanical_command",
]