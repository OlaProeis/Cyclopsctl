"""Operator commands that record a human gate decision or reopen a gate.

Agents must not call these. The run loop injects ``CYCLOPSCTL_AGENT_SESSION``
(task 24); this module only refuses when that variable is already set.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from cyclopsctl.phases.definitions import (
    PhaseDefinition,
    PhaseGate,
    PhasesConfig,
    PhasesDefinitionError,
    load_phases_definitions,
)
from cyclopsctl.phases.evaluate import apply_failure_brake
from cyclopsctl.phases.predicates import ordered_phase_names
from cyclopsctl.phases.protected import refresh_protected_hashes
from cyclopsctl.phases.state import (
    GateRuntimeState,
    PhaseStateError,
    PhaseTagState,
    load_phase_state,
    resolve_phase_state_path,
    save_phase_state,
)
from cyclopsctl.tasks.lock import task_store_lock
from cyclopsctl.tasks.store import (
    TaskStore,
    TaskStoreError,
    load_tag_tasks,
    resolve_tasks_json_path,
    save_tag_tasks,
)

AGENT_SESSION_ENV = "CYCLOPSCTL_AGENT_SESSION"

Decision = Literal["continue", "stop"]


class PhasesOperatorError(Exception):
    """User-facing refusal or lookup failure for decide / reopen."""


@dataclass(frozen=True)
class OperatorResult:
    """What an operator command changed."""

    gate_id: str
    state: str
    restored_task_ids: tuple[int, ...] = ()
    deferred_task_ids: tuple[int, ...] = ()
    message: str = ""


def agent_session_active(environ: Mapping[str, str] | None = None) -> bool:
    """True when this process is an agent shell (``CYCLOPSCTL_AGENT_SESSION=1``)."""
    source = os.environ if environ is None else environ
    return source.get(AGENT_SESSION_ENV) == "1"


def decide_gate(
    project_root: Path,
    *,
    gate_id: str,
    decision: str,
    note: str | None = None,
    tag: str | None = None,
) -> OperatorResult:
    """Record ``continue`` or ``stop`` on a gate that is ``waiting``."""
    _refuse_agent_session("phases decide")
    choice = _parse_decision(decision)
    root = project_root.resolve()
    config, active_tag, phase, gate = _load_gate(root, gate_id, tag)
    tasks_path = resolve_tasks_json_path(root)
    phase_state_path = resolve_phase_state_path(root)

    with task_store_lock(tasks_path):
        tasks = load_tag_tasks(tasks_path, tag=active_tag)
        tag_state = load_phase_state(phase_state_path, active_tag)
        runtime = _require_gate_runtime(tag_state, gate.id)
        if runtime.state != "waiting":
            raise PhasesOperatorError(
                f"gate {gate.id} is {runtime.state}; phases decide only accepts a waiting gate"
            )
        if choice == "continue" and runtime.waiting_for == "protected":
            raise PhasesOperatorError(
                f"gate {gate.id} is waiting for a protected file; "
                "phases decide --decision continue is refused because the mechanical "
                f"check never ran. Run phases reopen --id {gate.id} to record fresh hashes."
            )

        cleaned_note = _clean_note(note)
        deferred: tuple[int, ...] = ()
        if choice == "stop":
            deferred = apply_failure_brake(config, phase.name, tasks)
            _mark_operator_failed(runtime, note=cleaned_note, deferred=deferred)
            save_tag_tasks(tasks_path, tasks, tag=active_tag, merge=True)
        else:
            later = _later_phase_exists(config, phase.name)
            _mark_operator_passed(
                runtime,
                note=cleaned_note,
                replan_pending=gate.replan and later,
            )
        tag_state.tag = active_tag
        save_phase_state(phase_state_path, tag_state, merge=True)

    if choice == "stop":
        message = f"gate {gate.id} failed; deferred {len(deferred)} later-phase task(s)"
    else:
        message = f"gate {gate.id} passed"
    return OperatorResult(
        gate_id=gate.id,
        state=runtime.state,
        deferred_task_ids=deferred,
        message=message,
    )


def reopen_gate(
    project_root: Path,
    *,
    gate_id: str,
    tag: str | None = None,
) -> OperatorResult:
    """Return a ``failed`` or ``waiting`` gate to ``pending`` and restore its brake."""
    _refuse_agent_session("phases reopen")
    root = project_root.resolve()
    _config, active_tag, _phase, gate = _load_gate(root, gate_id, tag)
    tasks_path = resolve_tasks_json_path(root)
    phase_state_path = resolve_phase_state_path(root)

    with task_store_lock(tasks_path):
        tasks = load_tag_tasks(tasks_path, tag=active_tag)
        tag_state = load_phase_state(phase_state_path, active_tag)
        runtime = _require_gate_runtime(tag_state, gate.id)
        if runtime.state not in ("failed", "waiting"):
            raise PhasesOperatorError(
                f"gate {gate.id} is {runtime.state}; "
                "phases reopen only accepts a failed or waiting gate"
            )
        restored = _restore_deferred_tasks(tasks, runtime.deferred_task_ids)
        _mark_reopened(runtime)
        refresh_protected_hashes(root, gate=gate, gate_runtime=runtime)
        if restored:
            save_tag_tasks(tasks_path, tasks, tag=active_tag, merge=True)
        tag_state.tag = active_tag
        save_phase_state(phase_state_path, tag_state, merge=True)

    return OperatorResult(
        gate_id=gate.id,
        state="pending",
        restored_task_ids=restored,
        message=f"gate {gate.id} reopened; restored {len(restored)} deferred task(s)",
    )


def _refuse_agent_session(command: str) -> None:
    if agent_session_active():
        raise PhasesOperatorError(
            f"{command} is refused because {AGENT_SESSION_ENV}=1. "
            "Only an operator outside an agent session may decide or reopen a gate."
        )


def _parse_decision(decision: str) -> Decision:
    cleaned = decision.strip().lower()
    if cleaned not in ("continue", "stop"):
        raise PhasesOperatorError(
            f"decision must be continue or stop, got {decision!r}"
        )
    return cleaned  # type: ignore[return-value]


def _clean_note(note: str | None) -> str | None:
    if note is None:
        return None
    stripped = note.strip()
    return stripped or None


def _load_gate(
    project_root: Path,
    gate_id: str,
    tag: str | None,
) -> tuple[PhasesConfig, str, PhaseDefinition, PhaseGate]:
    cleaned_id = gate_id.strip()
    if not cleaned_id:
        raise PhasesOperatorError("gate id must be non-empty")
    try:
        store = TaskStore(project_root)
        active_tag = tag if tag is not None else store.current_tag()
    except TaskStoreError as exc:
        raise PhasesOperatorError(str(exc)) from exc
    try:
        config = load_phases_definitions(project_root, active_tag)
    except PhasesDefinitionError as exc:
        raise PhasesOperatorError(str(exc)) from exc
    if config is None:
        raise PhasesOperatorError(f"no phase definitions for tag {active_tag!r}")
    found = _find_gate(config, cleaned_id)
    if found is None:
        raise PhasesOperatorError(f"gate {cleaned_id!r} is not defined for tag {active_tag!r}")
    return config, active_tag, found[0], found[1]


def _find_gate(
    config: PhasesConfig, gate_id: str
) -> tuple[PhaseDefinition, PhaseGate] | None:
    for phase in config.phases:
        gate = phase.gate
        if gate is not None and gate.id == gate_id:
            return phase, gate
    return None


def _require_gate_runtime(tag_state: PhaseTagState, gate_id: str) -> GateRuntimeState:
    try:
        runtime = tag_state.gates.get(gate_id)
    except PhaseStateError as exc:
        raise PhasesOperatorError(str(exc)) from exc
    if runtime is None:
        runtime = GateRuntimeState()
        tag_state.gates[gate_id] = runtime
    return runtime


def _later_phase_exists(config: PhasesConfig, phase_name: str) -> bool:
    names = ordered_phase_names(config)
    if phase_name not in names:
        return False
    return names.index(phase_name) < len(names) - 1


def _mark_operator_passed(
    runtime: GateRuntimeState,
    *,
    note: str | None,
    replan_pending: bool,
) -> None:
    runtime.state = "passed"
    runtime.waiting_for = None
    runtime.decision = "continue"
    runtime.note = note
    runtime.reason = "operator decision continue"
    runtime.replan = "pending" if replan_pending else None


def _mark_operator_failed(
    runtime: GateRuntimeState,
    *,
    note: str | None,
    deferred: tuple[int, ...],
) -> None:
    runtime.state = "failed"
    runtime.waiting_for = None
    runtime.decision = "stop"
    runtime.note = note
    runtime.reason = "operator decision stop"
    runtime.replan = None
    runtime.deferred_task_ids = deferred


def _mark_reopened(runtime: GateRuntimeState) -> None:
    runtime.state = "pending"
    runtime.waiting_for = None
    runtime.decision = None
    runtime.note = None
    runtime.reason = None
    runtime.replan = None
    runtime.deferred_task_ids = ()
    runtime.exit_code = None


def _restore_deferred_tasks(
    tasks: list[dict[str, Any]],
    deferred_ids: tuple[int, ...],
) -> tuple[int, ...]:
    """Set recorded ids that are still ``deferred`` back to ``pending``."""
    wanted = set(deferred_ids)
    restored: list[int] = []
    for task in tasks:
        task_id = task.get("id")
        if not isinstance(task_id, int) or isinstance(task_id, bool):
            continue
        if task_id not in wanted:
            continue
        if task.get("status") != "deferred":
            continue
        task["status"] = "pending"
        restored.append(task_id)
    return tuple(restored)


__all__ = [
    "AGENT_SESSION_ENV",
    "Decision",
    "OperatorResult",
    "PhasesOperatorError",
    "agent_session_active",
    "decide_gate",
    "reopen_gate",
]
