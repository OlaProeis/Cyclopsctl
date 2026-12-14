"""Build Math-shaped phased queue trees for acceptance tests (not G:\\DEV\\Math)."""

from __future__ import annotations

import json
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from cyclopsctl.phases.definitions import (
    PhasesConfig,
    load_phases_definitions,
    resolve_phases_json_path,
)
from cyclopsctl.phases.state import load_phase_state, resolve_phase_state_path
from cyclopsctl.tasks.store import save_tag_tasks

MATH_PHASE_NAMES: tuple[str, ...] = ("orient", "calibrate", "discover", "close")
MATH_PHASE_COUNTS: dict[str, int] = {
    "orient": 41,
    "calibrate": 36,
    "discover": 24,
    "close": 14,
}
MATH_TASK_TOTAL = sum(MATH_PHASE_COUNTS.values())
DEFAULT_TAG = "master"
GATE_BY_PHASE: dict[str, str] = {
    "orient": "G0",
    "calibrate": "G1",
    "discover": "G2",
}


@dataclass(frozen=True)
class GateScriptHooks:
    """Fake gate scripts and per-gate ``phases.json`` fields for acceptance scenarios."""

    g0_exit_code: int = 0
    g1_exit_code: int = 0
    g2_exit_code: int = 0
    g0_human: bool = False
    g1_human: bool = False
    g2_human: bool = False
    g0_replan: bool = True
    g1_replan: bool = True
    g2_replan: bool = True
    extra_mechanical: Mapping[str, str] = field(default_factory=dict)

    def exit_code_for(self, gate_id: str) -> int:
        return {
            "G0": self.g0_exit_code,
            "G1": self.g1_exit_code,
            "G2": self.g2_exit_code,
        }.get(gate_id, 0)

    def human_for(self, gate_id: str) -> bool:
        return {
            "G0": self.g0_human,
            "G1": self.g1_human,
            "G2": self.g2_human,
        }.get(gate_id, False)

    def replan_for(self, gate_id: str) -> bool:
        return {
            "G0": self.g0_replan,
            "G1": self.g1_replan,
            "G2": self.g2_replan,
        }.get(gate_id, True)

    def mechanical_command(self, gate_id: str, *, script_rel: str) -> str:
        override = self.extra_mechanical.get(gate_id)
        if override is not None:
            return override
        return f'"{sys.executable}" {script_rel}'


@dataclass(frozen=True)
class PhasedMathQueueFixture:
    """Paths and data for a Math-shaped queue written under ``project_root``."""

    project_root: Path
    tag: str
    tasks: tuple[dict[str, Any], ...]
    gate_script_paths: dict[str, Path]


def phase_name_for_task_id(task_id: int) -> str:
    """Return the phase name for a 1-based task id in the default layout."""
    if task_id < 1 or task_id > MATH_TASK_TOTAL:
        raise ValueError(f"task id {task_id} outside 1..{MATH_TASK_TOTAL}")
    offset = 0
    for name in MATH_PHASE_NAMES:
        count = MATH_PHASE_COUNTS[name]
        if task_id <= offset + count:
            return name
        offset += count
    raise ValueError(f"task id {task_id} has no phase")


def build_math_shaped_tasks(
    *,
    status: str = "pending",
    mutate: Callable[[list[dict[str, Any]]], None] | None = None,
) -> list[dict[str, Any]]:
    """Return ~115 tasks: linear chains per phase, first task of each phase after orient links back."""
    tasks: list[dict[str, Any]] = []
    next_id = 1
    previous_id: int | None = None
    for phase in MATH_PHASE_NAMES:
        count = MATH_PHASE_COUNTS[phase]
        for index in range(count):
            deps: list[int] = []
            if index == 0 and previous_id is not None:
                deps.append(previous_id)
            elif index > 0:
                deps.append(next_id - 1)
            tasks.append(
                {
                    "id": next_id,
                    "title": f"{phase} task {index + 1}",
                    "status": status,
                    "dependencies": deps,
                    "phase": phase,
                    "modelTier": "low",
                }
            )
            previous_id = next_id
            next_id += 1
    if mutate is not None:
        mutate(tasks)
    return tasks


