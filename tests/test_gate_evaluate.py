"""Tests for ``phases.evaluate``."""

from __future__ import annotations

from pathlib import Path

from cyclopsctl.phases.definitions import PhaseDefinition, PhaseGate, PhasesConfig
from cyclopsctl.phases.evaluate import evaluate_gate
from cyclopsctl.phases.gate_runner import ENV_SKIPPED_TASK_IDS
from cyclopsctl.phases.state import PhaseTagState, load_phase_state
from cyclopsctl.tasks.store import load_tag_tasks, save_tag_tasks
from cyclopsctl.verification import VerificationResult


def _config(*phases: PhaseDefinition, tag: str = "math") -> PhasesConfig:
    return PhasesConfig(tag=tag, phases=phases)


def _phase(name: str, gate: PhaseGate | None) -> PhaseDefinition:
    return PhaseDefinition(name=name, gate=gate)


def _task(task_id: int, phase: str, status: str) -> dict:
    return {"id": task_id, "title": f"t{task_id}", "status": status, "phase": phase, "dependencies": []}


def _ok(**overrides) -> VerificationResult:
    payload = dict(
        command="check",
        exit_code=0,
        duration_seconds=0.1,
        log_path=Path("gate.log"),
        output_tail="ok",
    )
    payload.update(overrides)
    return VerificationResult(**payload)


def _math_phases(*, mechanical: str | None, human: bool = False) -> PhasesConfig:
    return _config(
        _phase("orient", PhaseGate(id="G0", mechanical=mechanical, human=human, replan=True)),
        _phase("calibrate", PhaseGate(id="G1", mechanical=mechanical, replan=True)),
        _phase("discover", PhaseGate(id="G2", replan=True)),
        _phase("close", PhaseGate(id="G3", replan=False)),
    )


def test_exit_zero_passes_and_sets_replan_pending(tmp_path: Path):
    tasks = [
        _task(1, "orient", "done"),
        _task(2, "calibrate", "pending"),
    ]
    state = PhaseTagState(tag="math")
    calls: list[str] = []

    def runner(command: str, **kwargs) -> VerificationResult:
        calls.append(command)
        return _ok(exit_code=0)

    result = evaluate_gate(
        tmp_path,
        config=_math_phases(mechanical="python check.py"),
        tag_state=state,
        tasks=tasks,
        phase_name="orient",
        runner=runner,
        persist=False,
    )
    assert result.outcome == "passed"
    assert result.process_exit == 0
    assert calls == ["python check.py"]
    gate = state.gates["G0"]
    assert gate.state == "passed"
    assert gate.replan == "pending"
    assert tasks[1]["status"] == "pending"


def test_exit_two_fails_and_defers_discover_and_close_pending_only(tmp_path: Path):
    tasks = [
        _task(1, "orient", "done"),
        _task(2, "calibrate", "done"),
        _task(3, "discover", "pending"),
        _task(4, "discover", "in-progress"),
        _task(5, "close", "pending"),
        _task(6, "close", "done"),
    ]
    tasks_path = tmp_path / "tasks.json"
    phase_path = tmp_path / "phase-state.json"
    save_tag_tasks(tasks_path, tasks, tag="math", merge=False)
    state = PhaseTagState(tag="math")

    def runner(command: str, **kwargs) -> VerificationResult:
        return _ok(exit_code=2, log_path=tmp_path / "gate-G0-1.log")

    result = evaluate_gate(
        tmp_path,
        config=_math_phases(mechanical="python check.py"),
        tag_state=state,
        tasks=tasks,
        phase_name="orient",
        tasks_path=tasks_path,
        phase_state_path=phase_path,
        runner=runner,
    )
    assert result.outcome == "failed"
    assert result.deferred_task_ids == (3, 5)
    assert [task["status"] for task in tasks] == [
        "done",
        "done",
        "deferred",
        "in-progress",
        "deferred",
        "done",
    ]
    stored = load_tag_tasks(tasks_path, tag="math")
    assert [task["status"] for task in stored] == [task["status"] for task in tasks]
    loaded = load_phase_state(phase_path, "math")
    gate = loaded.gates["G0"]
    assert gate.state == "failed"
    assert gate.deferred_task_ids == (3, 5)
    assert gate.exit_code == 2
    assert gate.replan is None

    def boom(command: str, **kwargs) -> VerificationResult:
        raise AssertionError("passed/failed gate must not be re-evaluated")

    again = evaluate_gate(
        tmp_path,
        config=_math_phases(mechanical="python check.py"),
        tag_state=loaded,
        tasks=stored,
        phase_name="orient",
        tasks_path=tasks_path,
        phase_state_path=phase_path,
        runner=boom,
    )
    assert again.outcome == "unchanged"


