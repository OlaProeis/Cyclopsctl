"""PRD acceptance scenario 1: unattended multi-phase run with replan and stuck fix."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from cyclopsctl.config import build_run_config
from cyclopsctl.loop import run_cycles
from cyclopsctl.models import COMPOSER_MODEL_ID, ModelCapabilities
from cyclopsctl.phase_exit import resolve_run_exit_code
from cyclopsctl.phases.evaluate import evaluate_gate
from cyclopsctl.phases.gate_runner import GateRunResult
from cyclopsctl.phases.predicates import gate_is_cleared
from cyclopsctl.phases.replan_gate import run_pending_gate_replan
from cyclopsctl.phases.replan_log import resolve_replan_log_path
from cyclopsctl.phases.replan_stuck import run_stuck_replan
from cyclopsctl.phases.state import load_phase_state, resolve_phase_state_path
from cyclopsctl.routing import ComplexityReport, ModelRouter
from cyclopsctl.session import CycleSession
from cyclopsctl.tasks.cli import get_next_task
from cyclopsctl.tasks.store import load_tag_tasks
from cursor_sdk import ModelSelection

from tests.fixtures.phased_math_queue import (
    MATH_TASK_TOTAL,
    GateScriptHooks,
    install_phased_math_queue,
    phase_name_for_task_id,
)
from tests.test_loop import _FakeAgent, _reset_agent_counter  # noqa: F401
from tests.test_replan_stuck import _FakeRun as ReplanFakeRun

TAG = "master"
BLOCKED_CALIBRATE_ID = 50
DEFERRED_BLOCKER_ID = 116

_GATE_BY_PHASE = {
    "calibrate": "G0",
    "discover": "G1",
    "close": "G2",
}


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


def _config(root: Path, *, cycles: int = 200):
    return build_run_config(
        {
            "cycles": cycles,
            "project_root": root,
            "first_prompt": root / "prompts" / "first.md",
            "current_handover": root / "current-handover-prompt.md",
            "update_handover": root / "update-handover-prompt.md",
            "task_source": "sequential",
            "tag": TAG,
            "verification_run_by": "off",
        }
    )


def _seed_run_scaffold(root: Path) -> None:
    (root / "prompts").mkdir(parents=True)
    (root / ".cyclopsctl" / "reports").mkdir(parents=True)
    (root / "prompts" / "first.md").write_text("# First\n", encoding="utf-8")
    (root / "current-handover-prompt.md").write_text(
        "# Task ID: 1\n\nUnattended acceptance run.\n",
        encoding="utf-8",
    )
    (root / "update-handover-prompt.md").write_text("# Update\n", encoding="utf-8")
    (root / ".cyclopsctl" / "reports" / "complexity-report.json").write_text(
        '{"complexityAnalysis": []}', encoding="utf-8"
    )
    tasks_state = root / ".cyclopsctl" / "tasks" / "state.json"
    tasks_state.parent.mkdir(parents=True, exist_ok=True)
    tasks_state.write_text(json.dumps({"currentTag": TAG}) + "\n", encoding="utf-8")


def _mutate_acceptance_queue(tasks: list[dict[str, Any]]) -> None:
    """Insert a deferred calibrate blocker and a stuck dependency on task 50."""
    by_id = {task["id"]: task for task in tasks}
    tasks.append(
        {
            "id": DEFERRED_BLOCKER_ID,
            "title": "deferred calibrate blocker",
            "status": "deferred",
            "dependencies": [],
            "phase": "calibrate",
        }
    )
    blocked = by_id[BLOCKED_CALIBRATE_ID]
    deps = list(blocked.get("dependencies") or [])
    if DEFERRED_BLOCKER_ID not in deps:
        deps.append(DEFERRED_BLOCKER_ID)
    blocked["dependencies"] = deps


def _empty_patch() -> str:
    return json.dumps({"summary": "no change", "ops": []})


def _gate_g0_add_patch() -> str:
    return json.dumps(
        {
            "summary": "add one calibrate task after orient gate",
            "ops": [
                {
                    "op": "add",
                    "ref": "calibrate-follow-up",
                    "task": {
                        "title": "gate-replan calibrate extra",
                        "description": "extra calibrate work",
                        "details": "acceptance fixture",
                        "testStrategy": "pytest",
                        "priority": "medium",
                        "dependencies": ["41"],
                        "complexity": 5,
                    },
                    "reason": "orient gate follow-up",
                }
            ],
        }
    )


def _stuck_clear_blocked_dep() -> str:
    return json.dumps(
        {
            "summary": "drop deferred blocker dependency",
            "ops": [
                {
                    "op": "edit",
                    "id": str(BLOCKED_CALIBRATE_ID),
                    "set": {"dependencies": ["49"]},
                    "reason": "dependency is deferred and blocks the phase",
                }
            ],
        }
    )


class _ScriptedReplanReply:
    def __init__(self, replies: list[str]) -> None:
        self._remaining = list(replies)
        self.prompts: list[str] = []

    def create_agent(self, **_kwargs: Any):
        return _FakeAgent()

    def send_fn(self, _agent: _FakeAgent, prompt: str) -> ReplanFakeRun:
        self.prompts.append(prompt)
        if not self._remaining:
            raise AssertionError("unexpected replan agent call")
        return ReplanFakeRun(self._remaining.pop(0), run_id=f"run-{len(self.prompts)}")


def _mechanical_pass(calls: list[str]):
    def run(command: str, **kwargs):
        calls.append(kwargs["gate_id"])
        return GateRunResult(
            command=command,
            gate_id=kwargs["gate_id"],
            phase_name=kwargs["phase_name"],
            skipped_task_ids=tuple(kwargs.get("skipped_task_ids") or ()),
            exit_code=0,
            duration_seconds=0.0,
            log_path=kwargs["project_root"] / ".cyclopsctl" / "logs" / f"{kwargs['gate_id']}.log",
            output_tail="",
        )

    return run


def _load_gate_cleared(root: Path) -> set[str]:
    phase_state = load_phase_state(resolve_phase_state_path(root), TAG)
    cleared: set[str] = set()
    for gate_id in ("G0", "G1", "G2"):
        runtime = phase_state.gate_state(gate_id)
        if gate_is_cleared(runtime):
            cleared.add(gate_id)
    return cleared


def _phase_for_task(root: Path, task_id: int) -> str | None:
    try:
        return phase_name_for_task_id(task_id)
    except ValueError:
        tasks = load_tag_tasks(root / ".cyclopsctl" / "tasks" / "tasks.json", tag=TAG)
        phase = next((task.get("phase") for task in tasks if task.get("id") == task_id), None)
        return phase if isinstance(phase, str) else None


def _refresh_gate_cleared(root: Path, gate_cleared: set[str]) -> None:
    for gate_id in _load_gate_cleared(root):
        gate_cleared.add(gate_id)


def _assert_task_ran_after_gate_cleared(
    root: Path,
    *,
    task_id: int,
    gate_cleared: set[str],
) -> None:
    phase = _phase_for_task(root, task_id)
    required = _GATE_BY_PHASE.get(phase or "")
    if required is not None:
        assert required in gate_cleared, (
            f"task {task_id} in phase {phase!r} ran before gate {required} was cleared"
        )


@pytest.fixture
def acceptance_project(tmp_path: Path) -> Path:
    root = tmp_path / "accept-unattended"
    _seed_run_scaffold(root)
    install_phased_math_queue(
        root,
        hooks=GateScriptHooks(),
        mutate_tasks=_mutate_acceptance_queue,
    )
    return root


def test_unattended_phased_run_exits_zero_with_replan_and_stuck(
    acceptance_project: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = acceptance_project
    gate_calls: list[str] = []
    gate_cleared: set[str] = set()
    gate_replan = _ScriptedReplanReply([_gate_g0_add_patch(), _empty_patch(), _empty_patch()])
    stuck_replan = _ScriptedReplanReply([_stuck_clear_blocked_dep()])

    fake_model = ModelSelection(id="composer-acceptance-test")
    monkeypatch.setattr(
        "cyclopsctl.phases.replan_gate.resolve_replan_model",
        lambda *args, **kwargs: fake_model,
    )
    monkeypatch.setattr(
        "cyclopsctl.phases.replan_stuck.resolve_replan_model",
        lambda *args, **kwargs: fake_model,
    )

    monkeypatch.setattr(
        "cyclopsctl.phases.evaluate.run_gate_mechanical_command",
        _mechanical_pass(gate_calls),
    )

    real_evaluate = evaluate_gate

    def _tracked_evaluate(*args: Any, **kwargs: Any):
        result = real_evaluate(*args, **kwargs)
        if result.outcome == "passed":
            _refresh_gate_cleared(root, gate_cleared)
        return result

    monkeypatch.setattr("cyclopsctl.phases.evaluate.evaluate_gate", _tracked_evaluate)

    real_gate_replan = run_pending_gate_replan
    real_stuck_replan = run_stuck_replan
    gate_replan_count = 0
    stuck_replan_count = 0

    def _wrapped_gate_replan(*args: Any, **kwargs: Any):
        nonlocal gate_replan_count
        gate_replan_count += 1
        kwargs.setdefault("create_agent", gate_replan.create_agent)
        kwargs.setdefault("send_fn", gate_replan.send_fn)
        result = real_gate_replan(*args, **kwargs)
        if result.ran:
            _refresh_gate_cleared(root, gate_cleared)
        return result

    def _wrapped_stuck_replan(*args: Any, **kwargs: Any):
        nonlocal stuck_replan_count
        stuck_replan_count += 1
        kwargs.setdefault("create_agent", stuck_replan.create_agent)
        kwargs.setdefault("send_fn", stuck_replan.send_fn)
        result = real_stuck_replan(*args, **kwargs)
        if result.ran:
            _refresh_gate_cleared(root, gate_cleared)
        return result

    monkeypatch.setattr("cyclopsctl.phases.replan_gate.run_pending_gate_replan", _wrapped_gate_replan)
    monkeypatch.setattr("cyclopsctl.phases.replan_stuck.run_stuck_replan", _wrapped_stuck_replan)

    real_single_cycle = __import__("cyclopsctl.loop", fromlist=["_run_single_cycle"])._run_single_cycle

    def _tracked_single_cycle(*args: Any, **kwargs: Any):
        outcome = real_single_cycle(*args, **kwargs)
        _assert_task_ran_after_gate_cleared(
            root,
            task_id=outcome.task_id,
            gate_cleared=gate_cleared,
        )
        return outcome

    monkeypatch.setattr("cyclopsctl.loop._run_single_cycle", _tracked_single_cycle)

    def _session_factory(**kwargs) -> CycleSession:
        return CycleSession(
            project_root=root,
            model=kwargs["model"],
            create_agent=lambda **_kw: _FakeAgent(),
        )

    result = run_cycles(
        _config(root, cycles=200),
        router=_router(),
        session_factory=_session_factory,
    )

    assert resolve_run_exit_code(result) == 0
    assert result.empty_queue is True
    assert result.phase_stop is None
    assert gate_calls == ["G0", "G1", "G2"]
    assert gate_replan_count == 3
    assert stuck_replan_count >= 1

    tasks = load_tag_tasks(root / ".cyclopsctl" / "tasks" / "tasks.json", tag=TAG)
    by_id = {task["id"]: task for task in tasks}
    assert by_id[BLOCKED_CALIBRATE_ID]["status"] == "done"
    assert DEFERRED_BLOCKER_ID in by_id
    assert by_id[DEFERRED_BLOCKER_ID]["status"] == "deferred"
    added = [task for task in tasks if task.get("title") == "gate-replan calibrate extra"]
    assert len(added) == 1
    assert added[0]["status"] == "done"

    pending_or_active = [
        task
        for task in tasks
        if task.get("status") in {"pending", "in-progress"}
    ]
    assert pending_or_active == []

    follow = get_next_task(root, tag=TAG)
    assert follow.found is False

    handover = (root / "current-handover-prompt.md").read_text(encoding="utf-8")
    assert "queue" in handover.lower() and "complete" in handover.lower()

    replan_lines = [
        line
        for line in resolve_replan_log_path(root).read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert any(json.loads(line)["kind"] == "gate" for line in replan_lines)
    stuck_outcomes = [
        json.loads(line)["outcome"]
        for line in replan_lines
        if json.loads(line).get("kind") == "stuck"
    ]
    assert stuck_outcomes.count("applied") == 1

    assert result.completed_cycles == MATH_TASK_TOTAL + 1  # gate-added calibrate task