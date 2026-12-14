"""Stuck replan: unblock a deferred dependency, cap, persistence, and reset."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from cyclopsctl.budget import BudgetConfig
from cyclopsctl.config import PhasesRunConfig
from cyclopsctl.logging import DEFAULT_CYCLE_LOGGER
from cyclopsctl.loop import _reset_stuck_replans_after_done
from cyclopsctl.phases.replan_log import resolve_replan_log_path
from cyclopsctl.phases.replan_stuck import (
    detect_stuck_phase,
    reset_stuck_replans_for_phase,
    run_stuck_replan,
)
from cyclopsctl.phases.state import (
    GateRuntimeState,
    PhaseCounterState,
    PhaseTagState,
    load_phase_state,
    resolve_phase_state_path,
    save_phase_state,
)
from cyclopsctl.tasks.cli import get_next_task
from cyclopsctl.tasks.store import resolve_tasks_json_path, save_tasks_document

TAG = "master"


def _task(
    task_id: int,
    *,
    phase: str,
    status: str = "pending",
    dependencies: list[str] | None = None,
) -> dict[str, Any]:
    return {
        "id": task_id,
        "title": f"task {task_id}",
        "description": "d",
        "details": "details",
        "testStrategy": "pytest",
        "priority": "medium",
        "dependencies": dependencies or [],
        "status": status,
        "phase": phase,
    }


def _write_queue(
    root: Path,
    tasks: list[dict[str, Any]],
    *,
    gate_state: str = "passed",
    replan: str | None = "unchanged",
    stuck: int = 0,
) -> None:
    tasks_dir = root / ".cyclopsctl" / "tasks"
    tasks_dir.mkdir(parents=True, exist_ok=True)
    phases = {
        TAG: {
            "phases": [
                {"name": "orient", "gate": {"id": "G0", "replan": True}},
                {"name": "ship"},
            ]
        }
    }
    (tasks_dir / "phases.json").write_text(json.dumps(phases, indent=2) + "\n", encoding="utf-8")
    (tasks_dir / "state.json").write_text(
        json.dumps({"currentTag": TAG}, indent=2) + "\n",
        encoding="utf-8",
    )
    save_tasks_document(resolve_tasks_json_path(root), {TAG: {"tasks": tasks}})
    counters = {}
    if stuck:
        counters["ship"] = PhaseCounterState(stuck_replans=stuck)
    save_phase_state(
        resolve_phase_state_path(root),
        PhaseTagState(
            tag=TAG,
            gates={
                "G0": GateRuntimeState(state=gate_state, replan=replan),  # type: ignore[arg-type]
            },
            phases=counters,
        ),
    )


def _blocked_ship() -> list[dict[str, Any]]:
    return [
        _task(1, phase="orient", status="deferred"),
        _task(2, phase="ship", dependencies=["1"]),
    ]


class _FakeRun:
    def __init__(self, result: str, *, run_id: str = "run-1") -> None:
        self.result = result
        self.status = "finished"
        self.id = run_id

    def wait(self) -> _FakeRun:
        return self


class _FakeAgent:
    def __init__(self) -> None:
        self.agent_id = "agent-1"
        self.closed = False

    def close(self) -> None:
        self.closed = True


def _scripted_agent(replies: list[str]):
    remaining = list(replies)

    def create_agent(**_kwargs: Any) -> _FakeAgent:
        return _FakeAgent()

    def send_fn(_agent: _FakeAgent, _prompt: str) -> _FakeRun:
        if not remaining:
            raise AssertionError("no more fake replies")
        return _FakeRun(remaining.pop(0))

    return create_agent, send_fn


def _settings(**overrides: Any) -> PhasesRunConfig:
    base = dict(replan_model="replan-test-model", max_new_tasks=10, max_stuck_replans=3)
    base.update(overrides)
    return PhasesRunConfig(**base)


def _budget() -> BudgetConfig:
    return BudgetConfig(
        implementation_timeout_minutes=7,
        update_timeout_minutes=1,
        idle_timeout_minutes=None,
    )


def _run(root: Path, replies: list[str], **settings: Any):
    create_agent, send_fn = _scripted_agent(replies)
    return run_stuck_replan(
        root,
        tag=TAG,
        phases=_settings(**settings),
        budget=_budget(),
        create_agent=create_agent,
        send_fn=send_fn,
    )


def _clear_dep() -> str:
    return json.dumps(
        {
            "summary": "drop deferred dependency",
            "ops": [
                {
                    "op": "edit",
                    "id": "2",
                    "set": {"dependencies": []},
                    "reason": "dependency is deferred and cannot run",
                }
            ],
        }
    )


def _empty() -> str:
    return json.dumps({"summary": "no change", "ops": []})


def test_deferred_dependency_unblocks_in_the_same_run(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    _write_queue(root, _blocked_ship())
    target = detect_stuck_phase(root, TAG)
    assert target is not None
    assert target.phase == "ship"
    assert target.pending_task_id == 2

    result = _run(root, [_clear_dep()])
    assert result.ran is True
    assert result.stopped is False
    assert result.outcome == "applied"
    assert result.stuck_replans == 1
    assert result.phase == "ship"

    follow = get_next_task(root, tag=TAG)
    assert follow.found is True
    assert follow.task is not None
    assert follow.task.task_id == "2"
    assert detect_stuck_phase(root, TAG) is None

    stored = load_phase_state(resolve_phase_state_path(root), TAG)
    assert stored.phases["ship"].stuck_replans == 1
    lines = [
        json.loads(line)
        for line in resolve_replan_log_path(root).read_text(encoding="utf-8").splitlines()
        if line
    ]
    assert lines[0]["kind"] == "stuck"
    assert lines[0]["phase"] == "ship"
    assert lines[0]["outcome"] == "applied"


def test_stuck_replan_exposes_added_ids(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    _write_queue(root, _blocked_ship())
    add_patch = json.dumps(
        {
            "summary": "add replacement task and rewire dep",
            "ops": [
                {
                    "op": "add",
                    "ref": "unblock",
                    "task": {
                        "title": "Replacement blocker",
                        "description": "unblock task 2",
                        "details": "details",
                        "testStrategy": "pytest",
                        "priority": "high",
                        "dependencies": [],
                        "modelTier": "medium",
                    },
                    "reason": "replace deferred dep",
                },
                {
                    "op": "edit",
                    "id": "2",
                    "set": {"dependencies": ["unblock"]},
                    "reason": "depend on replacement",
                },
            ],
        }
    )

    result = _run(root, [add_patch])

    assert result.ran is True
    assert result.outcome == "applied"
    assert result.added_ids == (3,)
    assert result.deferred_ids == ()


def test_three_empty_patches_then_stuck_cap(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    _write_queue(root, _blocked_ship())
    for expected in (1, 2, 3):
        result = _run(root, [_empty()])
        assert result.ran is True
        assert result.outcome == "unchanged"
        assert result.stuck_replans == expected
        assert result.stopped is False

    blocked = _run(root, [_empty()])
    assert blocked.ran is False
    assert blocked.stopped is True
    assert blocked.exit_code == 5
    assert blocked.reason is not None
    assert blocked.reason.startswith("stuck")
    assert "ship" in blocked.reason
    assert "2" in blocked.reason
    assert blocked.stuck_replans == 3

    raw = json.loads(resolve_phase_state_path(root).read_text(encoding="utf-8"))
    assert raw[TAG]["phases"]["ship"]["stuckReplans"] == 3


def test_double_reject_counts_once_toward_cap(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    _write_queue(root, _blocked_ship())
    result = _run(root, ["not json", "still not json"])
    assert result.ran is True
    assert result.outcome == "rejected"
    assert result.attempts == 2
    assert result.stuck_replans == 1
    lines = [
        json.loads(line)
        for line in resolve_replan_log_path(root).read_text(encoding="utf-8").splitlines()
        if line
    ]
    assert len(lines) == 2
    assert all(line["outcome"] == "rejected" for line in lines)


def test_counter_resets_after_task_in_phase_is_done(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    _write_queue(
        root,
        [
            _task(1, phase="orient", status="done"),
            _task(2, phase="ship", status="done"),
        ],
        stuck=2,
    )
    assert reset_stuck_replans_for_phase(root, tag=TAG, phase="ship") is True
    raw = json.loads(resolve_phase_state_path(root).read_text(encoding="utf-8"))
    assert "ship" not in raw[TAG].get("phases", {})

    _write_queue(
        root,
        [_task(2, phase="ship", status="done")],
        stuck=4,
    )
    _reset_stuck_replans_after_done(
        SimpleNamespace(project_root=root, tag=TAG),
        SimpleNamespace(phase="ship", numeric_id=2),
        log=DEFAULT_CYCLE_LOGGER,
        cycle_number=1,
    )
    raw = json.loads(resolve_phase_state_path(root).read_text(encoding="utf-8"))
    assert "ship" not in raw[TAG].get("phases", {})


def test_held_only_pending_task_does_not_start_replan(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    _write_queue(root, _blocked_ship())
    assert detect_stuck_phase(root, TAG) is not None
    assert detect_stuck_phase(root, TAG, held_ids={2}) is None
    created: list[object] = []

    def create_agent(**kwargs: Any) -> _FakeAgent:
        created.append(kwargs)
        raise AssertionError("stuck replan agent must not be created")

    result = run_stuck_replan(
        root,
        tag=TAG,
        phases=_settings(),
        budget=_budget(),
        create_agent=create_agent,
        held_ids={2},
    )

    assert created == []
    assert result.ran is False
    assert result.stopped is False


def test_disabled_stops_without_increment(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    _write_queue(root, _blocked_ship())
    result = _run(root, [], replan_on_stuck=False)
    assert result.stopped is True
    assert result.ran is False
    assert "disabled" in (result.reason or "")
    assert result.stuck_replans == 0
    assert not resolve_replan_log_path(root).is_file()


def test_settled_pending_gate_is_not_stuck(tmp_path: Path) -> None:
    """A settled phase with a pending gate is a gate step, even if an earlier phase is blocked."""
    root = tmp_path / "repo"
    tasks_dir = root / ".cyclopsctl" / "tasks"
    tasks_dir.mkdir(parents=True, exist_ok=True)
    phases = {
        TAG: {
            "phases": [
                {"name": "orient", "gate": {"id": "G0", "replan": True}},
                {"name": "build", "gate": {"id": "G1"}},
                {"name": "ship"},
            ]
        }
    }
    (tasks_dir / "phases.json").write_text(json.dumps(phases, indent=2) + "\n", encoding="utf-8")
    (tasks_dir / "state.json").write_text(
        json.dumps({"currentTag": TAG}, indent=2) + "\n",
        encoding="utf-8",
    )
    save_tasks_document(
        resolve_tasks_json_path(root),
        {
            TAG: {
                "tasks": [
                    _task(1, phase="orient", status="deferred"),
                    _task(2, phase="orient", dependencies=["1"]),
                    _task(3, phase="build", status="done"),
                    _task(4, phase="ship"),
                ]
            }
        },
    )
    save_phase_state(
        resolve_phase_state_path(root),
        PhaseTagState(
            tag=TAG,
            gates={
                "G0": GateRuntimeState(state="passed", replan="unchanged"),
                "G1": GateRuntimeState(state="pending"),
            },
        ),
    )
    assert detect_stuck_phase(root, TAG) is None