def count_tasks_by_phase(tasks: Sequence[Mapping[str, Any]]) -> dict[str, int]:
    counts = {name: 0 for name in MATH_PHASE_NAMES}
    for task in tasks:
        phase = task.get("phase")
        if isinstance(phase, str) and phase in counts:
            counts[phase] += 1
    return counts


def build_phases_document(
    tag: str,
    hooks: GateScriptHooks,
) -> dict[str, Any]:
    """Default Math-shaped ``phases.json`` with G0–G2 mechanical hooks."""
    phase_entries: list[dict[str, Any]] = []
    for phase in MATH_PHASE_NAMES:
        entry: dict[str, Any] = {"name": phase}
        gate_id = GATE_BY_PHASE.get(phase)
        if gate_id is not None:
            script_rel = f"scripts/gate_{gate_id.lower()}.py"
            gate: dict[str, Any] = {
                "id": gate_id,
                "mechanical": hooks.mechanical_command(gate_id, script_rel=script_rel),
                "human": hooks.human_for(gate_id),
                "replan": hooks.replan_for(gate_id),
            }
            entry["gate"] = gate
        phase_entries.append(entry)
    return {tag: {"phases": phase_entries}}


def write_gate_scripts(
    project_root: Path,
    hooks: GateScriptHooks,
) -> dict[str, Path]:
    """Write ``scripts/gate_g0.py`` … ``gate_g2.py`` with configured exit codes."""
    scripts_dir = project_root / "scripts"
    scripts_dir.mkdir(parents=True, exist_ok=True)
    paths: dict[str, Path] = {}
    for gate_id in ("G0", "G1", "G2"):
        path = scripts_dir / f"gate_{gate_id.lower()}.py"
        code = hooks.exit_code_for(gate_id)
        path.write_text(
            f"import sys\nsys.exit({code})\n",
            encoding="utf-8",
        )
        paths[gate_id] = path
    return paths


def write_empty_phase_state(project_root: Path) -> Path:
    path = resolve_phase_state_path(project_root)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{}\n", encoding="utf-8")
    return path


def install_phased_math_queue(
    project_root: Path,
    *,
    tag: str = DEFAULT_TAG,
    hooks: GateScriptHooks | None = None,
    mutate_tasks: Callable[[list[dict[str, Any]]], None] | None = None,
    task_status: str = "pending",
) -> PhasedMathQueueFixture:
    """Write tasks, phases.json, empty phase-state.json, and fake gate scripts under ``project_root``."""
    project_root = project_root.resolve()
    project_root.mkdir(parents=True, exist_ok=True)
    resolved_hooks = hooks or GateScriptHooks()

    tasks = build_math_shaped_tasks(status=task_status, mutate=mutate_tasks)
    tasks_path = project_root / ".cyclopsctl" / "tasks" / "tasks.json"
    tasks_path.parent.mkdir(parents=True, exist_ok=True)
    save_tag_tasks(tasks_path, tasks, tag=tag, merge=False)

    phases_path = resolve_phases_json_path(project_root)
    phases_path.parent.mkdir(parents=True, exist_ok=True)
    phases_path.write_text(
        json.dumps(build_phases_document(tag, resolved_hooks), indent=2) + "\n",
        encoding="utf-8",
    )

    write_empty_phase_state(project_root)
    gate_paths = write_gate_scripts(project_root, resolved_hooks)

    return PhasedMathQueueFixture(
        project_root=project_root,
        tag=tag,
        tasks=tuple(tasks),
        gate_script_paths=gate_paths,
    )


def load_installed_phases_config(project_root: Path, tag: str = DEFAULT_TAG) -> PhasesConfig:
    config = load_phases_definitions(project_root, tag)
    if config is None:
        raise AssertionError(f"phases.json missing or tag {tag!r} not found under {project_root}")
    return config


def load_installed_phase_state(project_root: Path, tag: str = DEFAULT_TAG):
    return load_phase_state(resolve_phase_state_path(project_root), tag)