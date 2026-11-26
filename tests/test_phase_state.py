"""Tests for ``phase-state.json`` load/save."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from cyclopsctl.phases.state import (
    GateRuntimeState,
    PhaseCounterState,
    PhaseTagState,
    load_phase_state,
    resolve_phase_state_path,
    save_phase_state,
)
from cyclopsctl.state import write_atomic

TAG = "master"


@pytest.fixture
def project_root(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    return root.resolve()


def _state_path(project_root: Path) -> Path:
    return resolve_phase_state_path(project_root)


def test_round_trip_save_load(project_root: Path) -> None:
    path = _state_path(project_root)
    gate = GateRuntimeState(
        state="waiting",
        reason="human gate",
        waiting_for="decision",
        evaluated_at="2026-01-02T12:00:00+00:00",
        exit_code=3,
        log_path=".cyclopsctl/logs/gate-G0-1.log",
        skipped_task_ids=(5, 7),
        decision="continue",
        note="operator note",
        deferred_task_ids=(41, 42),
        protected_hashes={"scripts/gate_g0.py": "abc123"},
        replan="pending",
    )
    state = PhaseTagState(
        tag=TAG,
        gates={"G0": gate},
        phases={"orient": PhaseCounterState(stuck_replans=2)},
    )
    save_phase_state(path, state)

    loaded = load_phase_state(path, TAG)
    assert loaded.tag == TAG
    assert loaded.gate_state("G0") == gate
    assert loaded.phases["orient"].stuck_replans == 2

    raw = json.loads(path.read_text(encoding="utf-8"))
    assert raw[TAG]["gates"]["G0"]["state"] == "waiting"
    assert raw[TAG]["gates"]["G0"]["waitingFor"] == "decision"
    assert raw[TAG]["phases"]["orient"]["stuckReplans"] == 2


def test_default_pending_for_unknown_gate_id(project_root: Path) -> None:
    path = _state_path(project_root)
    save_phase_state(
        path,
        PhaseTagState(tag=TAG, gates={"G0": GateRuntimeState(state="passed")}),
    )
    loaded = load_phase_state(path, TAG)
    unknown = loaded.gate_state("G99")
    assert unknown.state == "pending"
    assert unknown.reason is None
    assert unknown.replan is None


def test_atomic_write_leaves_no_partial_file(project_root: Path) -> None:
    path = _state_path(project_root)
    state = PhaseTagState(
        tag=TAG,
        gates={"G1": GateRuntimeState(state="failed", reason="check failed")},
    )
    save_phase_state(path, state)

    content = path.read_text(encoding="utf-8")
    assert json.loads(content)[TAG]["gates"]["G1"]["state"] == "failed"
    assert list(path.parent.glob(f".{path.name}.*.tmp")) == []

    write_atomic(path, content)
    assert path.read_text(encoding="utf-8") == content
    assert list(path.parent.glob(f".{path.name}.*.tmp")) == []


def test_load_missing_file_returns_empty_defaults(project_root: Path) -> None:
    path = _state_path(project_root)
    loaded = load_phase_state(path, TAG)
    assert loaded.tag == TAG
    assert loaded.gates == {}
    assert loaded.phases == {}
    assert loaded.gate_state("G0").state == "pending"