"""Tests for ``objectives.json`` load/save."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from cyclopsctl.iteration_objectives import (
    OBJECTIVES_VERSION,
    BestRecord,
    IterationObjective,
    Measurement,
    ObjectivesCorruptError,
    load_objective,
    resolve_objectives_path,
    save_objective,
)

TAG = "master"
AT = "2026-11-30T12:00:00+00:00"


@pytest.fixture
def objectives_path(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    return resolve_objectives_path(root)


def _objective(**overrides: object) -> IterationObjective:
    payload: dict[str, object] = {
        "measure": "python score.py",
        "direction": "max",
        "max_attempts": 3,
        "plateau": 2,
        "max_failures": 2,
        "deadline": None,
        "status": "pending",
        "reason": None,
        "barren_plans": 0,
        "measurements": [],
        "best": None,
    }
    payload.update(overrides)
    return IterationObjective(**payload)  # type: ignore[arg-type]


def test_round_trip_save_load(objectives_path: Path) -> None:
    measurement = Measurement(
        n=0,
        ok=True,
        score=0.81,
        parts={"checks": 4},
        log="scores/last.txt",
        at=AT,
        tree=None,
    )
    objective = _objective(
        check="python -m pytest",
        target=0.95,
        deadline="2027-02-10T23:00:00+01:00",
        measurements=[measurement],
        best=BestRecord(n=0, score=0.81, tree="abc123", at=AT),
    )
    save_objective(objectives_path, TAG, objective)

    loaded = load_objective(objectives_path, TAG)
    assert loaded == objective
    assert load_objective(objectives_path, "other") is None

    raw = json.loads(objectives_path.read_text(encoding="utf-8"))
    assert raw["version"] == OBJECTIVES_VERSION
    stored = raw["tags"][TAG]
    assert stored["maxFailures"] == 2
    assert stored["check"] == "python -m pytest"
    assert stored["target"] == 0.95
    assert stored["measurements"][0]["score"] == 0.81
    assert stored["best"]["tree"] == "abc123"
    assert list(objectives_path.parent.glob(f".{objectives_path.name}.*.tmp")) == []


def test_missing_file_means_no_objective(objectives_path: Path) -> None:
    assert not objectives_path.is_file()
    assert load_objective(objectives_path, TAG) is None


def test_invalid_version_rejected(objectives_path: Path) -> None:
    objectives_path.parent.mkdir(parents=True, exist_ok=True)
    objectives_path.write_text(
        json.dumps({"version": 2, "tags": {}}),
        encoding="utf-8",
    )
    with pytest.raises(ObjectivesCorruptError, match="version"):
        load_objective(objectives_path, TAG)


def test_bad_measurement_score_rejected(objectives_path: Path) -> None:
    save_objective(objectives_path, TAG, _objective())
    raw = json.loads(objectives_path.read_text(encoding="utf-8"))
    raw["tags"][TAG]["measurements"] = [
        {
            "n": 0,
            "ok": True,
            "score": "high",
            "parts": {},
            "log": None,
            "at": AT,
            "tree": None,
        }
    ]
    objectives_path.write_text(json.dumps(raw), encoding="utf-8")
    with pytest.raises(ObjectivesCorruptError, match="score"):
        load_objective(objectives_path, TAG)


def test_bad_max_failures_rejected(objectives_path: Path) -> None:
    save_objective(objectives_path, TAG, _objective())
    raw = json.loads(objectives_path.read_text(encoding="utf-8"))
    del raw["tags"][TAG]["maxFailures"]
    objectives_path.write_text(json.dumps(raw), encoding="utf-8")
    with pytest.raises(ObjectivesCorruptError, match="maxFailures"):
        load_objective(objectives_path, TAG)

    raw = json.loads(objectives_path.read_text(encoding="utf-8"))
    raw["tags"][TAG]["maxFailures"] = 0
    objectives_path.write_text(json.dumps(raw), encoding="utf-8")
    with pytest.raises(ObjectivesCorruptError, match="maxFailures"):
        load_objective(objectives_path, TAG)


def test_check_and_target_validation(objectives_path: Path) -> None:
    save_objective(objectives_path, TAG, _objective())
    loaded = load_objective(objectives_path, TAG)
    assert loaded is not None
    assert loaded.check is None
    assert loaded.target is None

    raw = json.loads(objectives_path.read_text(encoding="utf-8"))
    raw["tags"][TAG]["check"] = None
    objectives_path.write_text(json.dumps(raw), encoding="utf-8")
    with pytest.raises(ObjectivesCorruptError, match="check"):
        load_objective(objectives_path, TAG)

    raw["tags"][TAG]["check"] = "python\n-m pytest"
    objectives_path.write_text(json.dumps(raw), encoding="utf-8")
    with pytest.raises(ObjectivesCorruptError, match="check"):
        load_objective(objectives_path, TAG)

    del raw["tags"][TAG]["check"]
    raw["tags"][TAG]["target"] = None
    objectives_path.write_text(json.dumps(raw), encoding="utf-8")
    with pytest.raises(ObjectivesCorruptError, match="target"):
        load_objective(objectives_path, TAG)

    raw["tags"][TAG]["target"] = 1e309
    objectives_path.write_text(json.dumps(raw), encoding="utf-8")
    with pytest.raises(ObjectivesCorruptError, match="target"):
        load_objective(objectives_path, TAG)
