"""Phase steps inside the run loop do not consume --cycles (task 26)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from cyclopsctl.cloud_executor import PreconditionFailure
from cyclopsctl.config import build_run_config
from cyclopsctl.loop import CloudCycleResult, CycleOutcome, run_cycles
from cyclopsctl.phase_exit import EXIT_CLOUD_TASKS_HELD
from cyclopsctl.models import COMPOSER_MODEL_ID, ModelCapabilities
from cyclopsctl.phases.definitions import resolve_phases_json_path
from cyclopsctl.phases.gate_runner import GateRunResult
from cyclopsctl.phases.replan_gate import GateReplanResult
from cyclopsctl.phases.state import (
    GateRuntimeState,
    PhaseTagState,
    load_phase_state,
    resolve_phase_state_path,
    save_phase_state,
)
from cyclopsctl.routing import ComplexityReport, ModelRouter
from cyclopsctl.session import CycleSession
from cyclopsctl.tasks.store import load_tag_tasks, save_tag_tasks
from cursor_sdk import ModelSelection

from tests.test_loop import _FakeAgent


def _router() -> ModelRouter:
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


def _config(root: Path, *, cycles: int):
    return build_run_config(
        {
            "cycles": cycles,
            "project_root": root,
            "first_prompt": root / "prompts" / "first.md",
            "current_handover": root / "current-handover-prompt.md",
            "update_handover": root / "update-handover-prompt.md",
            "task_source": "sequential",
            "tag": "master",
            "verification_run_by": "off",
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


def _write_phases(root: Path, *, replan: bool, mechanical: str | None) -> None:
    gate: dict[str, object] = {"id": "G0", "replan": replan, "human": False}
    if mechanical is not None:
        gate["mechanical"] = mechanical
    path = resolve_phases_json_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "master": {
                    "phases": [
                        {"name": "orient", "gate": gate},
                        {"name": "calibrate"},
                    ]
                }
            }
        ),
        encoding="utf-8",
    )


def _seed_tasks(root: Path, *, calibrate_status: str = "pending") -> None:
    save_tag_tasks(
        root / ".cyclopsctl" / "tasks" / "tasks.json",
        [
            {
                "id": 1,
                "title": "Orient task",
                "status": "done",
                "dependencies": [],
                "phase": "orient",
                "modelTier": "low",
            },
            {
                "id": 2,
                "title": "Calibrate task",
                "status": calibrate_status,
                "dependencies": [],
                "phase": "calibrate",
                "modelTier": "low",
            },
        ],
        tag="master",
        merge=False,
    )


def _session_factory(root: Path):
    def factory(**kwargs) -> CycleSession:
        return CycleSession(
            project_root=root,
            model=kwargs["model"],
            create_agent=lambda **_kw: _FakeAgent(),
        )

    return factory


def _mechanical(exit_code: int, calls: list[int]):
    def run(command: str, **kwargs):
        calls.append(1)
        return GateRunResult(
            command=command,
            gate_id=kwargs["gate_id"],
            phase_name=kwargs["phase_name"],
            skipped_task_ids=tuple(kwargs.get("skipped_task_ids") or ()),
            exit_code=exit_code,
            duration_seconds=0.0,
            log_path=kwargs["project_root"] / ".cyclopsctl" / "logs" / "gate.log",
            output_tail="",
        )

    return run


def test_mechanical_pass_runs_next_phase_task_in_the_same_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "repo"
    _seed_repo(root)
    _write_phases(root, replan=False, mechanical="python -c pass")
    _seed_tasks(root)
    calls: list[int] = []
    monkeypatch.setattr(
        "cyclopsctl.phases.evaluate.run_gate_mechanical_command",
        _mechanical(0, calls),
    )

    result = run_cycles(
        _config(root, cycles=1),
        router=_router(),
        session_factory=_session_factory(root),
    )

    assert calls == [1]
    assert result.completed_cycles == 1
    assert result.outcomes[0].task_id == 2
    assert result.empty_queue is False
    assert load_phase_state(resolve_phase_state_path(root), "master").gates["G0"].state == "passed"


def test_failed_gate_stops_without_a_cycle_and_second_run_skips_the_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "repo"
    _seed_repo(root)
    _write_phases(root, replan=True, mechanical="python -c fail")
    _seed_tasks(root)
    calls: list[int] = []
    monkeypatch.setattr(
        "cyclopsctl.phases.evaluate.run_gate_mechanical_command",
        _mechanical(1, calls),
    )
    cfg = _config(root, cycles=3)

    first = run_cycles(cfg, router=_router(), session_factory=_session_factory(root))

    assert calls == [1]
    assert first.completed_cycles == 0
    assert first.phase_stop == "failed"
    assert first.phase_stop_exit == 4
    assert first.empty_queue is False
    tasks = load_tag_tasks(root / ".cyclopsctl" / "tasks" / "tasks.json", tag="master")
    assert next(task for task in tasks if task["id"] == 2)["status"] == "deferred"

    second = run_cycles(cfg, router=_router(), session_factory=_session_factory(root))

    assert calls == [1]
    assert second.completed_cycles == 0
    assert second.phase_stop == "failed"
    assert second.empty_queue is False


def test_gate_replan_does_not_consume_a_cycle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "repo"
    _seed_repo(root)
    _write_phases(root, replan=True, mechanical=None)
    _seed_tasks(root)
    save_phase_state(
        resolve_phase_state_path(root),
        PhaseTagState(
            tag="master",
            gates={"G0": GateRuntimeState(state="passed", replan="pending")},
        ),
        merge=False,
    )
    calls = {"n": 0}
    seen: list[str] = []

    class _RecordingSession(CycleSession):
        def start_implementation(self, prompt: str):
            seen.append((root / "current-handover-prompt.md").read_text(encoding="utf-8"))
            return super().start_implementation(prompt)

    def _replan(project_root: Path, *, tag: str, **_kwargs):
        calls["n"] += 1
        path = resolve_phase_state_path(project_root)
        state = load_phase_state(path, tag)
        state.gates["G0"].replan = "applied"
        save_phase_state(path, state)
        return GateReplanResult(
            ran=True,
            outcome="applied",
            gate_id="G0",
            finished_phase="orient",
            target_phase="calibrate",
            attempts=1,
        )

    monkeypatch.setattr("cyclopsctl.phases.replan_gate.run_pending_gate_replan", _replan)

    result = run_cycles(
        _config(root, cycles=1),
        router=_router(),
        session_factory=lambda **kwargs: _RecordingSession(
            project_root=root,
            model=kwargs["model"],
            create_agent=lambda **_kw: _FakeAgent(),
        ),
    )

    assert calls["n"] == 1
    assert result.completed_cycles == 1
    assert result.outcomes[0].task_id == 2
    assert seen and "# Task ID: 2" in seen[0]


def _hold_cloud(reason: str = "needs the repository in the cloud", advice: str = "commit and push, then run again"):
    def run_cloud_cycle(ctx, task):
        return CloudCycleResult(
            outcome=PreconditionFailure(reason=reason, advice=advice),
            cycle=CycleOutcome(
                cycle_number=ctx.cycle_number,
                task_id=task.numeric_id,
                task_title=task.title,
                model_id="cloud",
                agent_id="",
                impl_run_id="",
                update_run_id="",
                verification_result="PreconditionFailure",
                duration_seconds=0.0,
            ),
        )

    return run_cloud_cycle


def test_held_cloud_task_blocks_gate_and_preempts_stuck_replan(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = tmp_path / "repo"
    _seed_repo(root)
    _write_phases(root, replan=True, mechanical="python sentinel-should-not-run")
    save_tag_tasks(
        root / ".cyclopsctl" / "tasks" / "tasks.json",
        [
            {
                "id": 1,
                "title": "Cloud orient",
                "status": "pending",
                "dependencies": [],
                "phase": "orient",
                "executor": "cloud",
                "executorReason": "runs on a cloud machine",
            }
        ],
        tag="master",
        merge=False,
    )
    calls: list[int] = []
    created: list[object] = []
    monkeypatch.setattr(
        "cyclopsctl.phases.evaluate.run_gate_mechanical_command",
        _mechanical(0, calls),
    )
    monkeypatch.setattr("cyclopsctl.loop.run_cloud_cycle", _hold_cloud())

    def create_local_agent(**kwargs):
        created.append(kwargs)
        raise AssertionError("stuck replan agent must not be created")

    monkeypatch.setattr(
        "cyclopsctl.phases.replan_stuck.create_local_agent",
        create_local_agent,
    )

    result = run_cycles(
        _config(root, cycles=2),
        router=_router(),
        session_factory=_session_factory(root),
    )

    assert calls == []
    assert created == []
    assert result.phase_stop == "held"
    assert result.phase_stop_exit == EXIT_CLOUD_TASKS_HELD
    assert result.empty_queue is False
    output = capsys.readouterr().out
    assert "task 1 needs the repository in the cloud" in output
    assert "commit and push, then run again" in output


def test_failed_gate_keeps_its_exit_and_lists_held_tasks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = tmp_path / "repo"
    _seed_repo(root)
    path = resolve_phases_json_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "master": {
                    "phases": [
                        {"name": "prep"},
                        {
                            "name": "orient",
                            "gate": {
                                "id": "G0",
                                "replan": False,
                                "human": False,
                                "mechanical": "python -c fail",
                            },
                        },
                    ]
                }
            }
        ),
        encoding="utf-8",
    )
    save_tag_tasks(
        root / ".cyclopsctl" / "tasks" / "tasks.json",
        [
            {
                "id": 1,
                "title": "Cloud prep",
                "status": "pending",
                "dependencies": [],
                "phase": "prep",
                "executor": "cloud",
                "executorReason": "runs on a cloud machine",
            },
            {
                "id": 2,
                "title": "Orient done",
                "status": "done",
                "dependencies": [],
                "phase": "orient",
            },
        ],
        tag="master",
        merge=False,
    )
    calls: list[int] = []
    monkeypatch.setattr(
        "cyclopsctl.phases.evaluate.run_gate_mechanical_command",
        _mechanical(1, calls),
    )
    monkeypatch.setattr("cyclopsctl.loop.run_cloud_cycle", _hold_cloud())

    result = run_cycles(
        _config(root, cycles=2),
        router=_router(),
        session_factory=_session_factory(root),
    )

    assert calls == [1]
    assert result.phase_stop == "failed"
    assert result.phase_stop_exit == 4
    assert result.empty_queue is False
    output = capsys.readouterr().out
    assert "task 1 needs the repository in the cloud" in output
    assert "commit and push, then run again" in output


def test_gate_replan_added_tasks_expand_task_budget(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """When gate replan inserts new tasks, the run budget grows so all tasks finish."""
    root = tmp_path / "repo"
    _seed_repo(root)
    _write_phases(root, replan=True, mechanical=None)
    save_tag_tasks(
        root / ".cyclopsctl" / "tasks" / "tasks.json",
        [
            {
                "id": 1,
                "title": "Orient task",
                "status": "pending",
                "dependencies": [],
                "phase": "orient",
                "modelTier": "low",
            },
            {
                "id": 2,
                "title": "Calibrate task A",
                "status": "pending",
                "dependencies": [],
                "phase": "calibrate",
                "modelTier": "low",
            },
            {
                "id": 3,
                "title": "Calibrate task B",
                "status": "pending",
                "dependencies": [],
                "phase": "calibrate",
                "modelTier": "low",
            },
        ],
        tag="master",
        merge=False,
    )

    def _replan(project_root: Path, *, tag: str, **_kwargs):
        tasks_path = project_root / ".cyclopsctl" / "tasks" / "tasks.json"
        tasks = load_tag_tasks(tasks_path, tag=tag)
        tasks.extend(
            [
                {
                    "id": 4,
                    "title": "Inserted calibrate C",
                    "status": "pending",
                    "dependencies": [],
                    "phase": "calibrate",
                    "modelTier": "low",
                },
                {
                    "id": 5,
                    "title": "Inserted calibrate D",
                    "status": "pending",
                    "dependencies": [],
                    "phase": "calibrate",
                    "modelTier": "low",
                },
            ]
        )
        save_tag_tasks(tasks_path, tasks, tag=tag, merge=False)
        state_path = resolve_phase_state_path(project_root)
        state = load_phase_state(state_path, tag)
        state.gates["G0"].replan = "applied"
        save_phase_state(state_path, state)
        return GateReplanResult(
            ran=True,
            outcome="applied",
            gate_id="G0",
            finished_phase="orient",
            target_phase="calibrate",
            attempts=1,
            added_ids=(4, 5),
        )

    monkeypatch.setattr("cyclopsctl.phases.replan_gate.run_pending_gate_replan", _replan)

    # Launched with exact initial task count (3); gate replan inserts 2 more -> all 5 finish.
    result = run_cycles(
        _config(root, cycles=3),
        router=_router(),
        session_factory=_session_factory(root),
    )

    assert result.added_tasks == 2
    assert result.completed_tasks == 5
    assert result.completed_cycles == 5
    assert [outcome.task_id for outcome in result.outcomes] == [1, 2, 3, 4, 5]
    stored = load_tag_tasks(root / ".cyclopsctl" / "tasks" / "tasks.json", tag="master")
    assert all(task["status"] == "done" for task in stored)


def test_pending_gate_replan_added_tasks_expand_task_budget(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A pre-existing pending gate replan that inserts tasks also expands the budget."""
    root = tmp_path / "repo"
    _seed_repo(root)
    _write_phases(root, replan=True, mechanical=None)
    _seed_tasks(root)  # task 1 done, task 2 pending
    save_phase_state(
        resolve_phase_state_path(root),
        PhaseTagState(
            tag="master",
            gates={"G0": GateRuntimeState(state="passed", replan="pending")},
        ),
        merge=False,
    )

    def _replan(project_root: Path, *, tag: str, **_kwargs):
        tasks_path = project_root / ".cyclopsctl" / "tasks" / "tasks.json"
        tasks = load_tag_tasks(tasks_path, tag=tag)
        tasks.append(
            {
                "id": 3,
                "title": "Inserted calibrate follow-up",
                "status": "pending",
                "dependencies": [],
                "phase": "calibrate",
                "modelTier": "low",
            }
        )
        save_tag_tasks(tasks_path, tasks, tag=tag, merge=False)
        state_path = resolve_phase_state_path(project_root)
        state = load_phase_state(state_path, tag)
        state.gates["G0"].replan = "applied"
        save_phase_state(state_path, state)
        return GateReplanResult(
            ran=True,
            outcome="applied",
            gate_id="G0",
            finished_phase="orient",
            target_phase="calibrate",
            attempts=1,
            added_ids=(3,),
        )

    monkeypatch.setattr("cyclopsctl.phases.replan_gate.run_pending_gate_replan", _replan)

    result = run_cycles(
        _config(root, cycles=1),
        router=_router(),
        session_factory=_session_factory(root),
    )

    assert result.added_tasks == 1
    assert result.completed_tasks == 2
    assert [outcome.task_id for outcome in result.outcomes] == [2, 3]


