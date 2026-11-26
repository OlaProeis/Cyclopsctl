"""Build operator-facing phase / gate status snapshots for ``cyclopsctl phases status``."""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from cyclopsctl.phases.definitions import (
    PhasesConfig,
    PhasesDefinitionError,
    load_phases_definitions,
)
from cyclopsctl.phases.predicates import (
    ordered_phase_names,
    skipped_task_ids,
    tasks_in_phase,
)
from cyclopsctl.phases.state import (
    GateRuntimeState,
    PhaseTagState,
    load_phase_state,
    resolve_phase_state_path,
)
from cyclopsctl.phases.validation import (
    cross_phase_dependencies,
    validate_phased_tasks,
)
from cyclopsctl.tasks.store import TaskStore, TaskStoreError


class PhasesStatusError(Exception):
    """User-facing error while building a phases status report."""


@dataclass(frozen=True)
class GateStatusView:
    id: str
    state: str
    reason: str | None
    waiting_for: str | None
    replan: str | None
    skipped_task_ids: tuple[int, ...]
    deferred_task_ids: tuple[int, ...]

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {"id": self.id, "state": self.state}
        if self.reason is not None:
            payload["reason"] = self.reason
        if self.waiting_for is not None:
            payload["waitingFor"] = self.waiting_for
        if self.replan is not None:
            payload["replan"] = self.replan
        if self.skipped_task_ids:
            payload["skippedTaskIds"] = list(self.skipped_task_ids)
        if self.deferred_task_ids:
            payload["deferredTaskIds"] = list(self.deferred_task_ids)
        return payload


@dataclass(frozen=True)
class PhaseStatusView:
    name: str
    task_counts: dict[str, int]
    stuck_replans: int
    skipped_task_ids: tuple[int, ...]
    gate: GateStatusView | None

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "name": self.name,
            "taskCounts": dict(sorted(self.task_counts.items())),
        }
        if self.stuck_replans:
            payload["stuckReplans"] = self.stuck_replans
        if self.skipped_task_ids:
            payload["skippedTaskIds"] = list(self.skipped_task_ids)
        if self.gate is not None:
            payload["gate"] = self.gate.to_dict()
        return payload


@dataclass
class PhasesStatusReport:
    tag: str
    phased: bool
    phases: list[PhaseStatusView] = field(default_factory=list)
    definition_errors: list[str] = field(default_factory=list)
    task_validation_errors: list[str] = field(default_factory=list)
    cross_phase_dependencies: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "tag": self.tag,
            "phased": self.phased,
        }
        if self.phases:
            payload["phases"] = [phase.to_dict() for phase in self.phases]
        if self.definition_errors:
            payload["definitionErrors"] = list(self.definition_errors)
        if self.task_validation_errors:
            payload["taskValidationErrors"] = list(self.task_validation_errors)
        if self.cross_phase_dependencies:
            payload["crossPhaseDependencies"] = list(self.cross_phase_dependencies)
        return payload


def _task_counts_for_phase(phase_name: str, tasks: Sequence[Mapping[str, Any]]) -> dict[str, int]:
    counts: Counter[str] = Counter()
    for task in tasks_in_phase(phase_name, tasks):
        status = task.get("status")
        if isinstance(status, str) and status.strip():
            counts[status.strip()] += 1
        else:
            counts["(unset)"] += 1
    return dict(counts)


def _gate_view(gate_id: str, runtime: GateRuntimeState) -> GateStatusView:
    return GateStatusView(
        id=gate_id,
        state=runtime.state,
        reason=runtime.reason,
        waiting_for=runtime.waiting_for,
        replan=runtime.replan,
        skipped_task_ids=runtime.skipped_task_ids,
        deferred_task_ids=runtime.deferred_task_ids,
    )


def _phase_skipped_ids(
    phase_name: str,
    tasks: Sequence[Mapping[str, Any]],
    gate: GateRuntimeState | None,
) -> tuple[int, ...]:
    if gate is not None and gate.skipped_task_ids:
        return gate.skipped_task_ids
    return skipped_task_ids(phase_name, tasks)


