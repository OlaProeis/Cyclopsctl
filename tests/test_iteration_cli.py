"""CLI tests for cyclopsctl iterate status and stop."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from cyclopsctl.cli import _KNOWN_COMMANDS, _normalize_argv, main
from cyclopsctl.iteration_objectives import (
    BestRecord,
    IterationObjective,
    Measurement,
    load_objective,
    resolve_objectives_path,
    save_objective,
)
from cyclopsctl.phases.operator import AGENT_SESSION_ENV
from cyclopsctl.state import RunState, RunStateStatus, write_state
from cyclopsctl.tasks.store import load_tag_tasks, resolve_tasks_json_path, save_tasks_document


@pytest.mark.parametrize(
    "argv",
    [
        ["iterate", "status"],
        ["iterate", "stop"],
        ["iterate", "stop", "--yes"],
    ],
)
def test_iterate_argv_not_rewritten_to_launch(argv: list[str]) -> None:
    assert "iterate" in _KNOWN_COMMANDS
    assert _normalize_argv(argv) == argv


def test_iterate_status_missing_objective_exits_one(tmp_path: Path, capsys) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    code = main(["iterate", "status", "--project-root", str(root)])
    captured = capsys.readouterr()
    assert code == 1
    assert "No iteration objective for tag master." in captured.err


def test_iterate_status_corrupt_objectives_exits_one(tmp_path: Path, capsys) -> None:
    root = tmp_path / "repo"
    objectives = root / ".cyclopsctl" / "tasks"
    objectives.mkdir(parents=True)
    (objectives / "objectives.json").write_text("{", encoding="utf-8")

    code = main(["iterate", "status", "--project-root", str(root)])
    captured = capsys.readouterr()
    assert code == 1
    assert "cyclopsctl: error:" in captured.err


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
    assert "Screen:" not in captured.out
    assert "Confirm runs:" not in captured.out
    assert "Min delta:" not in captured.out
    assert "Total cost:" not in captured.out
    assert "Max cost:" not in captured.out
    assert "Domain:" not in captured.out
    assert "Protected paths:" not in captured.out
    assert "Preserve paths:" not in captured.out
    assert "Pivot after:" not in captured.out
    assert "Latest validity:" not in captured.out


def test_iterate_status_plain_shows_optional_fields_when_configured(
    tmp_path: Path, capsys
) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    objective = IterationObjective(
        measure="python score.py",
        direction="max",
        max_attempts=5,
        plateau=3,
        max_failures=2,
        deadline=None,
        status="running",
        reason=None,
        barren_plans=0,
        screen="python filter.py",
        confirm_runs=3,
        min_delta=0.01,
        max_cost=100.0,
        measurements=[
            Measurement(
                n=0,
                ok=True,
                score=0.5,
                at="2026-01-01T00:00:00+00:00",
                cost=2.5,
            ),
            Measurement(
                n=1,
                ok=False,
                at="2026-01-02T00:00:00+00:00",
                error="measure failed",
                cost=1.0,
            ),
        ],
    )
    save_objective(resolve_objectives_path(root), "master", objective)

    code = main(["iterate", "status", "--project-root", str(root)])
    captured = capsys.readouterr()
    assert code == 0
    assert "Screen: python filter.py" in captured.out
    assert "Confirm runs: 3" in captured.out
    assert "Min delta: 0.01" in captured.out
    assert "Total cost: 3.5" in captured.out
    assert "Max cost: 100.0" in captured.out


def test_iterate_status_plain_shows_research_fields_when_configured(
    tmp_path: Path, capsys
) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    objective = IterationObjective(
        measure="python score.py",
        direction="max",
        max_attempts=5,
        plateau=3,
        max_failures=2,
        deadline=None,
        status="running",
        reason=None,
        barren_plans=0,
        domain="research",
        protected_paths=["src/**/*.py"],
        preserve_paths=["docs/report.md", "data/**"],
        pivot_after=4,
        measurements=[
            Measurement(
                n=0,
                ok=True,
                score=0.5,
                at="2026-01-01T00:00:00+00:00",
            )
        ],
    )
    save_objective(resolve_objectives_path(root), "master", objective)

    code = main(["iterate", "status", "--project-root", str(root)])
    captured = capsys.readouterr()
    assert code == 0
    assert "Domain: research" in captured.out
    assert "Protected paths: 1 pattern(s)" in captured.out
    assert "Preserve paths: 2 pattern(s)" in captured.out
    assert "Pivot after: 4" in captured.out
    assert "Latest validity:" not in captured.out


def test_iterate_status_plain_shows_latest_validity_when_invalid(
    tmp_path: Path, capsys
) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    objective = IterationObjective(
        measure="python score.py",
        direction="max",
        max_attempts=5,
        plateau=3,
        max_failures=2,
        deadline=None,
        status="running",
        reason=None,
        barren_plans=0,
        measurements=[
            Measurement(
                n=0,
                ok=True,
                score=0.5,
                at="2026-01-01T00:00:00+00:00",
                valid=True,
                constraints={"energy_conserved": True},
            ),
            Measurement(
                n=1,
                ok=False,
                at="2026-01-02T00:00:00+00:00",
                error="cmd failed",
            ),
            Measurement(
                n=2,
                ok=True,
                score=0.6,
                at="2026-01-03T00:00:00+00:00",
                valid=False,
                constraints={"energy_conserved": False, "mass_positive": False, "bounded": True},
            ),
        ],
    )
    save_objective(resolve_objectives_path(root), "master", objective)

    code = main(["iterate", "status", "--project-root", str(root)])
    captured = capsys.readouterr()
    assert code == 0
    assert (
        "Latest validity: invalid (energy_conserved, mass_positive)" in captured.out
    )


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


def test_iterate_status_json_includes_configured_optional_fields(
    tmp_path: Path, capsys
) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    objective = IterationObjective(
        measure="python score.py",
        direction="max",
        max_attempts=5,
        plateau=3,
        max_failures=2,
        deadline=None,
        status="pending",
        reason=None,
        barren_plans=0,
        screen="python filter.py",
        confirm_runs=2,
        min_delta=0.05,
        max_cost=50.0,
        measurements=[
            Measurement(
                n=0,
                ok=True,
                score=1.0,
                at="2026-01-01T00:00:00+00:00",
                cost=10.0,
            )
        ],
    )
    save_objective(resolve_objectives_path(root), "master", objective)

    code = main(
        [
            "iterate",
            "status",
            "--project-root",
            str(root),
            "--format",
            "json",
        ]
    )
    captured = capsys.readouterr()
    assert code == 0
    payload = json.loads(captured.out)
    assert payload == objective.to_dict()
    assert payload["screen"] == "python filter.py"
    assert payload["confirmRuns"] == 2
    assert payload["minDelta"] == 0.05
    assert payload["maxCost"] == 50.0
    assert payload["measurements"][0]["cost"] == 10.0


def test_iterate_status_json_includes_research_fields(tmp_path: Path, capsys) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    objective = IterationObjective(
        measure="python score.py",
        direction="max",
        max_attempts=5,
        plateau=3,
        max_failures=2,
        deadline=None,
        status="running",
        reason=None,
        barren_plans=0,
        domain="lean",
        protected_paths=["proof/**"],
        pivot_after=2,
        measurements=[
            Measurement(
                n=0,
                ok=True,
                score=1.0,
                at="2026-01-01T00:00:00+00:00",
                valid=False,
                constraints={"no_sorry": False},
            )
        ],
    )
    save_objective(resolve_objectives_path(root), "master", objective)

    code = main(
        [
            "iterate",
            "status",
            "--project-root",
            str(root),
            "--format",
            "json",
        ]
    )
    captured = capsys.readouterr()
    assert code == 0
    payload = json.loads(captured.out)
    assert payload == objective.to_dict()
    assert payload["domain"] == "lean"
    assert payload["protectedPaths"] == ["proof/**"]
    assert payload["pivotAfter"] == 2
    assert payload["measurements"][0]["valid"] is False
    assert payload["measurements"][0]["constraints"] == {"no_sorry": False}


def _running_objective(tree: str = "abc123") -> IterationObjective:
    return IterationObjective(
        measure="python score.py",
        direction="max",
        max_attempts=5,
        plateau=3,
        max_failures=2,
        deadline="2099-01-01T00:00:00+00:00",
        status="running",
        reason=None,
        barren_plans=0,
        best=BestRecord(
            n=0,
            score=1.0,
            tree=tree,
            at="2026-01-01T00:00:00+00:00",
        ),
    )


def _seed_tasks(root: Path, tasks: list[dict]) -> None:
    save_tasks_document(resolve_tasks_json_path(root), {"master": {"tasks": tasks}})


@pytest.fixture
def clear_agent_session(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(AGENT_SESSION_ENV, raising=False)


def test_iterate_stop_non_tty_without_yes_unchanged(
    tmp_path: Path, capsys, clear_agent_session: None
) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    objective = _running_objective()
    save_objective(resolve_objectives_path(root), "master", objective)
    _seed_tasks(
        root,
        [
            {"id": 1, "title": "scaffold", "status": "pending", "dependencies": []},
            {
                "id": 2,
                "title": "attempt",
                "status": "in-progress",
                "dependencies": [1],
                "attempt": 1,
            },
        ],
    )

    code = main(["iterate", "stop", "--project-root", str(root)])
    captured = capsys.readouterr()
    assert code == 1
    assert "requires --yes" in captured.err
    stored = load_objective(resolve_objectives_path(root), "master")
    assert stored is not None
    assert stored.status == "running"
    assert stored.reason is None
    tasks = load_tag_tasks(resolve_tasks_json_path(root), "master")
    assert tasks[1]["status"] == "in-progress"


def test_iterate_stop_missing_objective_exits_one(
    tmp_path: Path, capsys, clear_agent_session: None
) -> None:
    root = tmp_path / "repo"
    root.mkdir()

    code = main(["iterate", "stop", "--project-root", str(root), "--yes"])
    captured = capsys.readouterr()
    assert code == 1
    assert "No iteration objective for tag master." in captured.err


def test_iterate_stop_refuses_fake_running_state(
    tmp_path: Path, capsys, clear_agent_session: None
) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    root.joinpath(".cyclopsctl").mkdir()
    state_path = root / ".cyclopsctl" / "state.json"
    write_state(
        state_path,
        RunState(
            cycle_number=1,
            total_cycles=1,
            phase="implementation",
            task_id=1,
            task_title="t",
            agent_id=None,
            run_id=None,
            last_event="running",
            status=RunStateStatus.RUNNING,
            updated_at="2026-01-01T00:00:00+00:00",
            project_root=str(root),
            pid=os.getpid(),
        ),
    )
    save_objective(resolve_objectives_path(root), "master", _running_objective())

    code = main(["iterate", "stop", "--project-root", str(root), "--yes"])
    captured = capsys.readouterr()
    assert code == 1
    assert "run is in progress" in captured.err
    stored = load_objective(resolve_objectives_path(root), "master")
    assert stored is not None
    assert stored.status == "running"


def test_iterate_stop_allows_stale_running_state_with_dead_pid(
    tmp_path: Path,
    capsys,
    monkeypatch: pytest.MonkeyPatch,
    clear_agent_session: None,
) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    root.joinpath(".cyclopsctl").mkdir()
    state_path = root / ".cyclopsctl" / "state.json"
    write_state(
        state_path,
        RunState(
            cycle_number=1,
            total_cycles=1,
            phase="implementation",
            task_id=1,
            task_title="t",
            agent_id=None,
            run_id=None,
            last_event="running",
            status=RunStateStatus.RUNNING,
            updated_at="2026-01-01T00:00:00+00:00",
            project_root=str(root),
            pid=99999999,
        ),
    )
    save_objective(resolve_objectives_path(root), "master", _running_objective())
    _seed_tasks(
        root,
        [{"id": 1, "title": "attempt", "status": "pending", "dependencies": [], "attempt": 1}],
    )
    monkeypatch.setattr("cyclopsctl.status.process_is_alive", lambda _pid: False)

    code = main(["iterate", "stop", "--project-root", str(root), "--yes"])
    captured = capsys.readouterr()
    assert code == 0
    assert "stopped" in captured.out.lower()
    stored = load_objective(resolve_objectives_path(root), "master")
    assert stored is not None
    assert stored.status == "stopped"


def test_iterate_stop_with_tree_restores(
    tmp_path: Path,
    capsys,
    monkeypatch: pytest.MonkeyPatch,
    clear_agent_session: None,
) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    tree = "deadbeef"
    save_objective(resolve_objectives_path(root), "master", _running_objective(tree=tree))
    _seed_tasks(
        root,
        [
            {"id": 1, "title": "attempt", "status": "pending", "dependencies": [], "attempt": 1},
        ],
    )
    calls: list[tuple] = []

    def _fake_restore(project_root: Path, *, tree: str | None, became_best: bool) -> bool:
        calls.append((project_root, tree, became_best))
        return True

    monkeypatch.setattr("cyclopsctl.iteration_cli.restore_winning_tree", _fake_restore)

    code = main(["iterate", "stop", "--project-root", str(root), "--yes"])
    captured = capsys.readouterr()
    assert code == 0
    assert "stopped" in captured.out.lower()
    stored = load_objective(resolve_objectives_path(root), "master")
    assert stored is not None
    assert stored.status == "stopped"
    assert stored.reason == "operator"
    assert load_tag_tasks(resolve_tasks_json_path(root), "master")[0]["status"] == "deferred"
    assert calls == [(root.resolve(), tree, False)]


def test_iterate_stop_refuses_agent_session(
    tmp_path: Path, capsys, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    save_objective(resolve_objectives_path(root), "master", _running_objective())
    monkeypatch.setenv(AGENT_SESSION_ENV, "1")

    code = main(["iterate", "stop", "--project-root", str(root), "--yes"])
    captured = capsys.readouterr()
    assert code == 1
    assert AGENT_SESSION_ENV in captured.err


def test_iterate_stop_terminal_objective_no_op(
    tmp_path: Path, capsys, clear_agent_session: None
) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    save_objective(
        resolve_objectives_path(root),
        "master",
        IterationObjective(
            measure="python score.py",
            direction="max",
            max_attempts=5,
            plateau=3,
            max_failures=2,
            deadline=None,
            status="done",
            reason="attempts",
            barren_plans=0,
        ),
    )

    code = main(["iterate", "stop", "--project-root", str(root), "--yes"])
    captured = capsys.readouterr()
    assert code == 0
    assert "already done" in captured.out


def test_iterate_status_plain_shows_timeout_and_failure_kind(tmp_path: Path) -> None:
    from cyclopsctl.iteration_cli import format_iterate_status_plain
    from cyclopsctl.iteration_objectives import Measurement

    obj = IterationObjective(
        measure="python -m harness.measure_research",
        check="python -m pytest harness/tests/test_harness.py",
        direction="max",
        max_attempts=10,
        plateau=4,
        max_failures=3,
        deadline=None,
        status="stopped",
        reason="baseline_timeout",
        barren_plans=0,
        check_timeout_seconds=135,
        measurements=[
            Measurement(
                n=0,
                ok=False,
                at="2026-12-14T15:39:41+00:00",
                error="check timed out",
                failure_kind="check_timeout",
                timeout_seconds=180.0,
                stage_durations={"check": 180.0},
            )
        ],
    )
    rendered = format_iterate_status_plain(tag="phase-2", objective=obj, project_root=tmp_path)
    assert "Reason: baseline_timeout" in rendered
    assert "Check timeout: 135s" in rendered
    assert "Latest failure: check_timeout (180s)" in rendered
