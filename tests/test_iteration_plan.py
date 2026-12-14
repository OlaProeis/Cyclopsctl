"""Planner acceptance: add-patch promotion, rejections, barren stop, snapshot, prompt."""

from __future__ import annotations

import json
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pytest

from cyclopsctl.iteration import advance_iteration, resolve_iteration_log_path
from cyclopsctl.iteration_objectives import (
    BestRecord,
    IterationObjective,
    Measurement,
    load_objective,
    resolve_objectives_path,
    save_objective,
)
from cyclopsctl.iteration_config import IterationConfig
from cyclopsctl.iteration_measure import IterationMeasureRun
from cyclopsctl.iteration_plan import (
    DOMAIN_LEAN_TEMPLATE,
    DOMAIN_RESEARCH_TEMPLATE,
    IterationPlanError,
    IterationPlanPatchError,
    IterationPlanRun,
    append_iteration_ledger,
    apply_iteration_plan_patch,
    build_iteration_planner_prompt,
    capture_pre_planner_diffstat,
    format_experiment_ledger,
    format_score_series,
    load_iteration_ledger,
    parse_iteration_plan_reply,
    planner_objective_json,
    render_iteration_planner_prompt,
    run_iteration_planner,
)
from cyclopsctl.memory import load_facts, facts_path
from cyclopsctl.tasks.store import (
    load_complexity_report,
    resolve_tasks_json_path,
    save_tasks_document,
    tag_complexity_report_path,
)
from cyclopsctl.iteration_tree import commit_winning_tree

from test_iteration_tree import _init_repo, _measurement


def _minimal_planner_kwargs(
    *,
    pre_restore_diffstat: str,
    score_series_json: str = "[]",
) -> dict:
    objective = IterationObjective(
        measure="python score.py",
        direction="max",
        max_attempts=3,
        plateau=2,
        max_failures=2,
        deadline=None,
        status="running",
        reason=None,
        barren_plans=0,
    )
    return {
        "objective_json": planner_objective_json(objective),
        "measure_command": objective.measure,
        "best_json": "null",
        "latest_measurement_json": "{}",
        "score_series_json": score_series_json,
        "pre_restore_diffstat": pre_restore_diffstat,
        "measure_log_tail": "",
        "task_summaries_json": "[]",
        "max_new_tasks": 3,
    }