def build_phases_status_report(
    project_root: Path,
    *,
    tag: str | None = None,
) -> PhasesStatusReport:
    """Assemble phase order, gates, counters, and validation messages for one tag."""
    root = project_root.resolve()
    try:
        store = TaskStore(root)
        active_tag = tag if tag is not None else store.current_tag()
        tasks = store.load_tag_tasks(active_tag)
    except TaskStoreError as exc:
        raise PhasesStatusError(str(exc)) from exc

    report = PhasesStatusReport(tag=active_tag, phased=False)

    try:
        phases_config = load_phases_definitions(root, active_tag)
    except PhasesDefinitionError as exc:
        report.definition_errors = [str(exc)]
        return report

    if phases_config is None:
        return report

    report.phased = True
    tag_state = load_phase_state(resolve_phase_state_path(root), active_tag)

    for phase_def in phases_config.phases:
        gate_view: GateStatusView | None = None
        runtime: GateRuntimeState | None = None
        if phase_def.gate is not None:
            runtime = tag_state.gate_state(phase_def.gate.id)
            gate_view = _gate_view(phase_def.gate.id, runtime)

        stuck = tag_state.phases.get(phase_def.name)
        stuck_count = stuck.stuck_replans if stuck is not None else 0
        phase_skipped = _phase_skipped_ids(
            phase_def.name,
            tasks,
            runtime if phase_def.gate is not None else None,
        )
        report.phases.append(
            PhaseStatusView(
                name=phase_def.name,
                task_counts=_task_counts_for_phase(phase_def.name, tasks),
                stuck_replans=stuck_count,
                skipped_task_ids=phase_skipped,
                gate=gate_view,
            )
        )

    cross = cross_phase_dependencies(phases_config, tasks)
    report.cross_phase_dependencies = [entry.to_dict() for entry in cross]

    task_errors = validate_phased_tasks(phases_config, tasks)
    cross_messages = {entry.message for entry in cross}
    report.task_validation_errors = [err for err in task_errors if err not in cross_messages]

    return report


def format_phases_status_plain(report: PhasesStatusReport) -> str:
    """Render a human-readable status report."""
    lines: list[str] = [f"Tag: {report.tag!r}"]
    if not report.phased:
        if report.definition_errors:
            lines.append("Phases definitions could not be loaded:")
            lines.extend(f"  - {err}" for err in report.definition_errors)
            return "\n".join(lines)
        lines.append("No phase definitions for this tag (non-phased).")
        return "\n".join(lines)

    if report.definition_errors:
        lines.append("Definition errors:")
        lines.extend(f"  - {err}" for err in report.definition_errors)

    lines.append("Phases (in order):")
    for phase in report.phases:
        counts = ", ".join(f"{status}={count}" for status, count in sorted(phase.task_counts.items()))
        if not counts:
            counts = "(no tasks)"
        line = f"  {phase.name}: tasks {counts}"
        if phase.stuck_replans:
            line += f"; stuckReplans={phase.stuck_replans}"
        if phase.skipped_task_ids:
            ids = ", ".join(str(task_id) for task_id in phase.skipped_task_ids)
            line += f"; skippedTaskIds=[{ids}]"
        if phase.gate is not None:
            gate = phase.gate
            line += f"; gate {gate.id} state={gate.state}"
            if gate.reason:
                line += f" reason={gate.reason!r}"
            if gate.waiting_for:
                line += f" waitingFor={gate.waiting_for!r}"
            if gate.replan:
                line += f" replan={gate.replan!r}"
        lines.append(line)

    if report.task_validation_errors:
        lines.append("Task validation errors:")
        lines.extend(f"  - {err}" for err in report.task_validation_errors)

    if report.cross_phase_dependencies:
        lines.append("Cross-phase dependencies (tasks that can never run):")
        for entry in report.cross_phase_dependencies:
            lines.append(
                "  - "
                f"task {entry['taskId']} ({entry['taskPhase']!r}) "
                f"depends on task {entry['dependsOnTaskId']} "
                f"in later phase {entry['dependsOnPhase']!r}"
            )

    return "\n".join(lines)


__all__ = [
    "PhasesStatusError",
    "PhasesStatusReport",
    "build_phases_status_report",
    "format_phases_status_plain",
]