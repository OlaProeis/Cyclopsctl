"""Gate and stuck replan prompt assembly."""

from __future__ import annotations

import json
from pathlib import Path

from cyclopsctl.phases.replan_context import (
    build_gate_replan_context,
    build_stuck_replan_context,
    implementation_templates_exclude_operator_note,
    render_replan_gate_prompt,
    render_replan_stuck_prompt,
)
from cyclopsctl.phases.state import GateRuntimeState, PhaseTagState, save_phase_state
from cyclopsctl.tasks.store import resolve_tasks_json_path, save_tasks_document

TAG = "master"
OPERATOR_NOTE = "ship when lint is green only"
_FIXTURES = Path(__file__).resolve().parent / "fixtures"
_GATE_REPLAN_BASELINE = _FIXTURES / "replan_gate_prompt_baseline.txt"
_STUCK_REPLAN_BASELINE = _FIXTURES / "replan_stuck_prompt_baseline.txt"


def _task(
    task_id: int,
    *,
    phase: str,
    status: str = "pending",
    dependencies: list[str] | None = None,
    title: str | None = None,
) -> dict:
    return {
        "id": task_id,
        "title": title or f"task {task_id}",
        "description": "d",
        "details": "details",
        "testStrategy": "pytest",
        "priority": "medium",
        "dependencies": list(dependencies or []),
        "status": status,
        "phase": phase,
    }


def _write_phases(root: Path, *, evidence: list[str] | None = None) -> None:
    gate = {
        "id": "G0",
        "replan": True,
        "evidence": evidence or ["docs/report.md", "artifacts/summary.txt"],
    }
    path = root / ".cyclopsctl" / "tasks" / "phases.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    document = {
        TAG: {
            "phases": [
                {"name": "orient", "gate": gate},
                {"name": "build", "gate": {"id": "G1", "replan": True}},
                {"name": "ship"},
            ]
        }
    }
    path.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")
    state = root / ".cyclopsctl" / "tasks" / "state.json"
    state.write_text(
        json.dumps({"currentTag": TAG}, indent=2) + "\n",
        encoding="utf-8",
    )


def _write_gate_state(root: Path, *, note: str | None = OPERATOR_NOTE) -> None:
    path = root / ".cyclopsctl" / "tasks" / "phase-state.json"
    gate = GateRuntimeState(
        state="passed",
        reason="mechanical check passed",
        exit_code=0,
        log_path=".cyclopsctl/logs/gate-G0-1.log",
        note=note,
        replan="pending",
    )
    tag_state = PhaseTagState(tag=TAG, gates={"G0": gate})
    save_phase_state(path, tag_state, merge=True)


def _write_gate_log(root: Path, text: str) -> None:
    path = root / ".cyclopsctl" / "logs" / "gate-G0-1.log"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _seed(root: Path, tasks: list[dict]) -> None:
    _write_phases(root)
    path = resolve_tasks_json_path(root)
    save_tasks_document(path, {TAG: {"tasks": tasks}})


def _write_cloud_toml(root: Path, *, mark_tasks: bool, max_tasks: int = 5) -> None:
    root.mkdir(parents=True, exist_ok=True)
    root.joinpath("cyclopsctl.toml").write_text(
        "[cloud]\n"
        f"mark_tasks = {'true' if mark_tasks else 'false'}\n"
        f"max_tasks = {max_tasks}\n",
        encoding="utf-8",
    )


