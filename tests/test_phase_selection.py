"""Tests for phase-aware task eligibility."""

from __future__ import annotations

from cyclopsctl.phases.definitions import PhaseDefinition, PhaseGate, PhasesConfig
from cyclopsctl.phases.selection import (
    EligibilityCandidate,
    PhasesContext,
    dependencies_satisfied,
    eligibility_block_reason,
    task_eligible,
)
from cyclopsctl.phases.state import GateRuntimeState, PhaseTagState
TAG = "master"


def _orient_calibrate_close_config() -> PhasesConfig:
    return PhasesConfig(
        tag=TAG,
        phases=(
            PhaseDefinition(
                name="orient",
                gate=PhaseGate(id="G0", mechanical="python scripts/gate_g0.py"),
            ),
            PhaseDefinition(name="calibrate", gate=PhaseGate(id="G1")),
            PhaseDefinition(name="close"),
        ),
    )


def _ctx(
    config: PhasesConfig | None,
    *,
    gates: dict[str, GateRuntimeState] | None = None,
) -> PhasesContext:
    if config is None:
        return PhasesContext(config=None)
    return PhasesContext(
        config=config,
        tag_state=PhaseTagState(tag=config.tag, gates=gates or {}),
    )


def test_g0_pending_blocks_calibrate_task_even_when_deps_done() -> None:
    config = _orient_calibrate_close_config()
    gates = {"G0": GateRuntimeState(state="pending")}
    ctx = _ctx(config, gates=gates)
    tasks_by_id = {
        "1": {"id": 1, "status": "done", "phase": "orient"},
        "2": {
            "id": 2,
            "status": "pending",
            "phase": "calibrate",
            "dependencies": ["1"],
        },
    }
    calibrate = tasks_by_id["2"]
    assert dependencies_satisfied(calibrate, tasks_by_id=tasks_by_id)
    assert not task_eligible(calibrate, tasks_by_id, ctx)
    reason = eligibility_block_reason(
        EligibilityCandidate(task=calibrate, tasks_by_id=tasks_by_id, phases_ctx=ctx)
    )
    assert reason == "phase 'calibrate' waits on gate G0 (pending)"


def test_unphased_task_eligible_while_gate_waiting() -> None:
    config = _orient_calibrate_close_config()
    gates = {"G0": GateRuntimeState(state="waiting", waiting_for="decision")}
    ctx = _ctx(config, gates=gates)
    tasks_by_id = {
        "99": {"id": 99, "status": "pending"},
    }
    unphased = tasks_by_id["99"]
    assert task_eligible(unphased, tasks_by_id, ctx)
    assert eligibility_block_reason(
        EligibilityCandidate(task=unphased, tasks_by_id=tasks_by_id, phases_ctx=ctx)
    ) is None


def test_no_phases_config_uses_legacy_eligibility_only() -> None:
    ctx = _ctx(None)
    tasks_by_id = {
        "3": {"id": 3, "status": "pending", "dependencies": ["2"]},
        "2": {"id": 2, "status": "pending"},
    }
    blocked = tasks_by_id["3"]
    assert not task_eligible(blocked, tasks_by_id, ctx)
    assert task_eligible(tasks_by_id["2"], tasks_by_id, ctx)
    reason = eligibility_block_reason(
        EligibilityCandidate(task=blocked, tasks_by_id=tasks_by_id, phases_ctx=ctx)
    )
    assert reason is not None
    assert "2 (pending)" in reason


def test_calibrate_open_after_g0_passed() -> None:
    config = _orient_calibrate_close_config()
    gates = {"G0": GateRuntimeState(state="passed", replan="applied")}
    ctx = _ctx(config, gates=gates)
    tasks_by_id = {
        "1": {"id": 1, "status": "done", "phase": "orient"},
        "2": {
            "id": 2,
            "status": "pending",
            "phase": "calibrate",
            "dependencies": ["1"],
        },
    }
    calibrate = tasks_by_id["2"]
    assert task_eligible(calibrate, tasks_by_id, ctx)


def test_gate_waiting_reason_uses_gate_state() -> None:
    config = _orient_calibrate_close_config()
    gates = {"G0": GateRuntimeState(state="waiting", waiting_for="decision")}
    ctx = _ctx(config, gates=gates)
    task = {
        "id": 5,
        "status": "pending",
        "phase": "calibrate",
        "dependencies": [],
    }
    reason = eligibility_block_reason(
        EligibilityCandidate(task=task, tasks_by_id={}, phases_ctx=ctx)
    )
    assert reason == "phase 'calibrate' waits on gate G0 (waiting)"