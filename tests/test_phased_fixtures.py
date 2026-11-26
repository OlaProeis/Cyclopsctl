"""Self-tests for Math-shaped phased queue fixtures."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from cyclopsctl.phases.validation import validate_phased_tasks
from cyclopsctl.tasks.store import load_tag_tasks

from tests.fixtures.phased_math_queue import (
    MATH_PHASE_COUNTS,
    MATH_TASK_TOTAL,
    GateScriptHooks,
    build_math_shaped_tasks,
    count_tasks_by_phase,
    install_phased_math_queue,
    load_installed_phase_state,
    load_installed_phases_config,
    phase_name_for_task_id,
)


def test_build_math_shaped_tasks_count_and_phases() -> None:
    tasks = build_math_shaped_tasks()
    assert len(tasks) == MATH_TASK_TOTAL
    assert count_tasks_by_phase(tasks) == MATH_PHASE_COUNTS


def test_phase_name_for_task_id_boundaries() -> None:
    assert phase_name_for_task_id(1) == "orient"
    assert phase_name_for_task_id(41) == "orient"
    assert phase_name_for_task_id(42) == "calibrate"
    assert phase_name_for_task_id(77) == "calibrate"
    assert phase_name_for_task_id(78) == "discover"
    assert phase_name_for_task_id(101) == "discover"
    assert phase_name_for_task_id(102) == "close"
    assert phase_name_for_task_id(115) == "close"


def test_fixture_install_loads_and_validates(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    fixture = install_phased_math_queue(root)

    config = load_installed_phases_config(root)
    stored = load_tag_tasks(root / ".cyclopsctl" / "tasks" / "tasks.json", tag=fixture.tag)
    assert len(stored) == MATH_TASK_TOTAL
    assert validate_phased_tasks(config, stored) == []
    assert count_tasks_by_phase(stored) == MATH_PHASE_COUNTS

    state = load_installed_phase_state(root, fixture.tag)
    assert state.gates == {}
    assert state.phases == {}


def test_gate_script_hooks_exit_codes(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    hooks = GateScriptHooks(g1_exit_code=1)
    fixture = install_phased_math_queue(root, hooks=hooks)

    for gate_id, path in fixture.gate_script_paths.items():
        expected = hooks.exit_code_for(gate_id)
        proc = subprocess.run(
            [sys.executable, str(path)],
            cwd=root,
            capture_output=True,
            text=True,
        )
        assert proc.returncode == expected, gate_id


def test_conftest_phased_math_queue_fixture(phased_math_queue) -> None:
    config = load_installed_phases_config(phased_math_queue.project_root)
    assert len(config.phases) == 4
    assert validate_phased_tasks(config, list(phased_math_queue.tasks)) == []