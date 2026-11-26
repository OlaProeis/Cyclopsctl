"""Tests for gate protected-file hashing (task 13)."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

import pytest

from cyclopsctl.phases.definitions import PhaseDefinition, PhaseGate, PhasesConfig
from cyclopsctl.phases.protected import (
    apply_protected_violation,
    check_gate_protected_files,
    record_protected_hashes_at_cycle_start,
)
from cyclopsctl.phases.state import GateRuntimeState, PhaseTagState
from cyclopsctl.project_setup import sha256_file


@pytest.fixture
def project_root(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    return root.resolve()


def _gate_config(rel_path: str) -> tuple[PhasesConfig, PhaseGate]:
    gate = PhaseGate(id="G0", protected=(rel_path,))
    config = PhasesConfig(
        tag="master",
        phases=(PhaseDefinition(name="build", gate=gate),),
    )
    return config, gate


def test_cycle_start_records_hash_for_existing_file(project_root: Path) -> None:
    rel = "scripts/gate_g0.py"
    file_path = project_root / rel
    file_path.parent.mkdir(parents=True)
    file_path.write_text("v1\n", encoding="utf-8")

    config, gate = _gate_config(rel)
    tag_state = PhaseTagState(tag="master")

    assert record_protected_hashes_at_cycle_start(project_root, config, tag_state) is True
    runtime = tag_state.gate_state("G0")
    assert runtime.protected_hashes[rel] == sha256_file(file_path)
    assert runtime.state == "pending"

    assert record_protected_hashes_at_cycle_start(project_root, config, tag_state) is False


def test_evaluation_detects_changed_file_without_subprocess(project_root: Path) -> None:
    rel = "scripts/gate_g0.py"
    file_path = project_root / rel
    file_path.parent.mkdir(parents=True)
    file_path.write_text("v1\n", encoding="utf-8")

    config, gate = _gate_config(rel)
    tag_state = PhaseTagState(tag="master")
    record_protected_hashes_at_cycle_start(project_root, config, tag_state)
    runtime = tag_state.gates["G0"]

    runner = MagicMock()
    file_path.write_text("v2\n", encoding="utf-8")

    violation = check_gate_protected_files(project_root, gate=gate, gate_runtime=runtime)
    assert violation is not None
    assert violation.path == rel
    assert violation.reason == f"protected file changed: {rel}"

    apply_protected_violation(runtime, violation)
    assert runtime.state == "waiting"
    assert runtime.waiting_for == "protected"
    assert runtime.reason == violation.reason

    runner.assert_not_called()


def test_evaluation_passes_when_unchanged(project_root: Path) -> None:
    rel = "scripts/gate_g0.py"
    file_path = project_root / rel
    file_path.parent.mkdir(parents=True)
    file_path.write_text("stable\n", encoding="utf-8")

    _, gate = _gate_config(rel)
    runtime = GateRuntimeState()
    record_protected_hashes_at_cycle_start(
        project_root,
        PhasesConfig(tag="master", phases=(PhaseDefinition(name="build", gate=gate),)),
        PhaseTagState(tag="master", gates={"G0": runtime}),
    )

    assert check_gate_protected_files(project_root, gate=gate, gate_runtime=runtime) is None


def test_missing_file_at_evaluation_is_violation(project_root: Path) -> None:
    rel = "scripts/missing.py"
    _, gate = _gate_config(rel)
    runtime = GateRuntimeState(protected_hashes={rel: "deadbeef"})

    violation = check_gate_protected_files(project_root, gate=gate, gate_runtime=runtime)
    assert violation is not None
    assert violation.reason == f"protected file changed: {rel}"