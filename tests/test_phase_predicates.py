"""Tests for phase ordering and gate/task predicates."""

from __future__ import annotations

from cyclopsctl.phases.definitions import PhaseDefinition, PhaseGate, PhasesConfig
from cyclopsctl.phases.predicates import (
    current_phase_name,
    gate_is_cleared,
    open_phase_names,
    ordered_phase_names,
    phase_complete,
    phase_settled,
    skipped_task_ids,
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


def test_ordered_phase_names() -> None:
    config = _orient_calibrate_close_config()
    assert ordered_phase_names(config) == ("orient", "calibrate", "close")


def test_gate_is_cleared_passed_without_pending_replan() -> None:
    assert gate_is_cleared(GateRuntimeState(state="passed"))
    assert gate_is_cleared(GateRuntimeState(state="passed", replan="applied"))
    assert not gate_is_cleared(GateRuntimeState(state="passed", replan="pending"))
    assert not gate_is_cleared(GateRuntimeState(state="pending"))
    assert not gate_is_cleared(GateRuntimeState(state="waiting", replan="pending"))


def test_current_phase_first_uncleared_gate() -> None:
    config = _orient_calibrate_close_config()
    state = PhaseTagState(
        tag=TAG,
        gates={"G0": GateRuntimeState(state="pending")},
    )
    assert current_phase_name(config, state) == "orient"

    state = PhaseTagState(
        tag=TAG,
        gates={
            "G0": GateRuntimeState(state="passed", replan="pending"),
        },
    )
    assert current_phase_name(config, state) == "orient"

    state = PhaseTagState(
        tag=TAG,
        gates={
            "G0": GateRuntimeState(state="passed", replan="applied"),
            "G1": GateRuntimeState(state="pending"),
        },
    )
    assert current_phase_name(config, state) == "calibrate"

    state = PhaseTagState(
        tag=TAG,
        gates={
            "G0": GateRuntimeState(state="passed", replan="unchanged"),
            "G1": GateRuntimeState(state="passed", replan="rejected"),
        },
    )
    assert current_phase_name(config, state) is None


def test_open_phases_follow_current() -> None:
    config = _orient_calibrate_close_config()

    blocked_at_g0 = PhaseTagState(
        tag=TAG,
        gates={"G0": GateRuntimeState(state="waiting")},
    )
    assert open_phase_names(config, blocked_at_g0) == frozenset({"orient"})

    at_calibrate = PhaseTagState(
        tag=TAG,
        gates={
            "G0": GateRuntimeState(state="passed", replan="applied"),
            "G1": GateRuntimeState(state="failed"),
        },
    )
    assert open_phase_names(config, at_calibrate) == frozenset({"orient", "calibrate"})

    all_cleared = PhaseTagState(
        tag=TAG,
        gates={
            "G0": GateRuntimeState(state="passed"),
            "G1": GateRuntimeState(state="passed"),
        },
    )
    assert open_phase_names(config, all_cleared) == frozenset(
        {"orient", "calibrate", "close"}
    )


def test_phase_settled_and_complete() -> None:
    tasks = [
        {"id": 1, "status": "done", "phase": "orient"},
        {"id": 2, "status": "deferred", "phase": "orient"},
        {"id": 3, "status": "pending", "phase": "calibrate"},
    ]
    assert phase_settled("orient", tasks)
    assert not phase_complete("orient", tasks)
    assert not phase_settled("calibrate", tasks)
    assert not phase_complete("calibrate", tasks)

    settled_calibrate = [
        {"id": 1, "status": "done", "phase": "calibrate"},
        {"id": 2, "status": "cancelled", "phase": "calibrate"},
    ]
    assert phase_settled("calibrate", settled_calibrate)
    assert phase_complete("calibrate", settled_calibrate)


def test_skipped_task_ids_when_settled() -> None:
    tasks = [
        {"id": 10, "status": "done", "phase": "orient"},
        {"id": 11, "status": "deferred", "phase": "orient"},
        {"id": 12, "status": "blocked", "phase": "orient"},
        {"id": 13, "status": "pending", "phase": "orient"},
    ]
    assert skipped_task_ids("orient", tasks) == ()

    settled_with_skips = [
        {"id": 10, "status": "done", "phase": "orient"},
        {"id": 11, "status": "deferred", "phase": "orient"},
        {"id": 12, "status": "review", "phase": "orient"},
    ]
    assert skipped_task_ids("orient", settled_with_skips) == (11, 12)