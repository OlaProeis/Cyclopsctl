"""Assemble prompts for gate and stuck replan agents (no SDK invoke)."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from cyclopsctl.phases.definitions import (
    PhaseDefinition,
    PhasesConfig,
    PhasesDefinitionError,
    load_phases_definitions,
    resolve_phases_json_path,
)
from cyclopsctl.phases.predicates import ordered_phase_names, tasks_in_phase
from cyclopsctl.phases.state import (
    GateRuntimeState,
    PhaseTagState,
    load_phase_state,
    resolve_phase_state_path,
)
from cyclopsctl.config import discover_config_path, load_config_file, parse_cloud_config
from cyclopsctl.tasks.cli import get_next_task
from cyclopsctl.tasks.parse_prd import render_cloud_task_rules
from cyclopsctl.tasks.store import TaskStore

PACKAGE_ROOT = Path(__file__).resolve().parent.parent
REPLAN_GATE_TEMPLATE = PACKAGE_ROOT / "templates" / "replan-gate-prompt.md"
REPLAN_STUCK_TEMPLATE = PACKAGE_ROOT / "templates" / "replan-stuck-prompt.md"

GATE_LOG_TAIL_CHARS = 6_000
_DONE_STATUS = "done"


class ReplanContextError(Exception):
    """Missing phase configuration or invalid replan inputs."""


def _substitute_placeholders(text: str, mapping: dict[str, str]) -> str:
    rendered = text
    for key, value in mapping.items():
        rendered = rendered.replace(f"{{{{{key}}}}}", value)
    return rendered


def _collapse_blank_lines_after_cloud_slot(text: str) -> str:
    while "\n\n\n" in text:
        text = text.replace("\n\n\n", "\n\n")
    return text


_REPLAN_CLOUD_PATCH_NOTE = (
    "In replan patches, an `add` op may set `executor`, `executorReason`, "
    "`needsRepo`, and `resultPath`; an `edit` op may not set those fields."
)


def _cloud_task_rules_for_replan(project_root: Path, tag: str) -> str:
    """Shared cloud marking rules block for gate and stuck replan prompts."""
    from cyclopsctl.prd_capabilities import cloud_config_for_replan

    config_path = discover_config_path(None, project_root)
    file_cfg = load_config_file(config_path)
    cloud = cloud_config_for_replan(
        project_root,
        tag,
        parse_cloud_config({}, file_cfg),
    )
    if not cloud.mark_tasks:
        return ""
    rules = render_cloud_task_rules(cloud.max_tasks)
    return f"{rules}\n\n{_REPLAN_CLOUD_PATCH_NOTE}"


def load_replan_gate_template() -> str:
    if not REPLAN_GATE_TEMPLATE.is_file():
        raise ReplanContextError(f"replan gate template not found: {REPLAN_GATE_TEMPLATE}")
    return REPLAN_GATE_TEMPLATE.read_text(encoding="utf-8")


def load_replan_stuck_template() -> str:
    if not REPLAN_STUCK_TEMPLATE.is_file():
        raise ReplanContextError(
            f"replan stuck template not found: {REPLAN_STUCK_TEMPLATE}"
        )
    return REPLAN_STUCK_TEMPLATE.read_text(encoding="utf-8")


def render_replan_gate_prompt(
    *,
    gate_id: str,
    verdict: str,
    gate_log_tail: str,
    operator_note: str | None,
    evidence_paths: Sequence[str],
    finished_phase_name: str,
    finished_phase_tasks: str,
    target_phase_name: str,
    target_phase_tasks: str,
    later_phase_tasks: str,
    max_new_tasks: int = 10,
    cloud_task_rules: str = "",
) -> str:
    """Render the gate replan template with caller-supplied JSON blocks."""
    note_section = ""
    if operator_note and operator_note.strip():
        note_section = (
            "## Operator note\n\n"
            "The operator attached this note when deciding on the gate "
            "(for replan context only):\n\n"
            f"{operator_note.strip()}\n"
        )
    evidence = (
        "\n".join(f"- `{path}`" for path in evidence_paths)
        if evidence_paths
        else "_(none configured)_"
    )
    tail = gate_log_tail.strip() or "(no gate log captured)"
    rendered = _substitute_placeholders(
        load_replan_gate_template(),
        {
            "GATE_ID": gate_id,
            "VERDICT": verdict.strip() or "(unknown)",
            "GATE_LOG_TAIL": tail,
            "OPERATOR_NOTE_SECTION": note_section,
            "EVIDENCE_PATHS": evidence,
            "FINISHED_PHASE_NAME": finished_phase_name,
            "FINISHED_PHASE_TASKS": finished_phase_tasks,
            "TARGET_PHASE_NAME": target_phase_name,
            "TARGET_PHASE_TASKS": target_phase_tasks,
            "LATER_PHASE_TASKS": later_phase_tasks,
            "MAX_NEW_TASKS": str(max_new_tasks),
            "cloud_task_rules": cloud_task_rules,
        },
    )
    return _collapse_blank_lines_after_cloud_slot(rendered)


def render_replan_stuck_prompt(
    *,
    target_phase_name: str,
    lookup_reason: str,
    target_phase_active_tasks: str,
    target_phase_other_tasks: str,
    later_phase_tasks: str,
    max_new_tasks: int = 10,
    cloud_task_rules: str = "",
) -> str:
    """Render the stuck replan template with caller-supplied JSON blocks."""
    rendered = _substitute_placeholders(
        load_replan_stuck_template(),
        {
            "TARGET_PHASE_NAME": target_phase_name,
            "LOOKUP_REASON": lookup_reason.strip() or "(no runnable task)",
            "TARGET_PHASE_ACTIVE_TASKS": target_phase_active_tasks,
            "TARGET_PHASE_OTHER_TASKS": target_phase_other_tasks,
            "LATER_PHASE_TASKS": later_phase_tasks,
            "MAX_NEW_TASKS": str(max_new_tasks),
            "cloud_task_rules": cloud_task_rules,
        },
    )
    return _collapse_blank_lines_after_cloud_slot(rendered)


def build_gate_replan_context(
    project_root: Path,
    *,
    tag: str,
    finished_phase: str,
    target_phase: str,
    max_new_tasks: int = 10,
) -> str:
    """Load project state and render a gate replan prompt."""
    root = project_root.resolve()
    config, tag_state, tasks = _load_replan_inputs(root, tag=tag)
    finished_def = _phase_by_name(config, finished_phase)
    if finished_def is None:
        raise ReplanContextError(f"unknown finished phase {finished_phase!r}")
    if finished_def.gate is None:
        raise ReplanContextError(
            f"phase {finished_phase!r} has no gate for gate replan context"
        )
    target_def = _phase_by_name(config, target_phase)
    if target_def is None:
        raise ReplanContextError(f"unknown target phase {target_phase!r}")

    gate = tag_state.gate_state(finished_def.gate.id)
    verdict = _format_gate_verdict(gate)
    log_tail = _read_gate_log_tail(root, gate, gate_id=finished_def.gate.id)
    finished_tasks = _json_pretty(
        [_task_id_title_status(t) for t in tasks_in_phase(finished_phase, tasks)]
    )
    target_tasks = _json_pretty(list(tasks_in_phase(target_phase, tasks)))
    later_tasks = _json_pretty(
        _later_phase_summaries(config, tasks, target_phase_name=target_phase)
    )
    cloud_rules = _cloud_task_rules_for_replan(root, tag)
    return render_replan_gate_prompt(
        gate_id=finished_def.gate.id,
        verdict=verdict,
        gate_log_tail=log_tail,
        operator_note=gate.note,
        evidence_paths=finished_def.gate.evidence,
        finished_phase_name=finished_phase,
        finished_phase_tasks=finished_tasks,
        target_phase_name=target_phase,
        target_phase_tasks=target_tasks,
        later_phase_tasks=later_tasks,
        max_new_tasks=max_new_tasks,
        cloud_task_rules=cloud_rules,
    )


def build_stuck_replan_context(
    project_root: Path,
    *,
    tag: str,
    target_phase: str,
    lookup_reason: str | None = None,
    max_new_tasks: int = 10,
) -> str:
    """Load project state and render a stuck replan prompt."""
    root = project_root.resolve()
    config, _tag_state, tasks = _load_replan_inputs(root, tag=tag)
    if _phase_by_name(config, target_phase) is None:
        raise ReplanContextError(f"unknown target phase {target_phase!r}")

    reason = lookup_reason
    if reason is None:
        lookup = get_next_task(root, tag=tag)
        reason = lookup.reason or "no runnable task"

    phase_tasks = tasks_in_phase(target_phase, tasks)
    active = [t for t in phase_tasks if _task_status(t) != _DONE_STATUS]
    settled = [t for t in phase_tasks if _task_status(t) == _DONE_STATUS]

    cloud_rules = _cloud_task_rules_for_replan(root, tag)
    return render_replan_stuck_prompt(
        target_phase_name=target_phase,
        lookup_reason=reason,
        target_phase_active_tasks=_json_pretty(list(active)),
        target_phase_other_tasks=_json_pretty(
            [_task_id_title_status(t) for t in settled]
        ),
        later_phase_tasks=_json_pretty(
            _later_phase_summaries(config, tasks, target_phase_name=target_phase)
        ),
        max_new_tasks=max_new_tasks,
        cloud_task_rules=cloud_rules,
    )


def implementation_templates_exclude_operator_note() -> bool:
    """Bundled implementation handover templates must not mention gate operator notes."""
    names = (
        "current-handover-prompt.md",
        "update-handover-prompt.md",
        "parse-prd-prompt.md",
        "analyze-complexity-prompt.md",
    )
    markers = ("operator note", "OPERATOR_NOTE", "Operator note")
    for name in names:
        path = PACKAGE_ROOT / "templates" / name
        if not path.is_file():
            continue
        lowered = path.read_text(encoding="utf-8").lower()
        if any(marker.lower() in lowered for marker in markers):
            return False
    return True


def _load_replan_inputs(
    project_root: Path,
    *,
    tag: str,
) -> tuple[PhasesConfig, PhaseTagState, list[Mapping[str, Any]]]:
    phases_path = resolve_phases_json_path(project_root)
    if not phases_path.is_file():
        raise ReplanContextError(f"phases definitions not found: {phases_path}")
    try:
        config = load_phases_definitions(project_root, tag=tag)
    except PhasesDefinitionError as exc:
        raise ReplanContextError(str(exc)) from exc
    if config is None:
        raise ReplanContextError(f"tag {tag!r} has no phased configuration")
    phase_state_path = resolve_phase_state_path(project_root)
    tag_state = load_phase_state(phase_state_path, tag)
    store = TaskStore(project_root)
    tasks = store.load_tag_tasks(tag)
    task_maps: list[Mapping[str, Any]] = [t for t in tasks if isinstance(t, dict)]
    return config, tag_state, task_maps


def _phase_by_name(config: PhasesConfig, name: str) -> PhaseDefinition | None:
    for phase in config.phases:
        if phase.name == name:
            return phase
    return None


def _phase_index(config: PhasesConfig, phase_name: str) -> int:
    names = ordered_phase_names(config)
    try:
        return names.index(phase_name)
    except ValueError as exc:
        raise ReplanContextError(f"phase {phase_name!r} not in definitions") from exc


def _task_status(task: Mapping[str, Any]) -> str:
    status = task.get("status")
    if isinstance(status, str) and status.strip():
        return status.strip()
    return ""


def _task_id_title_status(task: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "id": task.get("id"),
        "title": task.get("title"),
        "status": task.get("status"),
    }


def _later_phase_summaries(
    config: PhasesConfig,
    tasks: Sequence[Mapping[str, Any]],
    *,
    target_phase_name: str,
) -> list[dict[str, Any]]:
    index = _phase_index(config, target_phase_name)
    names = ordered_phase_names(config)
    later = set(names[index + 1 :])
    summaries: list[dict[str, Any]] = []
    for task in tasks:
        phase = task.get("phase")
        if isinstance(phase, str) and phase.strip() in later:
            summaries.append(
                {
                    "id": task.get("id"),
                    "title": task.get("title"),
                    "phase": phase.strip(),
                }
            )
    summaries.sort(key=lambda row: (str(row.get("phase")), _numeric_sort_key(row.get("id"))))
    return summaries


def _numeric_sort_key(value: Any) -> int:
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return 0


def _json_pretty(data: Any) -> str:
    return json.dumps(data, indent=2, ensure_ascii=False)


def _format_gate_verdict(gate: GateRuntimeState) -> str:
    parts = [f"state={gate.state}"]
    if gate.reason:
        parts.append(f"reason={gate.reason}")
    if gate.decision:
        parts.append(f"decision={gate.decision}")
    if gate.exit_code is not None:
        parts.append(f"exit_code={gate.exit_code}")
    return ", ".join(parts)


def _read_gate_log_tail(
    project_root: Path,
    gate: GateRuntimeState,
    *,
    gate_id: str,
) -> str:
    candidates: list[Path] = []
    if gate.log_path:
        candidates.append((project_root / gate.log_path).resolve())
    log_dir = project_root / ".cyclopsctl" / "logs"
    if log_dir.is_dir():
        candidates.extend(sorted(log_dir.glob(f"gate-{gate_id}-*.log")))
    seen: set[Path] = set()
    for path in reversed(candidates):
        if path in seen or not path.is_file():
            continue
        seen.add(path)
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if text.strip():
            return text[-GATE_LOG_TAIL_CHARS:]
    return ""


__all__ = [
    "ReplanContextError",
    "build_gate_replan_context",
    "build_stuck_replan_context",
    "implementation_templates_exclude_operator_note",
    "load_replan_gate_template",
    "load_replan_stuck_template",
    "render_replan_gate_prompt",
    "render_replan_stuck_prompt",
]