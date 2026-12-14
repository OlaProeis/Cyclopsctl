"""Pre-brake mechanical phase-gate recovery in ``phases.evaluate`` and ``loop``."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from cyclopsctl.config import build_run_config
from cyclopsctl.logging import DEFAULT_CYCLE_LOGGER
from cyclopsctl.loop import RunLoopResult, _RecoveryRun, _evaluate_settled_pending_gate, _recovery_run
from cyclopsctl.phases.definitions import PhaseDefinition, PhaseGate, PhasesConfig, resolve_phases_json_path
from cyclopsctl.phases.evaluate import EXIT_FAILED, evaluate_gate
from cyclopsctl.phases.gate_runner import GateRunResult
from cyclopsctl.phases.state import GateRuntimeState, PhaseTagState, save_phase_state
from cyclopsctl.recovery import LoopGuard, RecoveryResult
from cyclopsctl.tasks.store import save_tag_tasks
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
        _phase("calibrate", PhaseGate(id="G1", replan=True)),
    )


def test_mechanical_fail_recovery_resolved_rerun_passes(tmp_path: Path) -> None:
    tasks = [_task(1, "orient", "done"), _task(2, "calibrate", "pending")]
    state = PhaseTagState(tag="math")
    attempts = {"n": 0}
    recovery_calls: list[tuple[Path, str]] = []

    def pre_brake(run: GateRunResult, command: str) -> str:
        recovery_calls.append((run.log_path, command))
        return "resolved"

    def runner(command: str, **kwargs) -> VerificationResult:
        attempts["n"] += 1
        if attempts["n"] == 1:
            return _ok(exit_code=1, log_path=tmp_path / "gate-G0-1.log")
        return _ok(exit_code=0)

    result = evaluate_gate(
        tmp_path,
        config=_math_phases(mechanical="python check.py"),
        tag_state=state,
        tasks=tasks,
        phase_name="orient",
        runner=runner,
        persist=False,
        pre_brake_recovery=pre_brake,
    )
    assert result.outcome == "passed"
    assert result.process_exit == 0
    assert attempts["n"] == 2
    assert len(recovery_calls) == 1
    assert recovery_calls[0][1] == "python check.py"
    assert recovery_calls[0][0].name == "gate-G0-1.log"
    assert state.gates["G0"].state == "passed"
    assert tasks[1]["status"] == "pending"


def test_mechanical_fail_recovery_resolved_rerun_still_fails_brake(tmp_path: Path) -> None:
    tasks = [
        _task(1, "orient", "done"),
        _task(2, "calibrate", "pending"),
        _task(3, "calibrate", "pending"),
    ]
    state = PhaseTagState(tag="math")
    attempts = {"n": 0}

    def pre_brake(_run: GateRunResult, _command: str) -> str:
        return "resolved"

    def runner(command: str, **kwargs) -> VerificationResult:
        attempts["n"] += 1
        return _ok(exit_code=2, log_path=tmp_path / f"gate-{attempts['n']}.log")

    result = evaluate_gate(
        tmp_path,
        config=_math_phases(mechanical="python check.py"),
        tag_state=state,
        tasks=tasks,
        phase_name="orient",
        runner=runner,
        persist=False,
        pre_brake_recovery=pre_brake,
    )
    assert result.outcome == "failed"
    assert result.process_exit == EXIT_FAILED
    assert attempts["n"] == 2
    assert tasks[1]["status"] == "deferred"
    assert tasks[2]["status"] == "deferred"
    assert state.gates["G0"].state == "failed"


@pytest.mark.parametrize("action", ["capped", "halt", None])
def test_recovery_disabled_or_non_resume_applies_brake_immediately(
    tmp_path: Path, action: str | None
) -> None:
    tasks = [_task(1, "orient", "done"), _task(2, "calibrate", "pending")]
    state = PhaseTagState(tag="math")
    runs = {"n": 0}

    def runner(command: str, **kwargs) -> VerificationResult:
        runs["n"] += 1
        return _ok(exit_code=1)

    kwargs: dict = dict(
        project_root=tmp_path,
        config=_math_phases(mechanical="python check.py"),
        tag_state=state,
        tasks=tasks,
        phase_name="orient",
        runner=runner,
        persist=False,
    )
    if action is None:
        kwargs["pre_brake_recovery"] = None
    else:

        def pre_brake(_run: GateRunResult, _cmd: str) -> str:
            return action

        kwargs["pre_brake_recovery"] = pre_brake

    result = evaluate_gate(**kwargs)
    assert result.outcome == "failed"
    assert result.process_exit == EXIT_FAILED
    assert runs["n"] == 1
    assert state.gates["G0"].state == "failed"


def test_human_gate_waiting_never_calls_recovery(tmp_path: Path) -> None:
    tasks = [_task(1, "orient", "done")]
    state = PhaseTagState(tag="math")
    called = False

    def pre_brake(_run: GateRunResult, _command: str) -> str:
        nonlocal called
        called = True
        return "resolved"

    def runner(command: str, **kwargs) -> VerificationResult:
        return _ok(exit_code=0)

    result = evaluate_gate(
        tmp_path,
        config=_math_phases(mechanical="python check.py", human=True),
        tag_state=state,
        tasks=tasks,
        phase_name="orient",
        runner=runner,
        persist=False,
        pre_brake_recovery=pre_brake,
    )
    assert result.outcome == "waiting"
    assert result.process_exit == 3
    assert called is False


def test_loop_wires_pre_brake_recovery_to_run_recovery(tmp_path: Path, monkeypatch) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    (root / "current-handover-prompt.md").write_text("# Task ID: 1\n", encoding="utf-8")
    (root / "update-handover-prompt.md").write_text("# Update\n", encoding="utf-8")
    (root / ".cyclopsctl" / "reports").mkdir(parents=True)
    (root / ".cyclopsctl" / "reports" / "complexity-report.json").write_text(
        '{"complexityAnalysis": []}',
        encoding="utf-8",
    )
    phases_path = resolve_phases_json_path(root)
    phases_path.parent.mkdir(parents=True, exist_ok=True)
    phases_path.write_text(
        json.dumps(
            {
                "math": {
                    "phases": [
                        {"name": "orient", "gate": {"id": "G0", "mechanical": "python gate.py", "replan": False}},
                        {"name": "done"},
                    ]
                }
            }
        ),
        encoding="utf-8",
    )
    save_tag_tasks(
        phases_path.parent / "tasks.json",
        [_task(1, "orient", "done"), _task(2, "done", "pending")],
        tag="math",
        merge=False,
    )
    save_phase_state(
        phases_path.parent / "phase-state.json",
        PhaseTagState(tag="math", gates={"G0": GateRuntimeState(state="pending")}),
        merge=False,
    )

    cfg = build_run_config(
        {
            "project_root": root,
            "tag": "math",
            "cycles": 1,
            "current_handover": root / "current-handover-prompt.md",
            "update_handover": root / "update-handover-prompt.md",
        }
    )
    result = RunLoopResult(completed_cycles=0)
    recovery_calls: list[str] = []

    def fake_recovery(*_args, **_kwargs) -> RecoveryResult:
        recovery_calls.append("called")
        return RecoveryResult(
            action="capped",
            diagnosis="cap",
            add_paths=(),
            target_task_id=None,
            incident_key="gate:G0",
            agent_id=None,
            run_id=None,
        )

    mechanical_calls = {"n": 0}

    def fake_mechanical(*_args, **kwargs) -> GateRunResult:
        mechanical_calls["n"] += 1
        return GateRunResult(
            command="python gate.py",
            gate_id="G0",
            phase_name="orient",
            skipped_task_ids=(),
            exit_code=1,
            duration_seconds=0.1,
            log_path=root / "gate.log",
            output_tail="fail",
        )

    monkeypatch.setattr(
        "cyclopsctl.phases.evaluate.run_gate_mechanical_command",
        fake_mechanical,
    )

    recovery_state = _RecoveryRun(
        config=cfg,
        guard=LoopGuard(3),
        incident_attempts={},
        run_recovery_attempts=0,
        api_key="test-key",
        run_recovery_fn=fake_recovery,
        stop_requested=None,
        result=result,
    )
    token = _recovery_run.set(recovery_state)
    try:
        eval_result = _evaluate_settled_pending_gate(
            cfg,
            tag="math",
            raw_get_next_task=lambda **_: None,
            resume_exclude=set(),
            log=DEFAULT_CYCLE_LOGGER,
        )
        assert eval_result is not None
        assert eval_result.outcome == "failed"
        assert recovery_calls == ["called"]
        assert mechanical_calls["n"] == 1
    finally:
        _recovery_run.reset(token)