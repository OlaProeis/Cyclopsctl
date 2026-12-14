"""Gate replan agent orchestration: apply, double reject, crash recovery."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from cyclopsctl.budget import BudgetConfig
from cyclopsctl.config import PhasesRunConfig
from cyclopsctl.interrupt import RunInterruptedError
from cyclopsctl.memory import facts_path
from cyclopsctl.phases.replan_gate import run_pending_gate_replan
from cyclopsctl.phases.replan_log import resolve_replan_log_path
from cyclopsctl.phases.state import (
    GateRuntimeState,
    PhaseTagState,
    load_phase_state,
    resolve_phase_state_path,
    save_phase_state,
)
from cyclopsctl.runner import AgentRunError, RunFailureKind
from cyclopsctl.tasks.models import ModelSelection
from cyclopsctl.tasks.store import resolve_tasks_json_path, save_tasks_document

TAG = "master"


def _task(task_id: int, *, phase: str, status: str = "pending") -> dict[str, Any]:
    return {
        "id": task_id,
        "title": f"task {task_id}",
        "description": "d",
        "details": "details",
        "testStrategy": "pytest",
        "priority": "medium",
        "dependencies": [],
        "status": status,
        "phase": phase,
    }


def _write_queue(root: Path, *, replan: str = "pending") -> None:
    tasks_dir = root / ".cyclopsctl" / "tasks"
    tasks_dir.mkdir(parents=True, exist_ok=True)
    phases = {
        TAG: {
            "phases": [
                {"name": "orient", "gate": {"id": "G0", "replan": True}},
                {"name": "build", "gate": {"id": "G1", "replan": True}},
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
                    _task(1, phase="orient", status="done"),
                    _task(2, phase="build"),
                    _task(3, phase="ship"),
                ]
            }
        },
    )
    save_phase_state(
        resolve_phase_state_path(root),
        PhaseTagState(
            tag=TAG,
            gates={"G0": GateRuntimeState(state="passed", replan=replan)},  # type: ignore[arg-type]
        ),
    )


def _patch(title: str = "revised") -> str:
    return json.dumps(
        {
            "summary": "adjust build",
            "ops": [
                {
                    "op": "edit",
                    "id": "2",
                    "set": {"title": title},
                    "reason": "narrow the work",
                }
            ],
        }
    )


class _FakeRun:
    def __init__(self, result: str, *, run_id: str = "run-1") -> None:
        self.result = result
        self.status = "finished"
        self.id = run_id
        self.cancelled = False

    def wait(self) -> _FakeRun:
        return self

    def cancel(self) -> None:
        self.cancelled = True


class _FakeAgent:
    def __init__(self) -> None:
        self.agent_id = "agent-1"
        self.closed = False

    def close(self) -> None:
        self.closed = True


def _scripted_agent(replies: list[str]):
    remaining = list(replies)
    agents: list[_FakeAgent] = []
    prompts: list[str] = []
    models: list[Any] = []
    runs: list[_FakeRun] = []

    def create_agent(**kwargs: Any) -> _FakeAgent:
        models.append(kwargs.get("model"))
        agent = _FakeAgent()
        agents.append(agent)
        return agent

    def send_fn(_agent: _FakeAgent, prompt: str) -> _FakeRun:
        prompts.append(prompt)
        if not remaining:
            raise AssertionError("no more fake replies")
        run = _FakeRun(remaining.pop(0), run_id=f"run-{len(runs) + 1}")
        runs.append(run)
        return run

    return create_agent, send_fn, agents, prompts, models, runs


def _settings() -> PhasesRunConfig:
    return PhasesRunConfig(replan_model="replan-test-model", max_new_tasks=10)


def _budget() -> BudgetConfig:
    return BudgetConfig(
        implementation_timeout_minutes=7,
        update_timeout_minutes=1,
        idle_timeout_minutes=None,
    )


def _log_lines(root: Path) -> list[dict[str, Any]]:
    path = resolve_replan_log_path(root)
    if not path.is_file():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


def test_valid_patch_applies_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = tmp_path / "repo"
    _write_queue(root)
    create_agent, send_fn, agents, prompts, models, _runs = _scripted_agent([_patch()])
    budgets: list[Any] = []
    real = __import__(
        "cyclopsctl.phases.replan_gate", fromlist=["send_and_wait"]
    ).send_and_wait

    def _wrapped(*args: Any, **kwargs: Any) -> Any:
        budgets.append(kwargs.get("budget"))
        return real(*args, **kwargs)

    monkeypatch.setattr("cyclopsctl.phases.replan_gate.send_and_wait", _wrapped)

    result = run_pending_gate_replan(
        root,
        tag=TAG,
        phases=_settings(),
        budget=_budget(),
        create_agent=create_agent,
        send_fn=send_fn,
    )

    assert result.ran is True
    assert result.outcome == "applied"
    assert result.attempts == 1
    assert result.continues is True
    assert result.gate_id == "G0"
    assert result.target_phase == "build"
    assert len(agents) == 1
    assert agents[0].closed is True
    assert isinstance(models[0], ModelSelection)
    assert models[0].id == "replan-test-model"
    assert budgets[0].phase == "gate-replan"
    assert budgets[0].deadline_seconds == 7 * 60
    assert "G0" in prompts[0]
    stored = json.loads(resolve_tasks_json_path(root).read_text(encoding="utf-8"))
    titles = {task["id"]: task["title"] for task in stored[TAG]["tasks"]}
    assert titles[2] == "revised"
    gate = load_phase_state(resolve_phase_state_path(root), TAG).gate_state("G0")
    assert gate.state == "passed"
    assert gate.replan == "applied"
    lines = _log_lines(root)
    assert len(lines) == 1
    assert lines[0]["kind"] == "gate"
    assert lines[0]["outcome"] == "applied"
    assert lines[0]["gate_id"] == "G0"
    facts = facts_path(root).read_text(encoding="utf-8")
    assert "edited [2]" in facts
    assert "phases" in facts


def test_valid_patch_exposes_added_and_deferred_ids(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    _write_queue(root)
    add_patch = json.dumps(
        {
            "summary": "add two follow-up tasks",
            "ops": [
                {
                    "op": "add",
                    "ref": "extra-1",
                    "task": {
                        "title": "Extra 1",
                        "description": "first extra",
                        "details": "details",
                        "testStrategy": "pytest",
                        "priority": "medium",
                        "dependencies": [],
                        "modelTier": "low",
                    },
                    "reason": "needed after orient",
                },
                {
                    "op": "add",
                    "ref": "extra-2",
                    "task": {
                        "title": "Extra 2",
                        "description": "second extra",
                        "details": "details",
                        "testStrategy": "pytest",
                        "priority": "medium",
                        "dependencies": ["extra-1"],
                        "modelTier": "low",
                    },
                    "reason": "needed after extra-1",
                },
            ],
        }
    )
    create_agent, send_fn, _agents, _prompts, _models, _runs = _scripted_agent([add_patch])

    result = run_pending_gate_replan(
        root,
        tag=TAG,
        phases=_settings(),
        budget=_budget(),
        create_agent=create_agent,
        send_fn=send_fn,
    )

    assert result.ran is True
    assert result.outcome == "applied"
    assert result.added_ids == (4, 5)
    assert result.deferred_ids == ()


def test_double_reject_records_rejected_and_continues(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    _write_queue(root)
    before = resolve_tasks_json_path(root).read_bytes()
    bad = "not json at all"
    create_agent, send_fn, agents, prompts, _models, _runs = _scripted_agent([bad, bad])

    result = run_pending_gate_replan(
        root,
        tag=TAG,
        phases=_settings(),
        budget=_budget(),
        create_agent=create_agent,
        send_fn=send_fn,
    )

    assert result.outcome == "rejected"
    assert result.attempts == 2
    assert result.continues is True
    assert len(agents) == 2
    assert all(agent.closed for agent in agents)
    assert "Validation error" in prompts[1]
    assert bad in prompts[1]
    assert resolve_tasks_json_path(root).read_bytes() == before
    gate = load_phase_state(resolve_phase_state_path(root), TAG).gate_state("G0")
    assert gate.replan == "rejected"
    lines = _log_lines(root)
    assert [line["outcome"] for line in lines] == ["rejected", "rejected"]
    assert lines[0]["rejection_reason"]
    assert not facts_path(root).exists()


def test_pending_replan_runs_once_on_next_invoke(tmp_path: Path) -> None:
    """Crash recovery: a passed gate left pending is run once, then skipped."""
    root = tmp_path / "repo"
    _write_queue(root, replan="pending")
    create_agent, send_fn, _agents, _prompts, _models, _runs = _scripted_agent([_patch("from-recovery")])

    first = run_pending_gate_replan(
        root,
        tag=TAG,
        phases=_settings(),
        budget=_budget(),
        create_agent=create_agent,
        send_fn=send_fn,
    )
    assert first.outcome == "applied"
    assert first.attempts == 1

    second = run_pending_gate_replan(
        root,
        tag=TAG,
        phases=_settings(),
        budget=_budget(),
        create_agent=create_agent,
        send_fn=send_fn,
    )
    assert second.ran is False
    assert second.attempts == 0
    stored = json.loads(resolve_tasks_json_path(root).read_text(encoding="utf-8"))
    titles = {task["id"]: task["title"] for task in stored[TAG]["tasks"]}
    assert titles[2] == "from-recovery"
    assert len(_log_lines(root)) == 1


def test_agent_tasks_json_write_is_reverted_and_patch_rejected(tmp_path: Path) -> None:
    """PRD: a replan agent that writes ``tasks.json`` gets drift rejection and restore."""
    root = tmp_path / "repo"
    _write_queue(root)
    before = resolve_tasks_json_path(root).read_bytes()
    patch = _patch("never-applied")
    calls = 0

    def send_fn(_agent: _FakeAgent, _prompt: str) -> _FakeRun:
        nonlocal calls
        calls += 1
        resolve_tasks_json_path(root).write_text(
            json.dumps({TAG: {"tasks": [{"id": 99, "title": "agent wrote this", "status": "pending"}]}}),
            encoding="utf-8",
        )
        return _FakeRun(patch, run_id=f"run-tamper-{calls}")

    def create_agent(**_kwargs: Any) -> _FakeAgent:
        return _FakeAgent()

    result = run_pending_gate_replan(
        root,
        tag=TAG,
        phases=_settings(),
        budget=_budget(),
        create_agent=create_agent,
        send_fn=send_fn,
    )

    assert result.outcome == "rejected"
    assert result.attempts == 2
    assert resolve_tasks_json_path(root).read_bytes() == before
    stored = json.loads(resolve_tasks_json_path(root).read_text(encoding="utf-8"))
    assert stored[TAG]["tasks"][1]["title"] == "task 2"
    gate = load_phase_state(resolve_phase_state_path(root), TAG).gate_state("G0")
    assert gate.replan == "rejected"
    lines = _log_lines(root)
    assert len(lines) == 2
    assert all(line["outcome"] == "rejected" for line in lines)
    assert any("drifted" in (line.get("rejection_reason") or "") for line in lines)


def test_interrupt_leaves_replan_pending_without_cap_side_effects(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    _write_queue(root)
    before = resolve_tasks_json_path(root).read_bytes()
    agents: list[_FakeAgent] = []

    def create_agent(**_kwargs: Any) -> _FakeAgent:
        agent = _FakeAgent()
        agents.append(agent)
        return agent

    run = _FakeRun("unused", run_id="run-int")

    def send_fn(_agent: _FakeAgent, _prompt: str) -> _FakeRun:
        return run

    def wait_fn(_run: _FakeRun) -> Any:
        raise AgentRunError(
            "gate-replan run cancelled",
            kind=RunFailureKind.RUN,
            exit_code=1,
            agent_id="agent-1",
            run_id="run-int",
            interrupted=True,
            phase="gate-replan",
        )

    with pytest.raises(RunInterruptedError):
        run_pending_gate_replan(
            root,
            tag=TAG,
            phases=_settings(),
            budget=_budget(),
            create_agent=create_agent,
            send_fn=send_fn,
            wait_fn=wait_fn,
        )

    assert run.cancelled is True
    assert agents[0].closed is True
    assert resolve_tasks_json_path(root).read_bytes() == before
    state = load_phase_state(resolve_phase_state_path(root), TAG)
    assert state.gate_state("G0").replan == "pending"
    assert state.phases == {}
    assert _log_lines(root) == []
