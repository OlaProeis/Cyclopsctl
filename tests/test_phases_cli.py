"""CLI tests for ``cyclopsctl phases``."""

from __future__ import annotations

import json
from io import StringIO
from pathlib import Path

import pytest

from cyclopsctl.bootstrap import write_next_handover
from cyclopsctl.cli import main
from cyclopsctl.phases.definitions import resolve_phases_json_path
from cyclopsctl.phases.replan_context import (
    build_gate_replan_context,
    implementation_templates_exclude_operator_note,
)
from cyclopsctl.prompt import compose_agent_prompt, render_synced_handover
from cyclopsctl.tasks.cli import get_next_task, get_task_show_detail
from cyclopsctl.phases.operator import AGENT_SESSION_ENV
from cyclopsctl.phases.state import (
    GateRuntimeState,
    PhaseCounterState,
    PhaseTagState,
    load_phase_state,
    resolve_phase_state_path,
    save_phase_state,
)
from cyclopsctl.project_setup import sha256_file
from cyclopsctl.tasks.store import load_tag_tasks, save_tag_tasks, set_current_tag


@pytest.fixture
def project_root(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    return root.resolve()


def _seed_math_phases(project_root: Path, *, tag: str = "master") -> None:
    path = resolve_phases_json_path(project_root)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        tag: {
            "phases": [
                {
                    "name": "orient",
                    "gate": {"id": "G0", "mechanical": "python scripts/gate_g0.py"},
                },
                {"name": "calibrate", "gate": {"id": "G1"}},
                {"name": "discover", "gate": {"id": "G2"}},
                {"name": "close"},
            ]
        }
    }
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")


def _seed_tasks(project_root: Path, *, tag: str = "master") -> None:
    tasks_path = project_root / ".cyclopsctl/tasks/tasks.json"
    tasks_path.parent.mkdir(parents=True, exist_ok=True)
    tasks = [
        {"id": 24, "title": "bad dep", "status": "pending", "phase": "discover", "dependencies": [41]},
        {"id": 41, "title": "later", "status": "pending", "phase": "close", "dependencies": []},
        {"id": 1, "title": "orient", "status": "done", "phase": "orient", "dependencies": []},
        {"id": 2, "title": "still orient", "status": "deferred", "phase": "orient", "dependencies": []},
    ]
    save_tag_tasks(tasks_path, tasks, tag=tag, merge=False)
    set_current_tag(project_root / ".cyclopsctl/tasks/state.json", tag)


def _seed_phase_state(project_root: Path, *, tag: str = "master") -> None:
    save_phase_state(
        resolve_phase_state_path(project_root),
        PhaseTagState(
            tag=tag,
            gates={
                "G0": GateRuntimeState(
                    state="waiting",
                    reason="human gate awaiting decision",
                    waiting_for="decision",
                ),
            },
            phases={"orient": PhaseCounterState(stuck_replans=2)},
        ),
        merge=True,
    )