def _git(root: Path, *args: str) -> str:
    completed = subprocess.run(
        ["git", *args],
        cwd=root,
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    return (completed.stdout or "").strip()


def test_planner_prompt_includes_diffstat_lines(tmp_path: Path) -> None:
    _init_repo(tmp_path)
    (tmp_path / "a.txt").write_text("changed\n", encoding="utf-8")
    diffstat = capture_pre_planner_diffstat(tmp_path, baseline_tree=None)
    assert "a.txt" in diffstat

    prompt = build_iteration_planner_prompt(
        **_minimal_planner_kwargs(pre_restore_diffstat=diffstat)
    )
    assert "## Pre-restore diffstat" in prompt
    assert "a.txt" in prompt
    assert diffstat.strip() in prompt


def test_diffstat_uses_prior_best_tree_not_head(tmp_path: Path) -> None:
    _init_repo(tmp_path)
    (tmp_path / "a.txt").write_text("best\n", encoding="utf-8")
    measurement = _measurement(score=2.0)
    tree = commit_winning_tree(tmp_path, tag="demo", measurement=measurement)
    assert tree

    (tmp_path / "a.txt").write_text("attempt\n", encoding="utf-8")
    (tmp_path / "new.txt").write_text("x\n", encoding="utf-8")
    diffstat = capture_pre_planner_diffstat(tmp_path, baseline_tree=tree)
    assert "new.txt" in diffstat
    assert "a.txt" in diffstat


def test_denylist_paths_are_absent_from_diffstat(tmp_path: Path) -> None:
    _init_repo(tmp_path)
    (tmp_path / "a.txt").write_text("v2\n", encoding="utf-8")
    (tmp_path / ".env").write_text("SECRET\n", encoding="utf-8")
    cyclops = tmp_path / ".cyclopsctl"
    cyclops.mkdir()
    (cyclops / "state.json").write_text("{}\n", encoding="utf-8")

    diffstat = capture_pre_planner_diffstat(tmp_path, baseline_tree=None)
    assert "a.txt" in diffstat
    assert ".env" not in diffstat
    assert ".cyclopsctl" not in diffstat


def test_git_stub_failure_yields_empty_diffstat_and_warning(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    _init_repo(tmp_path)
    (tmp_path / "a.txt").write_text("changed\n", encoding="utf-8")

    def broken_git(
        args: list[str],
        root: Path,
        env: dict[str, str],
    ) -> subprocess.CompletedProcess[str]:
        if args[:3] == ["git", "rev-parse", "--is-inside-work-tree"]:
            return subprocess.CompletedProcess(args, 128, "", "fatal: not a git repository")
        return subprocess.CompletedProcess(args, 0, "", "")

    with caplog.at_level("WARNING"):
        diffstat = capture_pre_planner_diffstat(
            tmp_path,
            baseline_tree=None,
            run_git=broken_git,
        )
    assert diffstat == ""
    assert any("pre-planner diffstat" in record.message.lower() for record in caplog.records)

    prompt = build_iteration_planner_prompt(
        **_minimal_planner_kwargs(pre_restore_diffstat=diffstat)
    )
    assert "(empty)" in prompt


def test_planner_prompt_includes_measure_and_score_series() -> None:
    objective = IterationObjective(
        measure="python -m pytest tests/test_score.py",
        direction="min",
        max_attempts=5,
        plateau=2,
        max_failures=2,
        deadline=None,
        status="running",
        reason=None,
        barren_plans=0,
        measurements=[
            Measurement(
                n=1,
                ok=True,
                at="2026-01-01T00:00:00+00:00",
                score=0.9,
                parts={},
                log=None,
                tree=None,
            ),
            Measurement(
                n=2,
                ok=False,
                at="2026-01-02T00:00:00+00:00",
                error="exit 1",
                parts={},
                log=None,
                tree=None,
            ),
        ],
        best=BestRecord(
            n=1,
            score=0.9,
            tree="abc123",
            at="2026-01-01T00:00:00+00:00",
        ),
    )
    latest = objective.measurements[-1]
    series = format_score_series(objective.measurements)
    prompt = build_iteration_planner_prompt(
        objective_json=planner_objective_json(objective),
        measure_command=objective.measure,
        best_json=json.dumps(objective.best.to_dict(), indent=2),
        latest_measurement_json=json.dumps(latest.to_dict(), indent=2),
        score_series_json=series,
        pre_restore_diffstat=" score.py | 2 +1",
        measure_log_tail="line one\nline two",
        task_summaries_json=json.dumps(
            [{"id": 1, "title": "Scaffold", "status": "done", "attempt": None}]
        ),
        max_new_tasks=3,
    )
    assert objective.measure in prompt
    assert "python -m pytest tests/test_score.py" in prompt
    assert '"n": 1' in prompt
    assert '"ok": true' in prompt
    assert '"score": 0.9' in prompt
    assert '"error": "exit 1"' in prompt
    assert "## Score series" in prompt
    assert "at most **3**" in prompt


def test_experiment_ledger_includes_samples_and_cost_when_present() -> None:
    objective = IterationObjective(
        measure="python score.py",
        direction="max",
        max_attempts=3,
        plateau=2,
        max_failures=2,
        deadline=None,
        status="running",
        reason=None,
        barren_plans=0,
        measurements=[
            Measurement(
                n=0,
                ok=True,
                at="2026-01-01T00:00:00+00:00",
                score=1.0,
                samples=[1.0, 1.0],
                cost=0.5,
            ),
            Measurement(
                n=1,
                ok=True,
                at="2026-01-02T00:00:00+00:00",
                score=2.0,
            ),
        ],
        best=BestRecord(
            n=1,
            score=2.0,
            tree="abc",
            at="2026-01-02T00:00:00+00:00",
        ),
    )
    rows = json.loads(format_experiment_ledger(objective, tasks=[]))
    assert len(rows) == 2
    assert rows[0]["samples"] == [1.0, 1.0]
    assert rows[0]["cost"] == 0.5
    assert "samples" not in rows[1]
    assert "cost" not in rows[1]


TAG = "master"


def _objective(*, barren_plans: int = 1) -> IterationObjective:
    return IterationObjective(
        measure="python score.py",
        direction="max",
        max_attempts=3,
        plateau=2,
        max_failures=2,
        deadline=None,
        status="running",
        reason=None,
        barren_plans=barren_plans,
    )


def _seed_queue(root: Path) -> Path:
    path = resolve_tasks_json_path(root)
    save_tasks_document(
        path,
        {
            TAG: {
                "tasks": [
                    {
                        "id": 1,
                        "title": "Scaffold",
                        "description": "d",
                        "status": "done",
                        "dependencies": [],
                        "priority": "medium",
                    },
                    {
                        "id": 2,
                        "title": "Earlier attempt",
                        "description": "d",
                        "status": "done",
                        "dependencies": [],
                        "priority": "medium",
                        "attempt": 2,
                    },
                ]
            }
        },
    )
    save_objective(resolve_objectives_path(root), TAG, _objective())
    return path


def _add_patch(*dependencies: list) -> dict:
    first_deps, second_deps = dependencies if len(dependencies) == 2 else ([], [])
    return {
        "summary": "next attempt",
        "ops": [
            {
                "op": "add",
                "ref": "new-1",
                "reason": "score stalled on the parser",
                "task": {
                    "title": "Tighten the parser",
                    "description": "follow the measurement",
                    "priority": "high",
                    "dependencies": first_deps,
                    "complexity": 5,
                },
            },
            {
                "op": "add",
                "ref": "new-2",
                "reason": "depends on the parser change",
                "task": {
                    "title": "Cover the parser",
                    "dependencies": second_deps or ["new-1"],
                },
            },
        ],
    }


def test_valid_add_sets_attempt_and_promotes(tmp_path: Path) -> None:
    _seed_queue(tmp_path)
    applied = apply_iteration_plan_patch(
        tmp_path,
        _add_patch(),
        tag=TAG,
        max_new_tasks=3,
    )
    assert applied.added_ids == (3, 4)
    assert applied.promoted_id == 3
    assert applied.attempt == 3

    stored = json.loads(resolve_tasks_json_path(tmp_path).read_text(encoding="utf-8"))
    added = stored[TAG]["tasks"][2:]
    assert added[0]["status"] == "pending"
    assert added[0]["attempt"] == 3
    assert added[0]["complexity"] == 5
    assert "phase" not in added[0]
    assert added[1]["status"] == "deferred"
    assert added[1]["attempt"] == 3
    assert added[1]["dependencies"] == ["3"]
    assert "complexity" not in added[1]

    objective = load_objective(resolve_objectives_path(tmp_path), TAG)
    assert objective is not None
    assert objective.barren_plans == 0

    report = load_complexity_report(tag_complexity_report_path(tmp_path, TAG))
    scores = {item["taskId"]: item["complexityScore"] for item in report["complexityAnalysis"]}
    assert scores[3] == 5


def test_cloud_field_rejects_without_tasks_change(tmp_path: Path) -> None:
    path = _seed_queue(tmp_path)
    before_tasks = path.read_bytes()
    before_objective = resolve_objectives_path(tmp_path).read_bytes()
    patch = _add_patch()
    patch["ops"][0]["task"]["executor"] = "cloud"
    with pytest.raises(IterationPlanPatchError, match="executor"):
        apply_iteration_plan_patch(tmp_path, patch, tag=TAG, max_new_tasks=3)
    assert path.read_bytes() == before_tasks
    assert resolve_objectives_path(tmp_path).read_bytes() == before_objective


def test_edit_op_rejects_without_tasks_change(tmp_path: Path) -> None:
    path = _seed_queue(tmp_path)
    before_tasks = path.read_bytes()
    patch = {"summary": "edit attempt", "ops": [{"op": "edit", "reason": "not allowed"}]}
    with pytest.raises(IterationPlanPatchError, match="edit"):
        apply_iteration_plan_patch(tmp_path, patch, tag=TAG, max_new_tasks=3)
    assert path.read_bytes() == before_tasks


def test_empty_ops_apply_rejects_without_tasks_change(tmp_path: Path) -> None:
    path = _seed_queue(tmp_path)
    before_tasks = path.read_bytes()
    with pytest.raises(IterationPlanPatchError, match="empty"):
        apply_iteration_plan_patch(
            tmp_path,
            {"summary": "nothing", "ops": []},
            tag=TAG,
            max_new_tasks=3,
        )
    assert path.read_bytes() == before_tasks


def _objective_with_measurements() -> IterationObjective:
    objective = _objective(barren_plans=0)
    objective.measurements = [
        Measurement(
            n=0,
            ok=True,
            at="2026-01-01T00:00:00+00:00",
            score=1.5,
            parts={},
            log=None,
            tree=None,
        ),
        Measurement(
            n=1,
            ok=False,
            at="2026-01-02T00:00:00+00:00",
            error="exit 1",
            parts={},
            log=None,
            tree=None,
        ),
    ]
    objective.best = BestRecord(
        n=0,
        score=1.5,
        tree=None,
        at="2026-01-01T00:00:00+00:00",
    )
    return objective


def test_planner_agent_prompt_contains_score_series_and_diffstat(tmp_path: Path) -> None:
    head = _init_repo(tmp_path)
    (tmp_path / "a.txt").write_text("after measure\n", encoding="utf-8")
    _seed_queue(tmp_path)
    objective = _objective_with_measurements()
    objective.best = BestRecord(
        n=0,
        score=1.5,
        tree=head,
        at="2026-01-01T00:00:00+00:00",
    )
    save_objective(resolve_objectives_path(tmp_path), TAG, objective)

    result, prompts = _run_planner(tmp_path, [json.dumps(_add_patch())])
    assert result.outcome == "applied"
    assert len(prompts) == 1
    prompt = prompts[0]
    assert "## Score series" in prompt
    assert '"score": 1.5' in prompt
    assert '"error": "exit 1"' in prompt
    assert "## Pre-restore diffstat" in prompt
    assert "a.txt" in prompt


class _FakeRun:
    def __init__(self, result: str, *, run_id: str = "run-1") -> None:
        self.result = result
        self.status = "finished"
        self.id = run_id

    def wait(self) -> _FakeRun:
        return self


class _FakeAgent:
    def __init__(self) -> None:
        self.agent_id = "agent-plan"

    def close(self) -> None:
        return None


def _planner_config() -> IterationConfig:
    return IterationConfig(model="planner-test-model", plan_timeout_seconds=30)


def _run_planner(
    root: Path,
    replies: list[str],
    *,
    mutate_tasks_first: bool = False,
    mutate_objectives_first: bool = False,
):
    remaining = list(replies)
    prompts: list[str] = []
    tasks_path = resolve_tasks_json_path(root)
    objectives_path = resolve_objectives_path(root)

    def create_agent(**_kwargs: object) -> _FakeAgent:
        return _FakeAgent()

    def send_fn(_agent: _FakeAgent, prompt: str) -> _FakeRun:
        prompts.append(prompt)
        if not remaining:
            raise AssertionError("no more fake replies")
        if len(prompts) == 1:
            if mutate_tasks_first:
                tasks_path.write_text(
                    tasks_path.read_text(encoding="utf-8") + "\nMUTATED\n",
                    encoding="utf-8",
                )
            if mutate_objectives_first:
                objectives_path.write_text(
                    objectives_path.read_text(encoding="utf-8") + "\nOBJ_MUTATED\n",
                    encoding="utf-8",
                )
        return _FakeRun(remaining.pop(0), run_id=f"run-{len(prompts)}")

    result = run_iteration_planner(
        root,
        tag=TAG,
        config=_planner_config(),
        create_agent=create_agent,
        send_fn=send_fn,
    )
    return result, prompts


def test_snapshot_mutation_restores_files(tmp_path: Path) -> None:
    path = _seed_queue(tmp_path)
    mutated_marker = "MUTATED"
    result, prompts = _run_planner(
        tmp_path,
        [json.dumps(_add_patch()), json.dumps(_add_patch())],
        mutate_tasks_first=True,
    )
    assert result.outcome == "applied"
    assert result.barren_plans == 0
    stored = path.read_text(encoding="utf-8")
    assert mutated_marker not in stored
    assert "Tighten the parser" in stored
    assert len(prompts) == 2
    assert "snapshot drifted" in prompts[1]


def test_snapshot_objectives_drift_restores_both_files(tmp_path: Path) -> None:
    _seed_queue(tmp_path)
    objectives_path = resolve_objectives_path(tmp_path)
    result, prompts = _run_planner(
        tmp_path,
        [json.dumps(_add_patch()), json.dumps(_add_patch())],
        mutate_objectives_first=True,
    )
    assert result.outcome == "applied"
    assert "OBJ_MUTATED" not in objectives_path.read_text(encoding="utf-8")
    assert len(prompts) == 2
    assert "snapshot drifted" in prompts[1]
    assert "objectives" in prompts[1]


def test_second_barren_reply_sets_reason_planner(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _seed_queue(tmp_path)
    save_objective(resolve_objectives_path(tmp_path), TAG, _objective(barren_plans=0))
    empty = json.dumps({"summary": "nothing to add", "ops": []})

    first, _prompts = _run_planner(tmp_path, [empty])
    assert first.outcome == "barren"
    assert first.barren_plans == 1
    running = load_objective(resolve_objectives_path(tmp_path), TAG)
    assert running is not None
    assert running.status == "running"
    assert running.reason is None

    second, _prompts = _run_planner(tmp_path, [empty])
    assert second.outcome == "stopped"
    assert second.reason == "planner"
    stopped = load_objective(resolve_objectives_path(tmp_path), TAG)
    assert stopped is not None
    assert stopped.status == "stopped"
    assert stopped.reason == "planner"
    assert stopped.barren_plans == 2
    assert "planner" in capsys.readouterr().err
    facts = load_facts(facts_path(tmp_path))
    assert any("planner" in fact.text for fact in facts)


def test_repair_success_clears_barren_plans(tmp_path: Path) -> None:
    _seed_queue(tmp_path)
    assert load_objective(resolve_objectives_path(tmp_path), TAG).barren_plans == 1
    result, prompts = _run_planner(tmp_path, ["not json", json.dumps(_add_patch())])
    assert result.outcome == "applied"
    assert result.barren_plans == 0
    assert "Validation error" in prompts[1]
    objective = load_objective(resolve_objectives_path(tmp_path), TAG)
    assert objective is not None
    assert objective.barren_plans == 0


def _single_add_patch(**task_fields: object) -> dict:
    task: dict = {
        "title": "Planner task",
        "description": "d",
        "priority": "medium",
        "dependencies": [],
    }
    task.update(task_fields)
    return {
        "summary": "one new task",
        "ops": [
            {
                "op": "add",
                "ref": "new-only",
                "reason": "try a new approach",
                "task": task,
            }
        ],
    }


def test_new_task_with_model_tier(tmp_path: Path) -> None:
    _seed_queue(tmp_path)
    apply_iteration_plan_patch(
        tmp_path,
        _single_add_patch(modelTier="high"),
        tag=TAG,
        max_new_tasks=3,
    )
    stored = json.loads(resolve_tasks_json_path(tmp_path).read_text(encoding="utf-8"))
    added = next(t for t in stored[TAG]["tasks"] if t.get("title") == "Planner task")
    assert added["modelTier"] == "high"


def test_new_task_legacy_complexity(tmp_path: Path) -> None:
    _seed_queue(tmp_path)
    apply_iteration_plan_patch(
        tmp_path,
        _single_add_patch(complexity=6),
        tag=TAG,
        max_new_tasks=3,
    )
    stored = json.loads(resolve_tasks_json_path(tmp_path).read_text(encoding="utf-8"))
    added = next(t for t in stored[TAG]["tasks"] if t.get("title") == "Planner task")
    assert added["complexity"] == 6
    assert added["modelTier"] == "medium"


def test_new_task_invalid_tier_raises(tmp_path: Path) -> None:
    _seed_queue(tmp_path)
    with pytest.raises(IterationPlanError, match="modelTier"):
        apply_iteration_plan_patch(
            tmp_path,
            _single_add_patch(modelTier="extreme"),
            tag=TAG,
            max_new_tasks=3,
        )


def test_new_task_no_tier_no_complexity(tmp_path: Path) -> None:
    _seed_queue(tmp_path)
    apply_iteration_plan_patch(
        tmp_path,
        _single_add_patch(),
        tag=TAG,
        max_new_tasks=3,
    )
    stored = json.loads(resolve_tasks_json_path(tmp_path).read_text(encoding="utf-8"))
    added = next(t for t in stored[TAG]["tasks"] if t.get("title") == "Planner task")
    assert "modelTier" not in added


def test_complexity_report_row_includes_tier(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _seed_queue(tmp_path)
    captured: list[list[dict[str, Any]]] = []

    def _capture_merge(
        project_root: Path,
        tag: str,
        rows: list[dict[str, Any]],
    ) -> None:
        captured.append(list(rows))
        from cyclopsctl.tasks import store as store_mod

        store_mod.merge_complexity_rows(project_root, tag, rows)

    import cyclopsctl.iteration_plan as plan_mod

    monkeypatch.setattr(plan_mod, "merge_complexity_rows", _capture_merge)
    apply_iteration_plan_patch(
        tmp_path,
        _single_add_patch(modelTier="high"),
        tag=TAG,
        max_new_tasks=3,
    )
    assert captured
    row = next(r for r in captured[0] if r.get("modelTier") == "high")
    assert row["taskTitle"] == "Planner task"


def test_dependency_on_existing_id_rejects(tmp_path: Path) -> None:
    path = _seed_queue(tmp_path)
    before_tasks = path.read_bytes()
    patch = _add_patch([1], [])
    with pytest.raises(IterationPlanPatchError, match="existing task 1"):
        apply_iteration_plan_patch(tmp_path, patch, tag=TAG, max_new_tasks=3)
    assert path.read_bytes() == before_tasks


_PLAN_AUDIT_CLOCK = datetime(2026, 8, 10, 9, 30, tzinfo=timezone.utc)


def test_advance_iteration_appends_plan_audit_line(tmp_path: Path) -> None:
    save_tasks_document(
        resolve_tasks_json_path(tmp_path),
        {TAG: {"tasks": [{"id": 1, "title": "done", "status": "done", "dependencies": []}]}},
    )
    save_objective(
        resolve_objectives_path(tmp_path),
        TAG,
        IterationObjective(
            measure="python score.py",
            direction="max",
            max_attempts=5,
            plateau=3,
            max_failures=3,
            deadline=None,
            status="running",
            reason=None,
            barren_plans=0,
        ),
    )

    def _clock() -> datetime:
        return _PLAN_AUDIT_CLOCK

    advance_iteration(
        tmp_path,
        tag=TAG,
        config=IterationConfig(),
        clock=_clock,
        measure=lambda *a, **k: IterationMeasureRun(
            n=0,
            log_path=Path("m.log"),
            interrupted=False,
            error="exit 1",
            check_exit_code=None,
            measure_exit_code=1,
            timed_out=False,
            output_tail="",
            check_ran=False,
            measure_ran=True,
        ),
        diffstat=lambda *a, **k: "",
        restore=lambda *a, **k: False,
        plan=lambda *a, **k: IterationPlanRun(outcome="barren", barren_plans=1, reason="empty"),
    )

    lines = resolve_iteration_log_path(tmp_path).read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2
    plan_line = json.loads(lines[1])
    assert plan_line == {
        "kind": "plan",
        "outcome": "barren",
        "rejection_reason": "empty",
        "tag": TAG,
        "time": _PLAN_AUDIT_CLOCK.isoformat(),
    }


def test_losing_attempt_preserves_pre_restore_diffstat_for_planner(tmp_path: Path) -> None:
    """Captured diffstat must reach the planner even after restore wipes the losing attempt."""
    _init_repo(tmp_path)
    (tmp_path / "a.txt").write_text("winner\n", encoding="utf-8")
    win = Measurement(n=0, ok=True, score=10.0, at="2026-06-02T12:00:00+00:00")
    win_tree = commit_winning_tree(tmp_path, tag=TAG, measurement=win)
    assert win_tree

    save_tasks_document(
        resolve_tasks_json_path(tmp_path),
        {
            TAG: {
                "tasks": [
                    {"id": 1, "title": "Scaffold", "status": "done", "dependencies": []},
                    {
                        "id": 2,
                        "title": "Try tweak",
                        "status": "done",
                        "dependencies": [],
                        "attempt": 1,
                    },
                ]
            }
        },
    )
    objective = IterationObjective(
        measure="python score.py",
        direction="max",
        max_attempts=5,
        plateau=3,
        max_failures=3,
        deadline=None,
        status="running",
        reason=None,
        barren_plans=0,
        measurements=[win],
        best=BestRecord(n=0, score=10.0, tree=win_tree, at=win.at),
    )
    save_objective(resolve_objectives_path(tmp_path), TAG, objective)

    # Attempt 1 edits a.txt and adds extra.txt, then scores worse than best.
    (tmp_path / "a.txt").write_text("losing attempt\n", encoding="utf-8")
    (tmp_path / "extra.txt").write_text("temp file\n", encoding="utf-8")

    prompts: list[str] = []

    def _send(_agent: _FakeAgent, prompt: str) -> _FakeRun:
        prompts.append(prompt)
        return _FakeRun(json.dumps(_single_add_patch()), run_id="run-1")

    outcome = advance_iteration(
        tmp_path,
        tag=TAG,
        config=_planner_config(),
        clock=lambda: _PLAN_AUDIT_CLOCK,
        measure=lambda *a, **k: IterationMeasureRun(
            n=1,
            log_path=Path("m1.log"),
            interrupted=False,
            error=None,
            check_exit_code=None,
            measure_exit_code=0,
            timed_out=False,
            output_tail='{"score": 8.0}',
            check_ran=False,
            measure_ran=True,
        ),
        create_agent=lambda **_kw: _FakeAgent(),
        send_fn=_send,
    )

    assert outcome == "promoted"
    # Worktree was restored back to the winning tree:
    assert (tmp_path / "a.txt").read_text(encoding="utf-8") == "winner\n"
    assert not (tmp_path / "extra.txt").exists()
    # Yet the planner saw the pre-restore diffstat for the losing attempt:
    assert len(prompts) == 1
    assert "## Pre-restore diffstat" in prompts[0]
    assert "a.txt" in prompts[0]
    assert "extra.txt" in prompts[0]
    assert "## Experiment ledger" in prompts[0]
    assert "Try tweak" in prompts[0]


def test_parts_comparison_and_experiment_ledger_in_planner_prompt(tmp_path: Path) -> None:
    from cyclopsctl.iteration_plan import (
        append_iteration_ledger,
        format_parts_comparison,
    )

    _seed_queue(tmp_path)
    best_m = Measurement(
        n=0,
        ok=True,
        score=0.80,
        parts={"task_a": 1.0, "task_b": 0.6, "mode": "v1"},
        log=None,
        at="2026-01-01T00:00:00+00:00",
        tree="tree0",
    )
    latest_m = Measurement(
        n=1,
        ok=True,
        score=0.75,
        parts={"task_a": 0.5, "task_b": 1.0, "task_c": 0.9, "mode": "v2"},
        log=None,
        at="2026-01-02T00:00:00+00:00",
        tree=None,
    )
    comparison = json.loads(format_parts_comparison(best_m, latest_m))
    assert comparison["task_a"] == {"best": 1.0, "latest": 0.5, "delta": -0.5}
    assert comparison["task_b"] == {"best": 0.6, "latest": 1.0, "delta": 0.4}
    assert comparison["task_c"] == {"latest": 0.9}
    assert comparison["mode"] == {"best": "v1", "latest": "v2"}

    objective = _objective(barren_plans=0)
    objective.measurements = [best_m, latest_m]
    objective.best = BestRecord(n=0, score=0.80, tree="tree0", at=best_m.at)
    save_objective(resolve_objectives_path(tmp_path), TAG, objective)
    append_iteration_ledger(
        tmp_path,
        tag=TAG,
        kind="plan",
        attempt=2,
        summary="Switch parser to streaming mode",
        timestamp=_PLAN_AUDIT_CLOCK,
    )
    append_iteration_ledger(
        tmp_path,
        tag=TAG,
        kind="measure",
        n=1,
        attempt=2,
        diffstat=" src/parser.py | 14 ++++++++------",
        timestamp=_PLAN_AUDIT_CLOCK,
    )

    result, prompts = _run_planner(tmp_path, [json.dumps(_single_add_patch())])
    assert result.outcome == "applied"
    prompt = prompts[0]
    assert "## Parts comparison (latest vs best)" in prompt
    assert '"delta": -0.5' in prompt
    assert '"delta": 0.4' in prompt
    assert "## Experiment ledger" in prompt
    assert "Switch parser to streaming mode" in prompt
    assert "src/parser.py" in prompt
    assert "Earlier attempt" in prompt


def test_measure_log_tail_keeps_200_lines(tmp_path: Path) -> None:
    _seed_queue(tmp_path)
    log_rel = ".cyclopsctl/logs/iteration-measure-0.log"
    log_file = tmp_path / log_rel
    log_file.parent.mkdir(parents=True, exist_ok=True)
    log_file.write_text(
        "\n".join(f"log-line-{i}" for i in range(1, 251)) + "\n",
        encoding="utf-8",
    )
    objective = _objective(barren_plans=0)
    objective.measurements = [
        Measurement(
            n=0,
            ok=True,
            score=1.0,
            parts={},
            log=log_rel,
            at="2026-01-01T00:00:00+00:00",
            tree=None,
        )
    ]
    save_objective(resolve_objectives_path(tmp_path), TAG, objective)

    result, prompts = _run_planner(tmp_path, [json.dumps(_single_add_patch())])
    assert result.outcome == "applied"
    assert "log-line-50\n" not in prompts[0]
    assert "log-line-51\n" in prompts[0]
    assert "log-line-250" in prompts[0]


def test_planner_passes_read_only_tools_to_create_agent(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import cyclopsctl.runner as runner_mod

    _seed_queue(tmp_path)
    captured_kwargs: list[dict[str, Any]] = []

    def _create_agent(**kwargs: Any) -> _FakeAgent:
        captured_kwargs.append(kwargs)
        return _FakeAgent()

    monkeypatch.setattr(runner_mod, "sdk_supports_tools", lambda: True)
    result = run_iteration_planner(
        tmp_path,
        tag=TAG,
        config=_planner_config(),
        create_agent=_create_agent,
        send_fn=lambda _a, _p: _FakeRun(json.dumps(_single_add_patch()), run_id="r1"),
    )
    assert result.outcome == "applied"
    assert len(captured_kwargs) == 1
    kwargs = captured_kwargs[0]
    tools = kwargs.get("tools") or (kwargs.get("options") or {}).get("tools")
    assert tools == ["read", "grep", "glob", "ls"]


def _pivot_objective(
    *,
    later_ok: int,
    pivot_after: int | None,
    domain: str = "default",
) -> IterationObjective:
    measurements = [
        Measurement(n=0, ok=True, at="2026-01-01T00:00:00+00:00", score=1.0),
    ]
    for index in range(later_ok):
        measurements.append(
            Measurement(
                n=index + 1,
                ok=True,
                at="2026-01-02T00:00:00+00:00",
                score=1.0,
            )
        )
    return IterationObjective(
        measure="python score.py",
        direction="max",
        max_attempts=8,
        plateau=5,
        max_failures=3,
        deadline=None,
        status="running",
        reason=None,
        barren_plans=0,
        measurements=measurements,
        best=BestRecord(n=0, score=1.0, tree="abc", at="2026-01-01T00:00:00+00:00"),
        pivot_after=pivot_after,
        domain=domain,  # type: ignore[arg-type]
    )


def test_parse_reply_accepts_optional_hypothesis_and_strategy() -> None:
    patch = _single_add_patch()
    legacy = parse_iteration_plan_reply(json.dumps(patch))
    assert legacy["summary"] == "one new task"
    assert "hypothesis" not in legacy
    assert "strategy" not in legacy

    patch["hypothesis"] = "  Switch to a p-adic weight.  "
    patch["strategy"] = "explore"
    parsed = parse_iteration_plan_reply(json.dumps(patch))
    assert parsed["hypothesis"] == "Switch to a p-adic weight."
    assert parsed["strategy"] == "explore"

    patch["strategy"] = "guess"
    with pytest.raises(IterationPlanPatchError):
        parse_iteration_plan_reply(json.dumps(patch))

    patch["strategy"] = "explore"
    patch["hypothesis"] = "h" * 501
    with pytest.raises(IterationPlanPatchError):
        parse_iteration_plan_reply(json.dumps(patch))


def test_ledger_persists_valid_constraints_hypothesis_and_strategy(tmp_path: Path) -> None:
    record = append_iteration_ledger(
        tmp_path,
        tag=TAG,
        kind="plan",
        attempt=2,
        summary="Try a different basis",
        hypothesis="Replace the Euclidean weight.",
        strategy="falsify",
        timestamp=datetime(2026, 1, 3, tzinfo=timezone.utc),
    )
    assert record["hypothesis"] == "Replace the Euclidean weight."
    assert record["strategy"] == "falsify"
    append_iteration_ledger(
        tmp_path,
        tag=TAG,
        kind="measure",
        n=1,
        attempt=2,
        valid=False,
        constraints={"energy_conserved": False},
        timestamp=datetime(2026, 1, 3, tzinfo=timezone.utc),
    )
    rows = load_iteration_ledger(tmp_path, tag=TAG)
    assert rows[0]["hypothesis"] == "Replace the Euclidean weight."
    assert rows[0]["strategy"] == "falsify"
    assert rows[1]["valid"] is False
    assert rows[1]["constraints"] == {"energy_conserved": False}

    objective = _pivot_objective(later_ok=1, pivot_after=None)
    objective.measurements[1].hypothesis = "Replace the Euclidean weight."
    objective.measurements[1].strategy = "falsify"
    objective.measurements[1].valid = False
    objective.measurements[1].constraints = {"energy_conserved": False}
    rendered = json.loads(
        format_experiment_ledger(objective, tasks=[], ledger_entries=rows)
    )
    matched = next(row for row in rendered if row["n"] == 1)
    assert matched["hypothesis"] == "Replace the Euclidean weight."
    assert matched["strategy"] == "falsify"
    assert matched["valid"] is False
    assert matched["constraints"]["energy_conserved"] is False


def test_stagnation_pivot_injected_at_threshold_and_omitted_below() -> None:
    kwargs = _minimal_planner_kwargs(pre_restore_diffstat="a.txt | 1 +")
    below = render_iteration_planner_prompt(
        _pivot_objective(later_ok=1, pivot_after=2),
        **kwargs,
    )
    assert "Stagnation pivot required" not in below

    at_threshold = render_iteration_planner_prompt(
        _pivot_objective(later_ok=2, pivot_after=2),
        **kwargs,
    )
    assert "## Stagnation pivot required" in at_threshold
    assert "2 of 5" in at_threshold
    assert '"explore"' in at_threshold
    assert '"falsify"' in at_threshold

    above = render_iteration_planner_prompt(
        _pivot_objective(later_ok=3, pivot_after=2),
        **kwargs,
    )
    assert "## Stagnation pivot required" in above
    assert "3 of 5" in above

    unset = render_iteration_planner_prompt(
        _pivot_objective(later_ok=3, pivot_after=None),
        **kwargs,
    )
    assert "Stagnation pivot required" not in unset


def test_domain_templates_append_for_research_and_lean_only() -> None:
    kwargs = _minimal_planner_kwargs(pre_restore_diffstat="")
    bare = build_iteration_planner_prompt(**kwargs)
    default = render_iteration_planner_prompt(
        _pivot_objective(later_ok=0, pivot_after=None, domain="default"),
        **kwargs,
    )
    assert default == bare
    assert "Research domain guidance" not in default
    assert "Lean domain guidance" not in default

    research = render_iteration_planner_prompt(
        _pivot_objective(later_ok=0, pivot_after=None, domain="research"),
        **kwargs,
    )
    lean = render_iteration_planner_prompt(
        _pivot_objective(later_ok=0, pivot_after=None, domain="lean"),
        **kwargs,
    )
    research_body = DOMAIN_RESEARCH_TEMPLATE.read_text(encoding="utf-8").strip()
    lean_body = DOMAIN_LEAN_TEMPLATE.read_text(encoding="utf-8").strip()
    assert research_body in research
    assert lean_body not in research
    assert lean_body in lean
    assert research_body not in lean
    assert research != default
    assert lean != default


def test_diffstat_omits_preserve_paths_and_appends_footer(tmp_path: Path) -> None:
    _init_repo(tmp_path)
    (tmp_path / "a.txt").write_text("changed\n", encoding="utf-8")
    notes = tmp_path / "notes"
    notes.mkdir()
    (notes / "journal.md").write_text("finding\n", encoding="utf-8")

    diffstat = capture_pre_planner_diffstat(
        tmp_path,
        baseline_tree=None,
        preserve_paths=["notes/**"],
    )
    code, _, footer = diffstat.partition("Preserved artifacts updated:")
    assert "a.txt" in code
    assert "journal.md" not in code
    assert footer.strip() == "notes/journal.md"

    (tmp_path / "a.txt").write_text("v1\n", encoding="utf-8")
    preserved_only = capture_pre_planner_diffstat(
        tmp_path,
        baseline_tree=None,
        preserve_paths=["notes/**"],
    )
    assert preserved_only == "Preserved artifacts updated: notes/journal.md"


def test_applied_plan_carries_hypothesis_and_strategy(tmp_path: Path) -> None:
    _seed_queue(tmp_path)
    save_objective(resolve_objectives_path(tmp_path), TAG, _objective(barren_plans=0))
    patch = _single_add_patch()
    patch["hypothesis"] = "Try a sparse basis."
    patch["strategy"] = "formalize"
    result, _prompts = _run_planner(tmp_path, [json.dumps(patch)])
    assert result.outcome == "applied"
    assert result.hypothesis == "Try a sparse basis."
    assert result.strategy == "formalize"


def test_planner_prompt_and_ledger_surface_failure_kind_and_timing(tmp_path: Path) -> None:
    stamp = "2026-12-02T00:00:00+00:00"
    obj = IterationObjective(
        measure="python score.py",
        check="python -m pytest harness/tests/test_harness.py",
        direction="max",
        max_attempts=5,
        plateau=3,
        max_failures=3,
        deadline=None,
        status="running",
        reason=None,
        barren_plans=0,
        check_timeout_seconds=60,
        protected_paths=["harness/**"],
        measurements=[
            Measurement(
                n=0,
                ok=True,
                score=40.0,
                at=stamp,
                stage_durations={"check": 45.0, "measure": 11.2},
            ),
            Measurement(
                n=1,
                ok=False,
                at=stamp,
                error="check timed out",
                failure_kind="check_timeout",
                stage_durations={"check": 60.0},
                timeout_seconds=60.0,
            ),
        ],
    )
    series = json.loads(format_score_series(obj.measurements))
    assert series[0]["stage_durations"] == {"check": 45.0, "measure": 11.2}
    assert series[1]["failure_kind"] == "check_timeout"
    assert series[1]["stage_durations"] == {"check": 60.0}

    ledger = json.loads(format_experiment_ledger(obj, tasks=[]))
    assert ledger[1]["failure_kind"] == "check_timeout"
    assert ledger[1]["timeout_seconds"] == 60.0
    assert ledger[1]["stage_durations"] == {"check": 60.0}

    kwargs = _minimal_planner_kwargs(pre_restore_diffstat="")
    kwargs.update(
        latest_measurement_json=json.dumps(obj.measurements[-1].to_dict(), indent=2),
        score_series_json=format_score_series(obj.measurements),
        experiment_ledger_json=format_experiment_ledger(obj, tasks=[]),
    )
    prompt = render_iteration_planner_prompt(obj, **kwargs)
    assert "## Timeout diagnostics" in prompt
    assert "check_timeout" in prompt
    assert "60.00s" in prompt
    assert "n=0: 45.00s" in prompt
    assert "harness/**" in prompt
