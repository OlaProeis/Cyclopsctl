"""Tests for phased task queue validation."""

from __future__ import annotations

from cyclopsctl.phases.definitions import PhaseDefinition, PhaseGate, PhasesConfig
from cyclopsctl.phases.validation import validate_phased_tasks

TAG = "master"


def _math_phases_config() -> PhasesConfig:
    return PhasesConfig(
        tag=TAG,
        phases=(
            PhaseDefinition(
                name="orient",
                gate=PhaseGate(id="G0", mechanical="python scripts/gate_g0.py"),
            ),
            PhaseDefinition(name="calibrate", gate=PhaseGate(id="G1")),
            PhaseDefinition(name="discover", gate=PhaseGate(id="G2")),
            PhaseDefinition(name="close"),
        ),
    )


def _math_shaped_tasks() -> list[dict]:
    """Compact queue with the Math phase names and legal cross-phase deps."""
    specs: list[tuple[int, str, list[int]]] = [
        (1, "orient", []),
        (2, "orient", [1]),
        (3, "orient", [2]),
        (10, "calibrate", [3]),
        (11, "calibrate", [10]),
        (20, "discover", [11]),
        (21, "discover", [20]),
        (30, "close", [21]),
        (31, "close", [30]),
    ]
    return [
        {"id": task_id, "status": "pending", "phase": phase, "dependencies": deps}
        for task_id, phase, deps in specs
    ]


def test_validate_phased_tasks_math_shaped_fixture_passes() -> None:
    config = _math_phases_config()
    assert validate_phased_tasks(config, _math_shaped_tasks()) == []


def test_validate_phased_tasks_unknown_phase_fails() -> None:
    config = _math_phases_config()
    tasks = [{"id": 1, "status": "pending", "phase": "not-a-phase", "dependencies": []}]
    errors = validate_phased_tasks(config, tasks)
    assert len(errors) == 1
    assert "task 1" in errors[0]
    assert "unknown phase" in errors[0]
    assert "not-a-phase" in errors[0]


def test_validate_phased_tasks_cross_phase_dependency_fails() -> None:
    config = _math_phases_config()
    tasks = [
        {"id": 24, "status": "pending", "phase": "discover", "dependencies": [41]},
        {"id": 41, "status": "pending", "phase": "close", "dependencies": []},
    ]
    errors = validate_phased_tasks(config, tasks)
    assert len(errors) == 1
    assert "task 24" in errors[0]
    assert "task 41" in errors[0]
    assert "later phase" in errors[0]