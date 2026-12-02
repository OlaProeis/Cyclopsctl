"""CLI tests for cyclopsctl iterate status."""

from __future__ import annotations

import json
from pathlib import Path

from cyclopsctl.cli import _normalize_argv, main
from cyclopsctl.iteration_objectives import (
    BestRecord,
    IterationObjective,
    Measurement,
    resolve_objectives_path,
    save_objective,
)


def test_iterate_argv_not_rewritten_to_launch() -> None:
    assert _normalize_argv(["iterate", "status"]) == ["iterate", "status"]


def test_iterate_status_missing_objective_exits_one(tmp_path: Path, capsys) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    code = main(["iterate", "status", "--project-root", str(root)])
    captured = capsys.readouterr()
    assert code == 1
    assert "No iteration objective for tag master." in captured.err


def test_iterate_status_plain_with_fixture_objective(tmp_path: Path, capsys) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    objective = IterationObjective(
        measure="python score.py",
        direction="max",
        max_attempts=5,
        plateau=3,
        max_failures=2,
        deadline="2099-01-01T00:00:00+00:00",
        status="running",
        reason=None,
        barren_plans=0,
        measurements=[
            Measurement(
                n=0,
                ok=True,
                score=0.5,
                at="2026-01-01T00:00:00+00:00",
            )
        ],
        best=BestRecord(
            n=0,
            score=0.5,
            tree="abc123",
            at="2026-01-01T00:00:00+00:00",
        ),
    )
    save_objective(resolve_objectives_path(root), "master", objective)

    code = main(["iterate", "status", "--project-root", str(root)])
    captured = capsys.readouterr()
    assert code == 0
    assert "Measure: python score.py" in captured.out
    assert "Direction: max" in captured.out
    assert "Status: running" in captured.out
    assert "Measurements: 1" in captured.out
    assert "Max attempts: 5" in captured.out
    assert "Winning score: 0.5" in captured.out


def test_iterate_status_json_with_fixture_objective(tmp_path: Path, capsys) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    objective = IterationObjective(
        measure="python score.py",
        direction="min",
        max_attempts=10,
        plateau=2,
        max_failures=3,
        deadline=None,
        status="pending",
        reason=None,
        barren_plans=0,
    )
    save_objective(resolve_objectives_path(root), "demo", objective)

    code = main(
        [
            "iterate",
            "status",
            "--project-root",
            str(root),
            "--tag",
            "demo",
            "--format",
            "json",
        ]
    )
    captured = capsys.readouterr()
    assert code == 0
    payload = json.loads(captured.out)
    assert payload == objective.to_dict()