def test_phases_status_json(project_root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _seed_math_phases(project_root)
    _seed_tasks(project_root)
    _seed_phase_state(project_root)
    buffer = StringIO()
    monkeypatch.setattr("sys.stdout", buffer)

    code = main(["phases", "status", "--project-root", str(project_root), "--json"])
    assert code == 0
    data = json.loads(buffer.getvalue())
    assert data["tag"] == "master"
    assert data["phased"] is True

    orient = next(item for item in data["phases"] if item["name"] == "orient")
    assert orient["stuckReplans"] == 2
    assert orient["gate"]["state"] == "waiting"
    assert orient["gate"]["reason"] == "human gate awaiting decision"

    assert data["crossPhaseDependencies"]
    assert data["crossPhaseDependencies"][0]["taskId"] == 24
    assert data["crossPhaseDependencies"][0]["dependsOnTaskId"] == 41


def test_phases_status_text_cross_phase_warning(
    project_root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _seed_math_phases(project_root)
    _seed_tasks(project_root)
    _seed_phase_state(project_root)

    code = main(["phases", "status", "--project-root", str(project_root)])
    assert code == 0
    out = capsys.readouterr().out
    assert "stuckReplans=2" in out
    assert "reason='human gate awaiting decision'" in out
    assert "Cross-phase dependencies" in out
    assert "task 24" in out and "task 41" in out


def _write_phases(project_root: Path, phases: list[dict], *, tag: str = "master") -> None:
    path = resolve_phases_json_path(project_root)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({tag: {"phases": phases}}, indent=2) + "\n", encoding="utf-8")


def _tasks_path(project_root: Path) -> Path:
    return project_root / ".cyclopsctl/tasks/tasks.json"


def test_decide_stop_defers_later_phases(project_root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _write_phases(
        project_root,
        [
            {"name": "orient", "gate": {"id": "G0", "human": True, "replan": False}},
            {"name": "calibrate", "gate": {"id": "G1"}},
            {"name": "discover"},
        ],
    )
    tasks = [
        {"id": 1, "title": "orient", "status": "done", "phase": "orient", "dependencies": []},
        {"id": 2, "title": "cal pending", "status": "pending", "phase": "calibrate", "dependencies": []},
        {"id": 3, "title": "already deferred", "status": "deferred", "phase": "discover", "dependencies": []},
        {"id": 4, "title": "discover pending", "status": "pending", "phase": "discover", "dependencies": []},
    ]
    save_tag_tasks(_tasks_path(project_root), tasks, tag="master", merge=False)
    set_current_tag(project_root / ".cyclopsctl/tasks/state.json", "master")
    save_phase_state(
        resolve_phase_state_path(project_root),
        PhaseTagState(tag="master", gates={"G0": GateRuntimeState(state="waiting", waiting_for="decision")}),
        merge=False,
    )

    code = main(
        ["phases", "decide", "--id", "G0", "--decision", "stop", "--note", "hold", "--project-root", str(project_root)]
    )
    assert code == 0
    stored = load_tag_tasks(_tasks_path(project_root), tag="master")
    by_id = {task["id"]: task["status"] for task in stored}
    assert by_id[2] == "deferred"
    assert by_id[4] == "deferred"
    assert by_id[3] == "deferred"
    runtime = load_phase_state(resolve_phase_state_path(project_root), "master").gates["G0"]
    assert runtime.state == "failed"
    assert runtime.decision == "stop"
    assert runtime.note == "hold"
    assert set(runtime.deferred_task_ids) == {2, 4}


def test_decide_continue_opens_next_phase(project_root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _write_phases(
        project_root,
        [
            {"name": "orient", "gate": {"id": "G0", "human": True, "replan": False}},
            {"name": "calibrate", "gate": {"id": "G1", "replan": False}},
        ],
    )
    tasks = [
        {"id": 1, "title": "orient", "status": "done", "phase": "orient", "dependencies": []},
        {"id": 2, "title": "calibrate", "status": "pending", "phase": "calibrate", "dependencies": []},
    ]
    save_tag_tasks(_tasks_path(project_root), tasks, tag="master", merge=False)
    set_current_tag(project_root / ".cyclopsctl/tasks/state.json", "master")
    save_phase_state(
        resolve_phase_state_path(project_root),
        PhaseTagState(tag="master", gates={"G0": GateRuntimeState(state="waiting", waiting_for="decision")}),
        merge=False,
    )

    blocked = main(["tasks", "next", "--format", "json", "--project-root", str(project_root)])
    assert blocked == 0
    before = json.loads(capsys.readouterr().out)
    assert before["found"] is False

    code = main(
        ["phases", "decide", "--id", "G0", "--decision", "continue", "--project-root", str(project_root)]
    )
    assert code == 0
    capsys.readouterr()
    opened = main(["tasks", "next", "--format", "json", "--project-root", str(project_root)])
    assert opened == 0
    after = json.loads(capsys.readouterr().out)
    assert after["found"] is True
    assert after["task"]["id"] == "2"
    runtime = load_phase_state(resolve_phase_state_path(project_root), "master").gates["G0"]
    assert runtime.state == "passed"
    assert runtime.replan is None


def test_decide_refuses_non_waiting(project_root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _seed_math_phases(project_root)
    _seed_tasks(project_root)
    save_phase_state(
        resolve_phase_state_path(project_root),
        PhaseTagState(tag="master", gates={"G0": GateRuntimeState(state="pending")}),
        merge=False,
    )
    code = main(
        ["phases", "decide", "--id", "G0", "--decision", "continue", "--project-root", str(project_root)]
    )
    assert code == 1
    err = capsys.readouterr().err
    assert "waiting" in err
    runtime = load_phase_state(resolve_phase_state_path(project_root), "master").gates["G0"]
    assert runtime.state == "pending"


def test_decide_continue_refused_when_protected(
    project_root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _write_phases(
        project_root,
        [
            {
                "name": "orient",
                "gate": {"id": "G0", "protected": ["keep.txt"], "replan": False},
            }
        ],
    )
    save_tag_tasks(
        _tasks_path(project_root),
        [{"id": 1, "title": "orient", "status": "done", "phase": "orient", "dependencies": []}],
        tag="master",
        merge=False,
    )
    set_current_tag(project_root / ".cyclopsctl/tasks/state.json", "master")
    save_phase_state(
        resolve_phase_state_path(project_root),
        PhaseTagState(
            tag="master",
            gates={
                "G0": GateRuntimeState(
                    state="waiting",
                    waiting_for="protected",
                    reason="protected file changed: keep.txt",
                    protected_hashes={"keep.txt": "old"},
                )
            },
        ),
        merge=False,
    )
    code = main(
        ["phases", "decide", "--id", "G0", "--decision", "continue", "--project-root", str(project_root)]
    )
    assert code == 1
    err = capsys.readouterr().err
    assert "reopen" in err
    runtime = load_phase_state(resolve_phase_state_path(project_root), "master").gates["G0"]
    assert runtime.state == "waiting"
    assert runtime.protected_hashes["keep.txt"] == "old"


def test_reopen_restores_only_recorded_deferred_ids(
    project_root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    protected = project_root / "keep.txt"
    protected.write_text("changed\n", encoding="utf-8")
    _write_phases(
        project_root,
        [
            {
                "name": "orient",
                "gate": {"id": "G0", "protected": ["keep.txt"], "replan": False},
            },
            {"name": "calibrate"},
        ],
    )
    tasks = [
        {"id": 1, "title": "orient", "status": "done", "phase": "orient", "dependencies": []},
        {"id": 10, "title": "brake", "status": "deferred", "phase": "calibrate", "dependencies": []},
        {"id": 11, "title": "brake done", "status": "done", "phase": "calibrate", "dependencies": []},
        {"id": 12, "title": "operator deferred", "status": "deferred", "phase": "calibrate", "dependencies": []},
    ]
    save_tag_tasks(_tasks_path(project_root), tasks, tag="master", merge=False)
    set_current_tag(project_root / ".cyclopsctl/tasks/state.json", "master")
    save_phase_state(
        resolve_phase_state_path(project_root),
        PhaseTagState(
            tag="master",
            gates={
                "G0": GateRuntimeState(
                    state="failed",
                    decision="stop",
                    note="no",
                    deferred_task_ids=(10, 11),
                    protected_hashes={"keep.txt": "stale"},
                )
            },
        ),
        merge=False,
    )

    code = main(["phases", "reopen", "--id", "G0", "--project-root", str(project_root)])
    assert code == 0
    stored = load_tag_tasks(_tasks_path(project_root), tag="master")
    by_id = {task["id"]: task["status"] for task in stored}
    assert by_id[10] == "pending"
    assert by_id[11] == "done"
    assert by_id[12] == "deferred"
    runtime = load_phase_state(resolve_phase_state_path(project_root), "master").gates["G0"]
    assert runtime.state == "pending"
    assert runtime.decision is None
    assert runtime.deferred_task_ids == ()
    assert runtime.protected_hashes["keep.txt"] == sha256_file(protected)


def test_decide_note_absent_from_implementation_prompt_snapshot(
    project_root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """PRD: operator decide note is for gate replan only, not the implementation prompt."""
    replan_note = "replan-only-operator-guidance"
    _write_phases(
        project_root,
        [
            {"name": "orient", "gate": {"id": "G0", "human": True, "replan": True}},
            {"name": "calibrate", "gate": {"id": "G1", "replan": True}},
        ],
    )
    tasks = [
        {"id": 1, "title": "orient", "status": "done", "phase": "orient", "dependencies": []},
        {"id": 2, "title": "calibrate", "status": "pending", "phase": "calibrate", "dependencies": []},
    ]
    save_tag_tasks(_tasks_path(project_root), tasks, tag="master", merge=False)
    set_current_tag(project_root / ".cyclopsctl/tasks/state.json", "master")
    save_phase_state(
        resolve_phase_state_path(project_root),
        PhaseTagState(tag="master", gates={"G0": GateRuntimeState(state="waiting", waiting_for="decision")}),
        merge=False,
    )

    code = main(
        [
            "phases",
            "decide",
            "--id",
            "G0",
            "--decision",
            "continue",
            "--note",
            replan_note,
            "--project-root",
            str(project_root),
        ]
    )
    assert code == 0
    capsys.readouterr()
    runtime = load_phase_state(resolve_phase_state_path(project_root), "master").gates["G0"]
    assert runtime.note == replan_note
    assert runtime.state == "passed"
    assert runtime.replan == "pending"
    assert implementation_templates_exclude_operator_note()

    report = project_root / ".cyclopsctl" / "reports" / "complexity-report.json"
    report.parent.mkdir(parents=True, exist_ok=True)
    report.write_text("{}\n", encoding="utf-8")
    handover_path = project_root / "current-handover-prompt.md"
    handover_path.write_text("# Task ID: 1\n", encoding="utf-8")

    handover_text, task_id = write_next_handover(
        project_root=project_root,
        current_handover=handover_path,
        complexity_report=report,
        tag="master",
        get_next_task_fn=get_next_task,
    )
    assert task_id is None
    assert replan_note not in handover_text

    task_detail = get_task_show_detail(project_root, "2", tag="master")
    task_handover = render_synced_handover(
        task=task_detail,
        project_name="cli-test",
        project_root=project_root,
        tech_stack="Python",
        branch="master",
    )
    assert replan_note not in task_handover
    composed, _ = compose_agent_prompt(
        task_handover,
        project_root / "ai-context.md",
        attach_ai_context=False,
    )
    assert replan_note not in composed

    replan_prompt = build_gate_replan_context(
        project_root,
        tag="master",
        finished_phase="orient",
        target_phase="calibrate",
    )
    assert replan_note in replan_prompt


def test_decide_and_reopen_refused_in_agent_session(
    project_root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _seed_math_phases(project_root)
    _seed_tasks(project_root)
    _seed_phase_state(project_root)
    monkeypatch.setenv(AGENT_SESSION_ENV, "1")
    decide = main(
        ["phases", "decide", "--id", "G0", "--decision", "stop", "--project-root", str(project_root)]
    )
    assert decide == 1
    assert AGENT_SESSION_ENV in capsys.readouterr().err
    reopen = main(["phases", "reopen", "--id", "G0", "--project-root", str(project_root)])
    assert reopen == 1
    runtime = load_phase_state(resolve_phase_state_path(project_root), "master").gates["G0"]
    assert runtime.state == "waiting"