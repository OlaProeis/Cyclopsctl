"""PRD acceptance scenario 3: human G0 waiting, decide continue, calibrate unlock."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from cyclopsctl.cli import main
from cyclopsctl.config import build_run_config
from cyclopsctl.loop import run_cycles
from cyclopsctl.models import COMPOSER_MODEL_ID, ModelCapabilities
from cyclopsctl.phase_exit import resolve_run_exit_code
from cyclopsctl.phases.evaluate import evaluate_gate
from cyclopsctl.phases.gate_runner import GateRunResult
from cyclopsctl.phases.predicates import gate_is_cleared
from cyclopsctl.phases.state import load_phase_state, resolve_phase_state_path
from cyclopsctl.routing import ComplexityReport, ModelRouter
from cyclopsctl.session import CycleSession
from cyclopsctl.tasks.store import load_tag_tasks
from cursor_sdk import ModelSelection

from tests.fixtures.phased_math_queue import (
    MATH_PHASE_COUNTS,
    GateScriptHooks,
    install_phased_math_queue,
    phase_name_for_task_id,
)
from tests.test_loop import _FakeAgent, _reset_agent_counter  # noqa: F401

TAG = "master"
_ORIENT_DONE_CYCLES = MATH_PHASE_COUNTS["orient"]
_FIRST_CALIBRATE_TASK_ID = _ORIENT_DONE_CYCLES + 1
_FIRST_DISCOVER_TASK_ID = (
    MATH_PHASE_COUNTS["orient"] + MATH_PHASE_COUNTS["calibrate"] + 1
)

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


def _config(root: Path, *, cycles: int) -> Any:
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
        "# Task ID: 1\n\nHuman gate acceptance run.\n",
        encoding="utf-8",
    )
    (root / "update-handover-prompt.md").write_text("# Update\n", encoding="utf-8")
    (root / ".cyclopsctl" / "reports" / "complexity-report.json").write_text(
        '{"complexityAnalysis": []}', encoding="utf-8"
    )
    tasks_state = root / ".cyclopsctl" / "tasks" / "state.json"
    tasks_state.parent.mkdir(parents=True, exist_ok=True)
    tasks_state.write_text(json.dumps({"currentTag": TAG}) + "\n", encoding="utf-8")


def _mechanical_pass(calls: list[str]):
    def run(command: str, **kwargs: Any) -> GateRunResult:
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


def _refresh_gate_cleared(root: Path, gate_cleared: set[str]) -> None:
    for gate_id in _load_gate_cleared(root):
        gate_cleared.add(gate_id)


def _phase_for_task(root: Path, task_id: int) -> str | None:
    try:
        return phase_name_for_task_id(task_id)
    except ValueError:
        tasks = load_tag_tasks(root / ".cyclopsctl" / "tasks" / "tasks.json", tag=TAG)
        phase = next((task.get("phase") for task in tasks if task.get("id") == task_id), None)
        return phase if isinstance(phase, str) else None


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
def human_acceptance_project(tmp_path: Path) -> Path:
    root = tmp_path / "accept-human"
    _seed_run_scaffold(root)
    install_phased_math_queue(
        root,
        hooks=GateScriptHooks(
            g0_human=True,
            g0_replan=False,
            g1_replan=False,
            g2_replan=False,
        ),
    )
    return root


def test_human_g0_waiting_decide_continue_unlocks_calibrate(
    human_acceptance_project: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = human_acceptance_project
    gate_calls: list[str] = []
    gate_cleared: set[str] = set()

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

    def _session_factory(**kwargs: Any) -> CycleSession:
        return CycleSession(
            project_root=root,
            model=kwargs["model"],
            create_agent=lambda **_kw: _FakeAgent(),
        )

    first = run_cycles(
        _config(root, cycles=115),
        router=_router(),
        session_factory=_session_factory,
    )

    assert resolve_run_exit_code(first) == 3
    assert first.phase_stop == "waiting"
    assert first.empty_queue is False
    assert first.completed_cycles == _ORIENT_DONE_CYCLES
    assert gate_calls == ["G0"]

    g0 = load_phase_state(resolve_phase_state_path(root), TAG).gate_state("G0")
    assert g0.state == "waiting"
    assert g0.waiting_for == "decision"

    tasks = load_tag_tasks(root / ".cyclopsctl" / "tasks" / "tasks.json", tag=TAG)
    calibrate_pending = [
        t for t in tasks if t.get("phase") == "calibrate" and t.get("status") == "pending"
    ]
    discover_pending = [
        t for t in tasks if t.get("phase") == "discover" and t.get("status") == "pending"
    ]
    assert len(calibrate_pending) == MATH_PHASE_COUNTS["calibrate"]
    assert len(discover_pending) == MATH_PHASE_COUNTS["discover"]

    decide_code = main(
        [
            "phases",
            "decide",
            "--id",
            "G0",
            "--decision",
            "continue",
            "--project-root",
            str(root),
        ]
    )
    assert decide_code == 0

    g0 = load_phase_state(resolve_phase_state_path(root), TAG).gate_state("G0")
    assert g0.state == "passed"
    gate_cleared.add("G0")

    calibrate_ran: list[int] = []
    discover_ran_before_g1: list[int] = []

    real_single_cycle = __import__("cyclopsctl.loop", fromlist=["_run_single_cycle"])._run_single_cycle

    def _tracked_single_cycle(*args: Any, **kwargs: Any):
        outcome = real_single_cycle(*args, **kwargs)
        task_id = outcome.task_id
        phase = phase_name_for_task_id(task_id)
        if phase == "calibrate":
            calibrate_ran.append(task_id)
        if phase == "discover" and "G1" not in gate_cleared:
            discover_ran_before_g1.append(task_id)
        _assert_task_ran_after_gate_cleared(
            root,
            task_id=task_id,
            gate_cleared=gate_cleared,
        )
        return outcome

    monkeypatch.setattr("cyclopsctl.loop._run_single_cycle", _tracked_single_cycle)

    second = run_cycles(
        _config(root, cycles=200),
        router=_router(),
        session_factory=_session_factory,
    )

    assert discover_ran_before_g1 == []
    assert len(calibrate_ran) == MATH_PHASE_COUNTS["calibrate"]
    assert calibrate_ran[0] == _FIRST_CALIBRATE_TASK_ID
    assert calibrate_ran[-1] == _FIRST_DISCOVER_TASK_ID - 1
    assert "G1" in gate_calls
    assert "G1" in gate_cleared