def test_timeout_leaves_gate_pending_and_defers_nothing(tmp_path: Path):
    tasks = [
        _task(1, "orient", "done"),
        _task(2, "discover", "pending"),
    ]
    tasks_path = tmp_path / "tasks.json"
    phase_path = tmp_path / "phase-state.json"
    save_tag_tasks(tasks_path, tasks, tag="math", merge=False)
    state = PhaseTagState(tag="math")

    def runner(command: str, **kwargs) -> VerificationResult:
        return _ok(exit_code=None, timed_out=True)

    result = evaluate_gate(
        tmp_path,
        config=_math_phases(mechanical="python check.py"),
        tag_state=state,
        tasks=tasks,
        phase_name="orient",
        tasks_path=tasks_path,
        phase_state_path=phase_path,
        runner=runner,
    )
    assert result.outcome == "error"
    assert result.process_exit == 2
    assert tasks[1]["status"] == "pending"
    assert state.gates["G0"].state == "pending"
    assert state.gates["G0"].deferred_task_ids == ()
    stored = load_tag_tasks(tasks_path, tag="math")
    assert stored[1]["status"] == "pending"


def test_deferred_in_settled_phase_without_mechanical_waits(tmp_path: Path):
    tasks = [
        _task(1, "orient", "done"),
        _task(2, "orient", "deferred"),
    ]
    state = PhaseTagState(tag="math")
    result = evaluate_gate(
        tmp_path,
        config=_math_phases(mechanical=None),
        tag_state=state,
        tasks=tasks,
        phase_name="orient",
        persist=False,
    )
    assert result.outcome == "waiting"
    assert result.process_exit == 3
    gate = state.gates["G0"]
    assert gate.state == "waiting"
    assert gate.waiting_for == "decision"
    assert gate.reason == "phase settled with skipped tasks 2; no mechanical check"
    assert tasks[1]["status"] == "deferred"


def test_passing_mechanical_receives_skipped_ids(tmp_path: Path):
    tasks = [
        _task(1, "orient", "done"),
        _task(8, "orient", "deferred"),
    ]
    seen: dict[str, str] = {}

    def runner(command: str, **kwargs) -> VerificationResult:
        env = kwargs["env"]
        seen["skipped"] = env[ENV_SKIPPED_TASK_IDS]
        return _ok(exit_code=0)

    result = evaluate_gate(
        tmp_path,
        config=_math_phases(mechanical="python check.py"),
        tag_state=PhaseTagState(tag="math"),
        tasks=tasks,
        phase_name="orient",
        runner=runner,
        persist=False,
    )
    assert result.outcome == "passed"
    assert seen["skipped"] == "8"


def test_failed_gate_second_evaluate_does_not_run_mechanical(tmp_path: Path) -> None:
    """PRD: a failed gate is not re-evaluated; the mechanical command does not run again."""
    tasks = [
        _task(1, "orient", "done"),
        _task(2, "calibrate", "pending"),
    ]
    tasks_path = tmp_path / "tasks.json"
    phase_path = tmp_path / "phase-state.json"
    save_tag_tasks(tasks_path, tasks, tag="math", merge=False)
    state = PhaseTagState(tag="math")
    calls: list[str] = []

    def runner(command: str, **kwargs) -> VerificationResult:
        calls.append(command)
        return _ok(exit_code=2, log_path=tmp_path / "gate-G0-1.log")

    first = evaluate_gate(
        tmp_path,
        config=_math_phases(mechanical="python check.py"),
        tag_state=state,
        tasks=tasks,
        phase_name="orient",
        tasks_path=tasks_path,
        phase_state_path=phase_path,
        runner=runner,
    )
    assert first.outcome == "failed"
    assert calls == ["python check.py"]

    loaded = load_phase_state(phase_path, "math")
    stored = load_tag_tasks(tasks_path, tag="math")

    def boom(command: str, **kwargs) -> VerificationResult:
        raise AssertionError("failed gate must not invoke mechanical command again")

    second = evaluate_gate(
        tmp_path,
        config=_math_phases(mechanical="python check.py"),
        tag_state=loaded,
        tasks=stored,
        phase_name="orient",
        tasks_path=tasks_path,
        phase_state_path=phase_path,
        runner=boom,
    )
    assert second.outcome == "unchanged"
    assert calls == ["python check.py"]
