"""Phase-aware task eligibility for every selection path."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from cyclopsctl.phases.definitions import PhaseDefinition, PhasesConfig
from cyclopsctl.phases.predicates import (
    PhaseQueueHold,
    current_phase_name,
    deferred_in_closed_phases,
    open_phase_names,
    ordered_phase_names,
    phase_queue_hold,
)
from cyclopsctl.phases.state import PhaseTagState
from cyclopsctl.tasks.cli import DEPENDENCY_SATISFIED_STATUSES


@dataclass(frozen=True)
class PhasesContext:
    """Loaded phase definitions and runtime gate state for a tag."""

    config: PhasesConfig | None
    tag_state: PhaseTagState | None = None


@dataclass(frozen=True)
class EligibilityCandidate:
    """Task and stores needed for eligibility diagnostics."""

    task: Mapping[str, Any]
    tasks_by_id: Mapping[str, Mapping[str, Any]]
    phases_ctx: PhasesContext | None = None


def _task_status(task: Mapping[str, Any]) -> str | None:
    status = task.get("status")
    if isinstance(status, str) and status.strip():
        return status.strip()
    return None


def _dependencies(task: Mapping[str, Any]) -> tuple[str, ...]:
    deps = task.get("dependencies", [])
    if deps is None:
        return ()
    if not isinstance(deps, list):
        return ()
    return tuple(str(dep) for dep in deps)


def _task_phase(task: Mapping[str, Any]) -> str | None:
    raw = task.get("phase")
    if isinstance(raw, str) and raw.strip():
        return raw.strip()
    return None


def dependencies_satisfied(
    task: Mapping[str, Any],
    *,
    tasks_by_id: Mapping[str, Mapping[str, Any]],
) -> bool:
    """True when every dependency is ``done`` or ``cancelled``."""
    for dep in _dependencies(task):
        dep_task = tasks_by_id.get(dep)
        if dep_task is None:
            return False
        status = _task_status(dep_task)
        if status not in DEPENDENCY_SATISFIED_STATUSES:
            return False
    return True


def _unsatisfied_dependency_parts(
    task: Mapping[str, Any],
    *,
    tasks_by_id: Mapping[str, Mapping[str, Any]],
) -> list[str]:
    parts: list[str] = []
    for dep in _dependencies(task):
        dep_task = tasks_by_id.get(dep)
        if dep_task is None:
            parts.append(f"{dep} (missing)")
            continue
        status = _task_status(dep_task)
        if status not in DEPENDENCY_SATISFIED_STATUSES:
            parts.append(f"{dep} ({status})")
    return parts


def _phase_index(config: PhasesConfig, phase_name: str) -> int | None:
    names = ordered_phase_names(config)
    try:
        return names.index(phase_name)
    except ValueError:
        return None


def _phase_by_name(config: PhasesConfig, phase_name: str) -> PhaseDefinition | None:
    for phase in config.phases:
        if phase.name == phase_name:
            return phase
    return None


def _gate_block_message(
    config: PhasesConfig,
    tag_state: PhaseTagState,
    *,
    task_phase: str,
) -> str | None:
    current = current_phase_name(config, tag_state)
    if current is None:
        return None
    current_def = _phase_by_name(config, current)
    if current_def is None or current_def.gate is None:
        return None
    gate = tag_state.gate_state(current_def.gate.id)
    return f"phase {task_phase!r} waits on gate {current_def.gate.id} ({gate.state})"


def phase_is_open(
    task: Mapping[str, Any],
    phases_ctx: PhasesContext | None,
) -> bool:
    """True when the task has no ``phase`` or its phase is in the open set."""
    phase_name = _task_phase(task)
    if phase_name is None:
        return True
    if phases_ctx is None or phases_ctx.config is None:
        return True
    config = phases_ctx.config
    tag_state = phases_ctx.tag_state or PhaseTagState(tag=config.tag)
    if _phase_index(config, phase_name) is None:
        return False
    return phase_name in open_phase_names(config, tag_state)


def task_eligible(
    task: Mapping[str, Any],
    tasks_by_id: Mapping[str, Mapping[str, Any]],
    phases_ctx: PhasesContext | None,
) -> bool:
    """Dependency satisfaction and, when phased, open-phase rules."""
    if not dependencies_satisfied(task, tasks_by_id=tasks_by_id):
        return False
    return phase_is_open(task, phases_ctx)


def eligibility_block_reason(candidate: EligibilityCandidate) -> str | None:
    """Human-readable reason when ``task_eligible`` is false; ``None`` when eligible."""
    task = candidate.task
    tasks_by_id = candidate.tasks_by_id
    phases_ctx = candidate.phases_ctx

    if not dependencies_satisfied(task, tasks_by_id=tasks_by_id):
        blockers = _unsatisfied_dependency_parts(task, tasks_by_id=tasks_by_id)
        if blockers:
            return "dependencies not satisfied: " + ", ".join(blockers)
        return "dependencies not satisfied"

    if not phase_is_open(task, phases_ctx):
        phase_name = _task_phase(task)
        if phase_name is None:
            return "phase closed"
        if phases_ctx is not None and phases_ctx.config is not None:
            tag_state = phases_ctx.tag_state or PhaseTagState(tag=phases_ctx.config.tag)
            gate_reason = _gate_block_message(
                phases_ctx.config,
                tag_state,
                task_phase=phase_name,
            )
            if gate_reason is not None:
                return gate_reason
            return f"phase {phase_name!r} is not open"
        return f"phase {phase_name!r} is not open"

    return None


def load_phase_queue_hold(project_root: Path, tag: str | None) -> PhaseQueueHold | None:
    """Current-phase gate hold for ``tag``, or ``None`` when the tag is unphased.

    A hold means the queue is not finished: ``empty_queue`` stays false and the
    handover must name this gate instead of claiming completion. Deferred tasks
    in closed phases are the same condition (they only exist while a gate holds).
    """
    from cyclopsctl.phases.definitions import load_phases_definitions
    from cyclopsctl.phases.state import load_phase_state, resolve_phase_state_path
    from cyclopsctl.tasks.store import DEFAULT_TAG, TaskStore, TaskStoreError

    resolved = project_root.resolve()
    active = (tag or "").strip()
    if not active:
        try:
            active = TaskStore(resolved).current_tag()
        except (TaskStoreError, OSError):
            active = DEFAULT_TAG
    try:
        config = load_phases_definitions(resolved, active)
    except OSError:
        return None
    if config is None:
        return None
    try:
        tag_state = load_phase_state(resolve_phase_state_path(resolved), active)
    except OSError:
        return None
    hold = phase_queue_hold(config, tag_state)
    if hold is not None:
        return hold
    # Deferred tasks in later phases only exist while a gate is uncleared.
    # If the gate record and the task list disagree, still refuse completion.
    try:
        tasks = TaskStore(resolved).load_tag_tasks(active)
    except (TaskStoreError, OSError, ValueError):
        return None
    if deferred_in_closed_phases(config, tag_state, tasks):
        return phase_queue_hold(config, tag_state)
    return None


__all__ = [
    "EligibilityCandidate",
    "PhasesContext",
    "dependencies_satisfied",
    "eligibility_block_reason",
    "load_phase_queue_hold",
    "phase_is_open",
    "task_eligible",
]