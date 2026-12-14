"""Gate evaluation state machine and failure brake (see ``docs/archive/prd-math.md``).

Evaluates a ``pending`` gate once its phase is settled. Passed and failed gates
are left alone until an operator reopens them. The run loop (task 21) and the
replan agent are out of scope.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from cyclopsctl.phases.definitions import PhaseDefinition, PhaseGate, PhasesConfig
from cyclopsctl.phases.gate_runner import GateRunResult, run_gate_mechanical_command
from cyclopsctl.phases.predicates import ordered_phase_names, phase_settled, skipped_task_ids
from cyclopsctl.phases.protected import (
    apply_protected_violation,
    check_gate_protected_files,
)
from cyclopsctl.phases.state import (
    GateRuntimeState,
    PhaseTagState,
    resolve_phase_state_path,
    save_phase_state,
)
from cyclopsctl.tasks.lock import task_store_lock
from cyclopsctl.tasks.store import resolve_tasks_json_path, save_tag_tasks
from cyclopsctl.verification import VerificationResult

GateEvalOutcome = Literal["passed", "failed", "waiting", "error", "unchanged"]

EXIT_OK = 0
EXIT_ERROR = 2
EXIT_WAITING = 3
EXIT_FAILED = 4

_RESUME_AFTER_PRE_BRAKE = frozenset({"resolved", "widen_paths"})

MechanicalGatePreBrakeRecovery = Callable[[GateRunResult, str], str]


@dataclass(frozen=True)
class GateEvaluation:
    """Result of one gate evaluation attempt."""

    outcome: GateEvalOutcome
    process_exit: int | None
    gate_id: str
    phase_name: str
    reason: str | None = None
    deferred_task_ids: tuple[int, ...] = ()
    run: GateRunResult | None = None


def evaluate_gate(
    project_root: Path,
    *,
    config: PhasesConfig,
    tag_state: PhaseTagState,
    tasks: list[dict[str, Any]],
    phase_name: str,
    tasks_path: Path | None = None,
    phase_state_path: Path | None = None,
    runner: Callable[..., VerificationResult] | None = None,
    persist: bool = True,
    pre_brake_recovery: MechanicalGatePreBrakeRecovery | None = None,
) -> GateEvaluation:
    """Evaluate ``phase_name``'s gate when it is pending and the phase is settled.

    Mutates ``tag_state`` and, on a mechanical failure, ``tasks`` in place.
    When ``persist`` is true, a failure brake writes tasks and phase-state in
    one locked sequence (tasks first, then phase-state).
    """
    phase = _phase_by_name(config, phase_name)
    if phase is None or phase.gate is None:
        return GateEvaluation(
            outcome="unchanged",
            process_exit=None,
            gate_id="",
            phase_name=phase_name,
            reason="phase has no gate",
        )

    gate = phase.gate
    runtime = _ensure_runtime(tag_state, gate.id)
    if runtime.state in ("passed", "failed"):
        return GateEvaluation(
            outcome="unchanged",
            process_exit=None,
            gate_id=gate.id,
            phase_name=phase_name,
            reason=f"gate {gate.id} is {runtime.state}; not re-evaluated",
        )
    if runtime.state != "pending":
        return GateEvaluation(
            outcome="unchanged",
            process_exit=None,
            gate_id=gate.id,
            phase_name=phase_name,
            reason=f"gate {gate.id} is {runtime.state}",
        )
    if not phase_settled(phase_name, tasks):
        return GateEvaluation(
            outcome="unchanged",
            process_exit=None,
            gate_id=gate.id,
            phase_name=phase_name,
            reason=f"phase {phase_name!r} is not settled",
        )

    root = project_root.resolve()
    resolved_tasks = tasks_path or resolve_tasks_json_path(root)
    resolved_phase_state = phase_state_path or resolve_phase_state_path(root)
    skipped = skipped_task_ids(phase_name, tasks)

    violation = check_gate_protected_files(root, gate=gate, gate_runtime=runtime)
    if violation is not None:
        apply_protected_violation(runtime, violation)
        _stamp_eval(runtime, skipped=skipped)
        _persist(config.tag, tag_state, tasks, resolved_tasks, resolved_phase_state, tasks_changed=False, persist=persist)
        return GateEvaluation(
            outcome="waiting",
            process_exit=EXIT_WAITING,
            gate_id=gate.id,
            phase_name=phase_name,
            reason=runtime.reason,
        )

    mechanical_run: GateRunResult | None = None
    if gate.mechanical:
        mechanical_run = run_gate_mechanical_command(
            gate.mechanical,
            project_root=root,
            gate_id=gate.id,
            phase_name=phase_name,
            skipped_task_ids=skipped,
            timeout_seconds=float(gate.timeout_minutes * 60),
            runner=runner,
        )
        if mechanical_run.is_error:
            _persist_hashes_only(
                config.tag,
                tag_state,
                resolved_phase_state,
                persist=persist,
            )
            return GateEvaluation(
                outcome="error",
                process_exit=EXIT_ERROR,
                gate_id=gate.id,
                phase_name=phase_name,
                reason=mechanical_run.describe(),
                run=mechanical_run,
            )
        if mechanical_run.is_fail_verdict:
            mechanical_run = _maybe_rerun_mechanical_after_pre_brake_recovery(
                mechanical_run,
                gate.mechanical,
                project_root=root,
                gate=gate,
                phase_name=phase_name,
                skipped=skipped,
                timeout_seconds=float(gate.timeout_minutes * 60),
                runner=runner,
                pre_brake_recovery=pre_brake_recovery,
            )
            if mechanical_run.is_error:
                _persist_hashes_only(
                    config.tag,
                    tag_state,
                    resolved_phase_state,
                    persist=persist,
                )
                return GateEvaluation(
                    outcome="error",
                    process_exit=EXIT_ERROR,
                    gate_id=gate.id,
                    phase_name=phase_name,
                    reason=mechanical_run.describe(),
                    run=mechanical_run,
                )
        if mechanical_run is not None and mechanical_run.is_fail_verdict:
            deferred = apply_failure_brake(config, phase_name, tasks)
            _mark_failed(runtime, run=mechanical_run, skipped=skipped, deferred=deferred)
            _persist(
                config.tag,
                tag_state,
                tasks,
                resolved_tasks,
                resolved_phase_state,
                tasks_changed=True,
                persist=persist,
            )
            return GateEvaluation(
                outcome="failed",
                process_exit=EXIT_FAILED,
                gate_id=gate.id,
                phase_name=phase_name,
                reason=runtime.reason,
                deferred_task_ids=deferred,
                run=mechanical_run,
            )

    if not gate.mechanical and skipped:
        ids = ",".join(str(task_id) for task_id in skipped)
        _mark_waiting_decision(
            runtime,
            reason=f"phase settled with skipped tasks {ids}; no mechanical check",
            skipped=skipped,
        )
        _persist(config.tag, tag_state, tasks, resolved_tasks, resolved_phase_state, tasks_changed=False, persist=persist)
        return GateEvaluation(
            outcome="waiting",
            process_exit=EXIT_WAITING,
            gate_id=gate.id,
            phase_name=phase_name,
            reason=runtime.reason,
            run=mechanical_run,
        )

    if gate.human and not runtime.decision:
        _mark_waiting_decision(runtime, reason="human gate awaiting decision", skipped=skipped)
        if mechanical_run is not None:
            _record_run(runtime, mechanical_run)
        _persist(config.tag, tag_state, tasks, resolved_tasks, resolved_phase_state, tasks_changed=False, persist=persist)
        return GateEvaluation(
            outcome="waiting",
            process_exit=EXIT_WAITING,
            gate_id=gate.id,
            phase_name=phase_name,
            reason=runtime.reason,
            run=mechanical_run,
        )

    later = _later_phase_exists(config, phase_name)
    _mark_passed(runtime, skipped=skipped, run=mechanical_run, replan_pending=gate.replan and later)
    _persist(config.tag, tag_state, tasks, resolved_tasks, resolved_phase_state, tasks_changed=False, persist=persist)
    return GateEvaluation(
        outcome="passed",
        process_exit=EXIT_OK,
        gate_id=gate.id,
        phase_name=phase_name,
        reason=runtime.reason,
        run=mechanical_run,
    )


def apply_failure_brake(
    config: PhasesConfig,
    phase_name: str,
    tasks: list[dict[str, Any]],
) -> tuple[int, ...]:
    """Set every ``pending`` task in phases after ``phase_name`` to ``deferred``.

    Never cancels a task. Returns the ids that changed, in task order.
    """
    later = set(_later_phase_names(config, phase_name))
    deferred: list[int] = []
    for task in tasks:
        raw_phase = task.get("phase")
        if not isinstance(raw_phase, str) or raw_phase not in later:
            continue
        if task.get("status") != "pending":
            continue
        task_id = task.get("id")
        if not isinstance(task_id, int) or isinstance(task_id, bool):
            continue
        task["status"] = "deferred"
        deferred.append(task_id)
    return tuple(deferred)


def _maybe_rerun_mechanical_after_pre_brake_recovery(
    mechanical_run: GateRunResult,
    command: str,
    *,
    project_root: Path,
    gate: PhaseGate,
    phase_name: str,
    skipped: tuple[int, ...],
    timeout_seconds: float,
    runner: Callable[..., VerificationResult] | None,
    pre_brake_recovery: MechanicalGatePreBrakeRecovery | None,
) -> GateRunResult:
    """Invoke optional recovery on a mechanical fail verdict, then rerun the check once."""
    if pre_brake_recovery is None:
        return mechanical_run
    action = pre_brake_recovery(mechanical_run, command)
    if action not in _RESUME_AFTER_PRE_BRAKE:
        return mechanical_run
    return run_gate_mechanical_command(
        command,
        project_root=project_root,
        gate_id=gate.id,
        phase_name=phase_name,
        skipped_task_ids=skipped,
        timeout_seconds=timeout_seconds,
        runner=runner,
    )


def _phase_by_name(config: PhasesConfig, phase_name: str) -> PhaseDefinition | None:
    for phase in config.phases:
        if phase.name == phase_name:
            return phase
    return None


def _later_phase_names(config: PhasesConfig, phase_name: str) -> tuple[str, ...]:
    names = ordered_phase_names(config)
    if phase_name not in names:
        return ()
    index = names.index(phase_name)
    return names[index + 1 :]


def _later_phase_exists(config: PhasesConfig, phase_name: str) -> bool:
    return bool(_later_phase_names(config, phase_name))




def _ensure_runtime(tag_state: PhaseTagState, gate_id: str) -> GateRuntimeState:
    runtime = tag_state.gates.get(gate_id)
    if runtime is None:
        runtime = GateRuntimeState()
        tag_state.gates[gate_id] = runtime
    return runtime


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _stamp_eval(runtime: GateRuntimeState, *, skipped: tuple[int, ...]) -> None:
    runtime.evaluated_at = _now()
    runtime.skipped_task_ids = skipped


def _record_run(runtime: GateRuntimeState, run: GateRunResult) -> None:
    runtime.exit_code = run.exit_code
    runtime.log_path = run.log_path.as_posix()


def _mark_waiting_decision(
    runtime: GateRuntimeState,
    *,
    reason: str,
    skipped: tuple[int, ...],
) -> None:
    runtime.state = "waiting"
    runtime.waiting_for = "decision"
    runtime.reason = reason
    _stamp_eval(runtime, skipped=skipped)


def _mark_failed(
    runtime: GateRuntimeState,
    *,
    run: GateRunResult,
    skipped: tuple[int, ...],
    deferred: tuple[int, ...],
) -> None:
    runtime.state = "failed"
    runtime.waiting_for = None
    runtime.reason = run.describe()
    runtime.replan = None
    runtime.deferred_task_ids = deferred
    _record_run(runtime, run)
    _stamp_eval(runtime, skipped=skipped)


def _mark_passed(
    runtime: GateRuntimeState,
    *,
    skipped: tuple[int, ...],
    run: GateRunResult | None,
    replan_pending: bool,
) -> None:
    runtime.state = "passed"
    runtime.waiting_for = None
    runtime.reason = run.describe() if run is not None else "gate passed"
    if run is not None:
        _record_run(runtime, run)
    if replan_pending:
        runtime.replan = "pending"
    _stamp_eval(runtime, skipped=skipped)


def _persist(
    tag: str,
    tag_state: PhaseTagState,
    tasks: list[dict[str, Any]],
    tasks_path: Path,
    phase_state_path: Path,
    *,
    tasks_changed: bool,
    persist: bool,
) -> None:
    if not persist:
        return
    tag_state.tag = tag
    with task_store_lock(tasks_path):
        if tasks_changed:
            save_tag_tasks(tasks_path, tasks, tag=tag, merge=True)
        save_phase_state(phase_state_path, tag_state, merge=True)


def _persist_hashes_only(
    tag: str,
    tag_state: PhaseTagState,
    phase_state_path: Path,
    *,
    persist: bool,
) -> None:
    if not persist:
        return
    tag_state.tag = tag
    save_phase_state(phase_state_path, tag_state, merge=True)


__all__ = [
    "EXIT_ERROR",
    "EXIT_FAILED",
    "EXIT_OK",
    "EXIT_WAITING",
    "GateEvalOutcome",
    "GateEvaluation",
    "MechanicalGatePreBrakeRecovery",
    "apply_failure_brake",
    "evaluate_gate",
]