def test_stuck_replan_added_tasks_expand_task_budget(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """When stuck replan inserts an unblocking task, the task budget grows to include it."""
    from cyclopsctl.phases.replan_stuck import StuckReplanResult

    root = tmp_path / "repo"
    _seed_repo(root)
    _write_phases(root, replan=False, mechanical=None)
    save_tag_tasks(
        root / ".cyclopsctl" / "tasks" / "tasks.json",
        [
            {
                "id": 1,
                "title": "Orient done",
                "status": "done",
                "dependencies": [],
                "phase": "orient",
                "modelTier": "low",
            },
            {
                "id": 2,
                "title": "Blocked calibrate task",
                "status": "pending",
                "dependencies": [99],
                "phase": "calibrate",
                "modelTier": "low",
            },
            {
                "id": 99,
                "title": "Deferred blocker",
                "status": "deferred",
                "dependencies": [],
                "phase": "calibrate",
                "modelTier": "low",
            },
        ],
        tag="master",
        merge=False,
    )
    save_phase_state(
        resolve_phase_state_path(root),
        PhaseTagState(
            tag="master",
            gates={"G0": GateRuntimeState(state="passed", replan=None)},
        ),
        merge=False,
    )

    def _stuck(project_root: Path, *, tag: str, **_kwargs):
        tasks_path = project_root / ".cyclopsctl" / "tasks" / "tasks.json"
        tasks = load_tag_tasks(tasks_path, tag=tag)
        for task in tasks:
            if task["id"] == 2:
                task["dependencies"] = [100]
        tasks.append(
            {
                "id": 100,
                "title": "Unblocking prerequisite",
                "status": "pending",
                "dependencies": [],
                "phase": "calibrate",
                "modelTier": "low",
            }
        )
        save_tag_tasks(tasks_path, tasks, tag=tag, merge=False)
        return StuckReplanResult(
            ran=True,
            stopped=False,
            reason=None,
            phase="calibrate",
            outcome="applied",
            attempts=1,
            stuck_replans=1,
            pending_task_id=2,
            added_ids=(100,),
        )

    monkeypatch.setattr("cyclopsctl.phases.replan_stuck.run_stuck_replan", _stuck)

    # Launched with 1 pending task; stuck replan adds task 100 -> both 100 and 2 complete.
    result = run_cycles(
        _config(root, cycles=1),
        router=_router(),
        session_factory=_session_factory(root),
    )

    assert result.added_tasks == 1
    assert result.completed_tasks == 2
    assert [outcome.task_id for outcome in result.outcomes] == [100, 2]
