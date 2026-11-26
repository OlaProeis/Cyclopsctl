"""Queue completion must stay unset while a phase gate still holds work."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Literal

from cyclopsctl.bootstrap import write_next_handover
from cyclopsctl.config import build_run_config
from cyclopsctl.loop import run_cycles
from cyclopsctl.models import COMPOSER_MODEL_ID, ModelCapabilities
from cyclopsctl.phases.definitions import resolve_phases_json_path
from cyclopsctl.phases.state import (
    GateRuntimeState,
    PhaseTagState,
    resolve_phase_state_path,
    save_phase_state,
)
from cyclopsctl.routing import ComplexityReport, ModelRouter
from cyclopsctl.tasks.store import save_tag_tasks
from cyclopsctl.tasks.types import NextTaskLookup


def _router() -> ModelRouter:
    from cursor_sdk import ModelSelection

    return ModelRouter(
        default_model=COMPOSER_MODEL_ID,
        complexity_report=ComplexityReport(scores={}),
        capabilities=ModelCapabilities(
            composer=ModelSelection(id=COMPOSER_MODEL_ID),
            composer_standard=ModelSelection(id=COMPOSER_MODEL_ID),
            opus_available=False,
            opus=None,
        ),
    )


def _config(root: Path):
    return build_run_config(
        {
            "cycles": 1,
            "project_root": root,
            "first_prompt": root / "prompts" / "first.md",
            "current_handover": root / "current-handover-prompt.md",
            "update_handover": root / "update-handover-prompt.md",
            "task_source": "sequential",
        }
    )


def _seed_repo(root: Path) -> None:
    (root / "prompts").mkdir(parents=True)
    (root / ".cyclopsctl" / "reports").mkdir(parents=True)
    (root / "prompts" / "first.md").write_text("# First\n", encoding="utf-8")
    (root / "current-handover-prompt.md").write_text(
        "# Task ID: 1\n\nImplement task 1.\n", encoding="utf-8"
    )
    (root / "update-handover-prompt.md").write_text("# Update\n", encoding="utf-8")
    (root / ".cyclopsctl" / "reports" / "complexity-report.json").write_text(
        '{"complexityAnalysis": []}', encoding="utf-8"
    )


def _write_phases(root: Path) -> None:
    path = resolve_phases_json_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "master": {
                    "phases": [
                        {"name": "orient", "gate": {"id": "G0", "replan": False}},
                        {"name": "close"},
                    ]
                }
            }
        ),
        encoding="utf-8",
    )


def _seed_math_shaped_queue(
    root: Path, *, gate_state: Literal["waiting", "failed"]
) -> None:
    """101 done tasks in the open phase and 14 deferred tasks behind the gate."""
    tasks: list[dict[str, object]] = []
    for task_id in range(1, 102):
        tasks.append(
            {
                "id": task_id,
                "title": f"Task {task_id}",
                "status": "done",
                "dependencies": [],
                "phase": "orient",
            }
        )
    for task_id in range(102, 116):
        tasks.append(
            {
                "id": task_id,
                "title": f"Task {task_id}",
                "status": "deferred",
                "dependencies": [],
                "phase": "close",
            }
        )
    tasks_path = root / ".cyclopsctl" / "tasks" / "tasks.json"
    save_tag_tasks(tasks_path, tasks, tag="master", merge=False)
    _write_phases(root)
    save_phase_state(
        resolve_phase_state_path(root),
        PhaseTagState(
            tag="master",
            gates={"G0": GateRuntimeState(state=gate_state)},
        ),
        merge=False,
    )


def test_deferred_later_phases_are_not_an_empty_queue(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    _seed_repo(root)
    _seed_math_shaped_queue(root, gate_state="failed")

    result = run_cycles(_config(root), router=_router())

    assert result.empty_queue is False
    handover = (root / "current-handover-prompt.md").read_text(encoding="utf-8")
    assert "# Task ID: 0" in handover
    assert "G0" in handover
    assert "failed" in handover
    assert "complete" not in handover.lower()


def test_waiting_gate_handover_names_gate_and_not_complete(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    _seed_repo(root)
    _seed_math_shaped_queue(root, gate_state="waiting")

    text, task_id = write_next_handover(
        project_root=root,
        current_handover=root / "current-handover-prompt.md",
        complexity_report=root / ".cyclopsctl" / "reports" / "complexity-report.json",
        tag="master",
        get_next_task_fn=lambda _root, tag=None, exclude_task_ids=None: NextTaskLookup.empty(
            tag="master"
        ),
    )

    assert task_id is None
    assert "# Task ID: 0" in text
    assert "G0" in text
    assert "waiting" in text
    assert "complete" not in text.lower()
