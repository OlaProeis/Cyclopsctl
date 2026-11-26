"""Phase gate / stuck stop exit codes and one-line stderr (task 28)."""

from __future__ import annotations

import sys
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Mapping, TextIO

from cyclopsctl.phases.evaluate import (
    EXIT_ERROR,
    EXIT_FAILED,
    EXIT_WAITING,
    GateEvaluation,
)
from cyclopsctl.phases.replan_stuck import StuckReplanResult

if TYPE_CHECKING:
    from cyclopsctl.loop import RunLoopResult

PHASE_EXIT_ERROR = EXIT_ERROR
PHASE_EXIT_WAITING = EXIT_WAITING
PHASE_EXIT_FAILED = EXIT_FAILED
PHASE_EXIT_STUCK = 5
EXIT_CLOUD_TASKS_HELD = 6


def format_held_cloud_task_line(*, task_id: int, reason: str, advice: str = "") -> str:
    """One stdout line per held cloud task when the run stops on holds only."""
    line = f"task {task_id} {reason}"
    if advice:
        line = f"{line}; {advice}"
    return line


def print_held_cloud_tasks(
    held: Mapping[int, Any],
    *,
    stream: TextIO | None = None,
) -> None:
    """Repeat each hold line on stderr so it stays under the run summary."""
    out = stream or sys.stderr
    for task_id in sorted(held):
        item = held[task_id]
        print(
            format_held_cloud_task_line(
                task_id=int(getattr(item, "task_id", task_id)),
                reason=str(getattr(item, "reason", "")),
                advice=str(getattr(item, "advice", "") or ""),
            ),
            file=out,
        )


@dataclass(frozen=True)
class PhaseRunStop:
    """One stopped run: outcome, exit code, and text for stderr."""

    outcome: str
    exit_code: int
    gate_id: str | None = None
    phase_name: str | None = None
    reason: str | None = None
    waiting_for: str | None = None
    remediation_command: str | None = None

    def resolve_remediation(self) -> str:
        if self.remediation_command:
            return self.remediation_command
        if self.outcome == "stuck":
            return "adjust the task queue or run cyclopsctl phases status"
        if self.outcome == "error":
            return "run cyclopsctl run again"
        if self.outcome == "failed" and self.gate_id:
            return f"cyclopsctl phases reopen --id {self.gate_id}"
        if self.gate_id:
            if self.waiting_for == "protected":
                return f"cyclopsctl phases reopen --id {self.gate_id}"
            return (
                f"cyclopsctl phases decide --id {self.gate_id} "
                "--decision continue|stop"
            )
        return "run cyclopsctl phases status"


def phase_run_stop_from_evaluation(evaluation: GateEvaluation) -> PhaseRunStop | None:
    """Build a stop record from ``evaluate_gate`` when the run should exit."""
    if evaluation.process_exit is None or evaluation.process_exit == 0:
        return None
    return PhaseRunStop(
        outcome=evaluation.outcome,
        exit_code=evaluation.process_exit,
        gate_id=evaluation.gate_id or None,
        phase_name=evaluation.phase_name or None,
        reason=evaluation.reason,
    )


def phase_run_stop_from_gate_hold(
    *,
    gate_id: str,
    phase_name: str,
    gate_state: str,
    exit_code: int,
    reason: str | None = None,
    waiting_for: str | None = None,
) -> PhaseRunStop:
    return PhaseRunStop(
        outcome=gate_state,
        exit_code=exit_code,
        gate_id=gate_id,
        phase_name=phase_name,
        reason=reason,
        waiting_for=waiting_for,
    )


def phase_run_stop_from_stuck(stuck: StuckReplanResult) -> PhaseRunStop | None:
    if not stuck.stopped or stuck.exit_code is None:
        return None
    return PhaseRunStop(
        outcome="stuck",
        exit_code=stuck.exit_code,
        phase_name=stuck.phase,
        reason=stuck.reason,
    )


def phase_run_stop_from_step_limit() -> PhaseRunStop:
    return PhaseRunStop(
        outcome="error",
        exit_code=PHASE_EXIT_ERROR,
        reason="phase steps exceeded the per-run limit",
    )


def format_phase_run_stop_line(stop: PhaseRunStop) -> str:
    """Single stderr line: gate/phase, state, reason, remediation command."""
    parts: list[str] = ["cyclopsctl: stop"]
    if stop.gate_id:
        parts.append(f"gate {stop.gate_id}")
    if stop.phase_name:
        parts.append(f"phase {stop.phase_name!r}")
    parts.append(f"state {stop.outcome}")
    if stop.reason:
        parts.append(f"reason {stop.reason}")
    parts.append(f"next {stop.resolve_remediation()}")
    return "; ".join(parts)


def resolve_run_exit_code(result: RunLoopResult) -> int:
    """Process exit for a finished run loop (0 when the queue finished normally)."""
    if result.phase_stop_exit is not None:
        return result.phase_stop_exit
    return 0


__all__ = [
    "EXIT_CLOUD_TASKS_HELD",
    "PHASE_EXIT_ERROR",
    "PHASE_EXIT_FAILED",
    "PHASE_EXIT_STUCK",
    "PHASE_EXIT_WAITING",
    "format_held_cloud_task_line",
    "print_held_cloud_tasks",
    "PhaseRunStop",
    "format_phase_run_stop_line",
    "phase_run_stop_from_evaluation",
    "phase_run_stop_from_gate_hold",
    "phase_run_stop_from_step_limit",
    "phase_run_stop_from_stuck",
    "resolve_run_exit_code",
]