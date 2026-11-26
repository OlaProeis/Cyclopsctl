"""Tests for ``phases.json`` loading and validation."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from cyclopsctl.phases.definitions import (
    PhasesDefinitionError,
    load_phases_definitions,
    resolve_phases_json_path,
)

TAG = "master"


def _write_phases(tmp_path: Path, payload: dict) -> Path:
    path = resolve_phases_json_path(tmp_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    return path


def test_load_phases_definitions_missing_file_returns_none(tmp_path: Path) -> None:
    assert load_phases_definitions(tmp_path, TAG) is None


def test_load_phases_definitions_valid_multi_phase(tmp_path: Path) -> None:
    _write_phases(
        tmp_path,
        {
            TAG: {
                "phases": [
                    {
                        "name": "orient",
                        "gate": {
                            "id": "G0",
                            "mechanical": "python scripts/gate_g0.py",
                            "timeoutMinutes": 45,
                            "human": False,
                            "replan": True,
                            "evidence": ["reports/gates/G0.md"],
                            "protected": ["scripts/gate_g0.py"],
                        },
                    },
                    {"name": "calibrate", "gate": {"id": "G1"}},
                    {"name": "close", "gate": {"id": "G2", "replan": True}},
                ]
            }
        },
    )
    config = load_phases_definitions(tmp_path, TAG)
    assert config is not None
    assert config.tag == TAG
    assert len(config.phases) == 3
    assert config.phases[0].name == "orient"
    assert config.phases[0].gate is not None
    assert config.phases[0].gate.id == "G0"
    assert config.phases[0].gate.timeout_minutes == 45
    assert config.phases[0].gate.evidence == ("reports/gates/G0.md",)
    assert config.phases[2].gate is not None
    assert config.phases[2].gate.replan is True


def test_load_phases_definitions_duplicate_phase_name(tmp_path: Path) -> None:
    _write_phases(
        tmp_path,
        {TAG: {"phases": [{"name": "a"}, {"name": "a"}]}},
    )
    with pytest.raises(PhasesDefinitionError, match="duplicate phase name"):
        load_phases_definitions(tmp_path, TAG)


def test_load_phases_definitions_duplicate_gate_id(tmp_path: Path) -> None:
    _write_phases(
        tmp_path,
        {
            TAG: {
                "phases": [
                    {"name": "a", "gate": {"id": "G0"}},
                    {"name": "b", "gate": {"id": "G0"}},
                ]
            }
        },
    )
    with pytest.raises(PhasesDefinitionError, match="duplicate gate id"):
        load_phases_definitions(tmp_path, TAG)


def test_load_phases_definitions_unknown_gate_keys(tmp_path: Path) -> None:
    _write_phases(
        tmp_path,
        {TAG: {"phases": [{"name": "a", "gate": {"id": "G0", "foo": 1}}]}},
    )
    with pytest.raises(PhasesDefinitionError, match="unknown keys"):
        load_phases_definitions(tmp_path, TAG)


def test_load_phases_definitions_empty_phase_name(tmp_path: Path) -> None:
    _write_phases(
        tmp_path,
        {TAG: {"phases": [{"name": "  "}]}},
    )
    with pytest.raises(PhasesDefinitionError, match="non-empty string"):
        load_phases_definitions(tmp_path, TAG)


def test_load_phases_definitions_unknown_tag_returns_none(tmp_path: Path) -> None:
    _write_phases(tmp_path, {TAG: {"phases": [{"name": "only"}]}})
    assert load_phases_definitions(tmp_path, "other-tag") is None