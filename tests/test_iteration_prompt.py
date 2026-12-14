"""Unit tests for attempt-task ``## Iteration`` prompt section."""

from __future__ import annotations

import json
from pathlib import Path

from cyclopsctl.iteration_objectives import BestRecord, IterationObjective, Measurement
from cyclopsctl.prompt import (
    append_iteration_section_to_implementation_prompt,
    render_iteration_implementation_section,
)

_AT = "2025-01-01T00:00:00+00:00"


def _objective(**overrides: object) -> IterationObjective:
    payload: dict = {
        "measure": "python score.py",
        "direction": "max",
        "max_attempts": 3,
        "plateau": 2,
        "max_failures": 2,
        "deadline": None,
        "status": "running",
        "reason": None,
        "barren_plans": 0,
    }
    payload.update(overrides)
    return IterationObjective(**payload)  # type: ignore[arg-type]


def test_iteration_section_omits_optional_fields_at_defaults() -> None:
    text = render_iteration_implementation_section(objective=_objective(), attempt=1)
    assert "Screen command:" not in text
    assert "Confirm runs:" not in text
    assert "Minimum improvement (min_delta):" not in text
    assert "Budget:" not in text
    assert "Protected paths (DO NOT MODIFY):" not in text
    assert "Preserved artifact paths" not in text
    assert "Current hypothesis:" not in text
    assert "Strategy:" not in text
    assert "Research domain guidance" not in text
    assert "Lean domain guidance" not in text


def test_iteration_section_includes_optional_fields_when_configured() -> None:
    measurement = Measurement(
        n=1,
        ok=True,
        at=_AT,
        score=0.5,
        tree="refs/heads/cyclopsctl-iteration-demo-1",
        cost=2.25,
    )
    objective = _objective(
        screen="python screen.py",
        confirm_runs=3,
        min_delta=0.01,
        max_cost=100.0,
        measurements=[measurement],
    )
    text = render_iteration_implementation_section(objective=objective, attempt=1)

    assert "Screen command: `python screen.py`" in text
    assert "Confirm runs: 3 (median score must beat best)" in text
    assert "Minimum improvement (min_delta): 0.01" in text
    assert "Budget: 2.25 / 100.0" in text


def test_iteration_section_includes_measure_attempt_and_rules() -> None:
    measurement = Measurement(
        n=1,
        ok=True,
        at=_AT,
        score=0.75,
        tree="refs/heads/cyclopsctl-iteration-demo-1",
    )
    objective = _objective(
        check="python -m pytest",
        best=BestRecord(n=1, score=0.81, tree="refs/heads/cyclopsctl-iteration-demo-1", at=_AT),
        measurements=[measurement],
    )
    text = render_iteration_implementation_section(objective=objective, attempt=1)

    assert "Measure command: `python score.py`" in text
    assert "Check command: `python -m pytest`" in text
    assert "Direction: higher is better" in text
    assert "Attempt: 1" in text
    assert "Winning score: 0.81" in text
    assert json.dumps(measurement.to_dict(), indent=2) in text
    assert "Do not commit" in text
    assert "Do not edit `.cyclopsctl/`" in text
    assert "cyclopsctl tasks set-status" in text


def test_iteration_section_omits_check_when_absent() -> None:
    text = render_iteration_implementation_section(objective=_objective(), attempt=2)
    assert "Check command:" not in text


def test_iteration_section_min_direction_phrase() -> None:
    text = render_iteration_implementation_section(
        objective=_objective(direction="min"),
        attempt=1,
    )
    assert "Direction: lower is better" in text


def test_iteration_section_without_best_or_measurements() -> None:
    text = render_iteration_implementation_section(objective=_objective(), attempt=1)
    assert "Winning score: none" in text
    assert "Latest measurement: {}" in text


def test_append_iteration_section_preserves_handover_body() -> None:
    body = "# Task ID: 9\n\nImplement only task 9.\n"
    combined = append_iteration_section_to_implementation_prompt(
        body,
        objective=_objective(),
        attempt=3,
    )
    assert combined.startswith(body.rstrip())
    assert "## Iteration" in combined
    assert "Attempt: 3" in combined


def test_iteration_section_includes_protected_and_preserve_paths() -> None:
    objective = _objective(
        protected_paths=["src/core/**", "docs/invariants.md"],
        preserve_paths=["experiments/**"],
    )
    text = render_iteration_implementation_section(objective=objective, attempt=1)
    assert (
        "Protected paths (DO NOT MODIFY): src/core/**, docs/invariants.md" in text
    )
    assert (
        "Preserved artifact paths (persist across reverts): experiments/**" in text
    )


def test_iteration_section_includes_hypothesis_and_strategy() -> None:
    text = render_iteration_implementation_section(
        objective=_objective(),
        attempt=2,
        hypothesis="Switch to a sparse basis.",
        strategy="explore",
    )
    assert "Current hypothesis: Switch to a sparse basis." in text
    assert "Strategy: explore" in text


def test_iteration_section_loads_planner_meta_from_project_root(tmp_path: Path) -> None:
    meta_dir = tmp_path / ".cyclopsctl"
    meta_dir.mkdir(parents=True)
    (meta_dir / "iteration-planner-meta.json").write_text(
        json.dumps(
            {
                "tag": "demo",
                "hypothesis": "Test counterexample at n=0.",
                "strategy": "falsify",
            }
        ),
        encoding="utf-8",
    )
    text = render_iteration_implementation_section(
        objective=_objective(),
        attempt=1,
        project_root=tmp_path,
        tag="demo",
    )
    assert "Current hypothesis: Test counterexample at n=0." in text
    assert "Strategy: falsify" in text


def test_iteration_section_appends_research_domain_guidance() -> None:
    text = render_iteration_implementation_section(
        objective=_objective(domain="research"),  # type: ignore[arg-type]
        attempt=1,
    )
    assert "## Research domain guidance" in text
    assert "Falsify before you optimize" in text
    assert text.index("Do not run `cyclopsctl tasks set-status`") < text.index(
        "## Research domain guidance"
    )


def test_iteration_section_appends_lean_domain_guidance() -> None:
    text = render_iteration_implementation_section(
        objective=_objective(domain="lean"),  # type: ignore[arg-type]
        attempt=1,
    )
    assert "## Lean domain guidance" in text
    assert "No proof shortcuts" in text