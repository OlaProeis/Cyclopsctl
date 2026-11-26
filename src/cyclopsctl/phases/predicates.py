"""Pure predicates over phase definitions, tasks, and runtime gate state."""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from cyclopsctl.phases.definitions import PhaseDefinition, PhasesConfig
from cyclopsctl.phases.state import GateRuntimeState, PhaseTagState

_ACTIVE_STATUSES = frozenset({"pending", "in-progress"})
_TERMINAL_COMPLETE_STATUSES = frozenset({"done", "cancelled"})


def ordered_phase_names(config: PhasesConfig) -> tuple[str, ...]:
    """Return phase names in definition order."""
    return tuple(phase.name for phase in config.phases)


def gate_is_cleared(gate: GateRuntimeState) -> bool:
    """True when the gate passed and its replan is not ``pending``."""
    if gate.state != "passed":
        return False
    return gate.replan != "pending"


def phase_gate_is_cleared(
    phase: PhaseDefinition,
    tag_state: PhaseTagState,
) -> bool:
    """True when the phase has no gate or its gate is cleared."""
    if phase.gate is None:
        return True
    return gate_is_cleared(tag_state.gate_state(phase.gate.id))


@dataclass(frozen=True)
class PhaseQueueHold:
    """Current phase whose gate is not cleared, so the queue is not finished."""

    phase_name: str
    gate_id: str
    gate_state: str
    replan: str | None = None

    def state_label(self) -> str:
        """Gate state text safe to put in a handover status line."""
        if self.gate_state == "passed" and self.replan == "pending":
            return "passed, replan pending"
        return self.gate_state


def phase_queue_hold(
    config: PhasesConfig,
    tag_state: PhaseTagState,
) -> PhaseQueueHold | None:
    """Hold for the first uncleared gate, or ``None`` when no phase is current."""
    name = current_phase_name(config, tag_state)
    if name is None:
        return None
    phase = next((item for item in config.phases if item.name == name), None)
    if phase is None or phase.gate is None:
        return None
    gate = tag_state.gate_state(phase.gate.id)
    return PhaseQueueHold(
        phase_name=phase.name,
        gate_id=phase.gate.id,
        gate_state=gate.state,
        replan=gate.replan,
    )


def deferred_in_closed_phases(
    config: PhasesConfig,
    tag_state: PhaseTagState,
    tasks: Sequence[Mapping[str, Any]],
) -> tuple[int, ...]:
    """Deferred task ids whose phase is outside the open set."""
    open_names = open_phase_names(config, tag_state)
    ids: list[int] = []
    for task in tasks:
        status = task.get("status")
        if not isinstance(status, str) or status.strip() != "deferred":
            continue
        raw_phase = task.get("phase")
        if not isinstance(raw_phase, str) or not raw_phase.strip():
            continue
        if raw_phase.strip() in open_names:
            continue
        task_id = _task_id(task)
        if task_id is not None:
            ids.append(task_id)
    return tuple(ids)


def current_phase_name(
    config: PhasesConfig,
    tag_state: PhaseTagState,
) -> str | None:
    """First phase in order whose gate exists and is not cleared, else ``None``."""
    for phase in config.phases:
        if phase.gate is None:
            continue
        if not phase_gate_is_cleared(phase, tag_state):
            return phase.name
    return None


def open_phase_names(
    config: PhasesConfig,
    tag_state: PhaseTagState,
) -> frozenset[str]:
    """Current phase and every earlier phase; all phases when there is no current."""
    names = ordered_phase_names(config)
    current = current_phase_name(config, tag_state)
    if current is None:
        return frozenset(names)
    index = names.index(current)
    return frozenset(names[: index + 1])


def tasks_in_phase(
    phase_name: str,
    tasks: Sequence[Mapping[str, Any]],
) -> tuple[Mapping[str, Any], ...]:
    """Tasks whose optional ``phase`` field matches ``phase_name``."""
    matched: list[Mapping[str, Any]] = []
    for task in tasks:
        raw_phase = task.get("phase")
        if isinstance(raw_phase, str) and raw_phase.strip() == phase_name:
            matched.append(task)
    return tuple(matched)


def phase_has_held_task(
    phase_name: str,
    tasks: Sequence[Mapping[str, Any]],
    held_ids: Collection[int] | None,
) -> bool:
    """True when a task in the phase is in the run's in-memory held set."""
    if not held_ids:
        return False
    held = {task_id for task_id in held_ids if isinstance(task_id, int)}
    if not held:
        return False
    for task in tasks_in_phase(phase_name, tasks):
        task_id = _task_id(task)
        if task_id is not None and task_id in held:
            return True
    return False


def phase_settled(
    phase_name: str,
    tasks: Sequence[Mapping[str, Any]],
    *,
    held_ids: Collection[int] | None = None,
) -> bool:
    """No ``pending``, ``in-progress``, or held task remains in the phase."""
    if phase_has_held_task(phase_name, tasks, held_ids):
        return False
    for task in tasks_in_phase(phase_name, tasks):
        status = task.get("status")
        if isinstance(status, str) and status in _ACTIVE_STATUSES:
            return False
    return True


def phase_complete(
    phase_name: str,
    tasks: Sequence[Mapping[str, Any]],
    *,
    held_ids: Collection[int] | None = None,
) -> bool:
    """Every task in the phase is ``done`` or ``cancelled``, and none are held."""
    phase_tasks = tasks_in_phase(phase_name, tasks)
    if phase_has_held_task(phase_name, tasks, held_ids):
        return False
    if not phase_tasks:
        return True
    for task in phase_tasks:
        status = task.get("status")
        if not isinstance(status, str) or status not in _TERMINAL_COMPLETE_STATUSES:
            return False
    return True


def _task_id(task: Mapping[str, Any]) -> int | None:
    raw = task.get("id")
    if isinstance(raw, int) and not isinstance(raw, bool):
        return raw
    return None


def skipped_task_ids(
    phase_name: str,
    tasks: Sequence[Mapping[str, Any]],
) -> tuple[int, ...]:
    """Task ids skipped in a settled phase (not ``done`` / ``cancelled``)."""
    if not phase_settled(phase_name, tasks):
        return ()
    ids: list[int] = []
    for task in tasks_in_phase(phase_name, tasks):
        status = task.get("status")
        if isinstance(status, str) and status in _TERMINAL_COMPLETE_STATUSES:
            continue
        task_id = _task_id(task)
        if task_id is not None:
            ids.append(task_id)
    return tuple(ids)


__all__ = [
    "PhaseQueueHold",
    "current_phase_name",
    "deferred_in_closed_phases",
    "gate_is_cleared",
    "open_phase_names",
    "ordered_phase_names",
    "phase_complete",
    "phase_has_held_task",
    "phase_gate_is_cleared",
    "phase_queue_hold",
    "phase_settled",
    "skipped_task_ids",
    "tasks_in_phase",
]