def test_gate_replan_context_lists_gate_evidence_and_target_tasks(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    _seed(
        root,
        [
            _task(1, phase="orient", status="done"),
            _task(2, phase="build", title="calibrate widget"),
            _task(3, phase="ship"),
        ],
    )
    _write_gate_state(root)
    _write_gate_log(root, "mechanical\nall tests passed\n")

    prompt = build_gate_replan_context(
        root,
        tag=TAG,
        finished_phase="orient",
        target_phase="build",
    )

    assert "G0" in prompt
    assert "docs/report.md" in prompt
    assert "artifacts/summary.txt" in prompt
    assert "calibrate widget" in prompt
    assert '"phase": "build"' in prompt
    assert OPERATOR_NOTE in prompt
    assert "all tests passed" in prompt


def test_stuck_replan_context_excludes_operator_note(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    _seed(
        root,
        [
            _task(1, phase="orient", status="done"),
            _task(2, phase="build", dependencies=["99"]),
            _task(3, phase="build", status="done"),
        ],
    )
    _write_gate_state(root, note=OPERATOR_NOTE)

    prompt = build_stuck_replan_context(
        root,
        tag=TAG,
        target_phase="build",
    )

    assert "task 2" in prompt
    assert "dependencies" in prompt.lower()
    assert OPERATOR_NOTE not in prompt
    assert "Operator note" not in prompt


def test_render_stuck_prompt_has_no_operator_note_placeholder() -> None:
    prompt = render_replan_stuck_prompt(
        target_phase_name="build",
        lookup_reason="task 2 waits on 99 (missing)",
        target_phase_active_tasks="[]",
        target_phase_other_tasks="[]",
        later_phase_tasks="[]",
    )
    assert "OPERATOR" not in prompt
    assert "Operator note" not in prompt


def test_implementation_templates_exclude_operator_note() -> None:
    assert implementation_templates_exclude_operator_note()


def test_replan_prompts_mark_tasks_true_include_cloud_rules(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    _write_cloud_toml(root, mark_tasks=True, max_tasks=7)
    _seed(
        root,
        [
            _task(1, phase="orient", status="done"),
            _task(2, phase="build", title="calibrate widget"),
            _task(3, phase="ship"),
        ],
    )
    _write_gate_state(root)
    _write_gate_log(root, "mechanical\nall tests passed\n")

    gate_prompt = build_gate_replan_context(
        root,
        tag=TAG,
        finished_phase="orient",
        target_phase="build",
    )
    stuck_prompt = build_stuck_replan_context(
        root,
        tag=TAG,
        target_phase="build",
        lookup_reason="task 2 waits on 99 (missing)",
    )

    for prompt in (gate_prompt, stuck_prompt):
        assert "Ubuntu" in prompt
        assert "cloudAssessment" in prompt
        assert "Do not mark more than **7** cloud tasks" in prompt
        assert "an `add` op may set `executor`" in prompt
        assert "an `edit` op may not set those fields" in prompt
        assert "{{cloud_task_rules}}" not in prompt


def test_replan_prompts_stored_mark_cloud_false_omits_rules(tmp_path: Path) -> None:
    from cyclopsctl.prd_capabilities import CapabilityChoice, save_capability_choice

    root = tmp_path / "repo"
    _write_cloud_toml(root, mark_tasks=True, max_tasks=7)
    _seed(
        root,
        [
            _task(1, phase="orient", status="done"),
            _task(2, phase="build", title="calibrate widget"),
        ],
    )
    _write_gate_state(root)
    _write_gate_log(root, "mechanical\nall tests passed\n")
    save_capability_choice(
        root,
        TAG,
        CapabilityChoice(allow_phases=True, mark_cloud=False, prd_sha256="abc"),
    )

    prompt = build_gate_replan_context(
        root,
        tag=TAG,
        finished_phase="orient",
        target_phase="build",
    )
    assert "Ubuntu" not in prompt
    assert "cloudAssessment" not in prompt


def test_replan_prompts_mark_tasks_false_match_baseline(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    _write_cloud_toml(root, mark_tasks=False)
    _seed(
        root,
        [
            _task(1, phase="orient", status="done"),
            _task(2, phase="build", title="calibrate widget"),
            _task(3, phase="ship"),
        ],
    )
    _write_gate_state(root)
    _write_gate_log(root, "mechanical\nall tests passed\n")

    gate_prompt = build_gate_replan_context(
        root,
        tag=TAG,
        finished_phase="orient",
        target_phase="build",
    )
    stuck_prompt = build_stuck_replan_context(
        root,
        tag=TAG,
        target_phase="build",
        lookup_reason="task 2 waits on 99 (missing)",
    )

    gate_baseline = _GATE_REPLAN_BASELINE.read_text(encoding="utf-8")
    stuck_baseline = _STUCK_REPLAN_BASELINE.read_text(encoding="utf-8")
    assert gate_prompt == gate_baseline
    assert stuck_prompt == stuck_baseline
    for prompt in (gate_prompt, stuck_prompt):
        for forbidden in ("Ubuntu", "executor", "cloudAssessment"):
            assert forbidden not in prompt


def test_render_gate_prompt_operator_note_optional() -> None:
    with_note = render_replan_gate_prompt(
        gate_id="G0",
        verdict="state=passed",
        gate_log_tail="tail",
        operator_note="only for gate",
        evidence_paths=(),
        finished_phase_name="orient",
        finished_phase_tasks="[]",
        target_phase_name="build",
        target_phase_tasks="[]",
        later_phase_tasks="[]",
    )
    without = render_replan_gate_prompt(
        gate_id="G0",
        verdict="state=passed",
        gate_log_tail="tail",
        operator_note=None,
        evidence_paths=(),
        finished_phase_name="orient",
        finished_phase_tasks="[]",
        target_phase_name="build",
        target_phase_tasks="[]",
        later_phase_tasks="[]",
    )
    assert "only for gate" in with_note
    assert "Operator note" in with_note
    assert "Operator note" not in without