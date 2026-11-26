"""Validate task ``phase`` fields and cross-phase dependencies against ``PhasesConfig``."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from dataclasses import dataclass

from cyclopsctl.phases.definitions import PhasesConfig
from cyclopsctl.phases.predicates import ordered_phase_names


@dataclass(frozen=True)
class CrossPhaseDependency:
    task_id: int
    depends_on_task_id: int
    task_phase: str
    depends_on_phase: str
    tag: str

    @property
    def message(self) -> str:
        return (
            f"tag {self.tag!r}: task {self.task_id} depends on task {self.depends_on_task_id} "
            f"in later phase {self.depends_on_phase!r}"
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "taskId": self.task_id,
            "dependsOnTaskId": self.depends_on_task_id,
            "taskPhase": self.task_phase,
            "dependsOnPhase": self.depends_on_phase,
        }


def _coerce_task_id(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.isdigit():
        return int(value)
    return None


def _task_phase_name(task: Mapping[str, Any]) -> str | None:
    phase = task.get("phase")
    if not isinstance(phase, str):
        return None
    stripped = phase.strip()
    return stripped or None


def cross_phase_dependencies(
    phases_config: PhasesConfig,
    tasks: Sequence[Mapping[str, Any]],
) -> list[CrossPhaseDependency]:
    """Return dependency edges that point from a task to a later phase."""
    tag = phases_config.tag
    name_to_index = {
        name: index for index, name in enumerate(ordered_phase_names(phases_config))
    }
    violations: list[CrossPhaseDependency] = []

    by_id: dict[int, Mapping[str, Any]] = {}
    for task in tasks:
        task_id = _coerce_task_id(task.get("id"))
        if task_id is not None:
            by_id[task_id] = task

    for task in tasks:
        task_id = _coerce_task_id(task.get("id"))
        if task_id is None:
            continue
        source_phase = _task_phase_name(task)
        if source_phase is None:
            source_idx = -1
            source_phase_label = ""
        elif source_phase not in name_to_index:
            continue
        else:
            source_idx = name_to_index[source_phase]
            source_phase_label = source_phase

        dependencies = task.get("dependencies")
        if dependencies is None:
            dependencies = []
        if not isinstance(dependencies, list):
            continue

        for raw_dep in dependencies:
            dep_id = _coerce_task_id(raw_dep)
            if dep_id is None:
                continue
            dep_task = by_id.get(dep_id)
            if dep_task is None:
                continue
            dep_phase = _task_phase_name(dep_task)
            if dep_phase is None or dep_phase not in name_to_index:
                continue
            dep_idx = name_to_index[dep_phase]
            if dep_idx > source_idx:
                violations.append(
                    CrossPhaseDependency(
                        task_id=task_id,
                        depends_on_task_id=dep_id,
                        task_phase=source_phase_label or "(unphased)",
                        depends_on_phase=dep_phase,
                        tag=tag,
                    )
                )
    return violations


def validate_phased_tasks(
    phases_config: PhasesConfig,
    tasks: Sequence[Mapping[str, Any]],
) -> list[str]:
    """Return human-readable errors for phased queue violations (empty when valid)."""
    tag = phases_config.tag
    name_to_index = {
        name: index for index, name in enumerate(ordered_phase_names(phases_config))
    }
    errors: list[str] = []

    for task in tasks:
        task_id = _coerce_task_id(task.get("id"))
        if task_id is None:
            continue
        phase_name = _task_phase_name(task)
        if phase_name is None:
            continue
        if phase_name not in name_to_index:
            errors.append(f"tag {tag!r}: task {task_id}: unknown phase {phase_name!r}")

    for entry in cross_phase_dependencies(phases_config, tasks):
        errors.append(entry.message)

    return errors