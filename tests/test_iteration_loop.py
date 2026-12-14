"""Rule order for advance_iteration. Measure and plan are fakes."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import pytest

from cyclopsctl.interrupt import RunInterruptedError
from cyclopsctl.iteration import advance_iteration
from cyclopsctl.iteration_config import IterationConfig
from cyclopsctl.iteration_measure import IterationMeasureRun
from cyclopsctl.iteration_objectives import (
    IterationObjective,
    load_objective,
    resolve_objectives_path,
    save_objective,
)
from cyclopsctl.iteration_plan import IterationPlanRun
from cyclopsctl.tasks.store import load_tag_tasks, resolve_tasks_json_path, save_tasks_document

TAG = "master"
_FUTURE = "2099-01-01T00:00:00+00:00"
_PAST = "2000-01-01T00:00:00+00:00"


def _clock_at(iso: str):
    moment = datetime.fromisoformat(iso)

    def _clock() -> datetime:
        return moment

    return _clock


def _objective(**overrides: object) -> IterationObjective:
    payload: dict = {
        "measure": "python score.py",
        "direction": "max",
        "max_attempts": 5,
        "plateau": 3,
        "max_failures": 3,
        "deadline": _FUTURE,
        "status": "running",
        "reason": None,
        "barren_plans": 0,
    }
    payload.update(overrides)
    return IterationObjective(**payload)  # type: ignore[arg-type]


def _task(
    task_id: int,
    *,
    status: str,
    attempt: int | None = None,
    dependencies: list | None = None,
) -> dict:
    task: dict = {
        "id": task_id,
        "title": f"Task {task_id}",
        "description": "d",
        "status": status,
        "dependencies": [] if dependencies is None else dependencies,
        "priority": "medium",
    }
    if attempt is not None:
        task["attempt"] = attempt
    return task


def _seed(root: Path, tasks: list[dict], objective: IterationObjective | None) -> None:
    save_tasks_document(resolve_tasks_json_path(root), {TAG: {"tasks": tasks}})
    if objective is not None:
        save_objective(resolve_objectives_path(root), TAG, objective)


def _status(root: Path, task_id: int) -> str:
    for task in load_tag_tasks(resolve_tasks_json_path(root), TAG):
        if task["id"] == task_id:
            return str(task["status"])
    raise AssertionError(task_id)


def _fail_run(n: int) -> IterationMeasureRun:
    return IterationMeasureRun(
        n=n,
        log_path=Path("iteration-measure.log"),
        interrupted=False,
        error="exit 1",
        check_exit_code=None,
        measure_exit_code=1,
        timed_out=False,
        output_tail="",
        check_ran=False,
        measure_ran=True,
    )


def _score_run(n: int, score: float = 1.0) -> IterationMeasureRun:
    return IterationMeasureRun(
        n=n,
        log_path=Path("iteration-measure.log"),
        interrupted=False,
        error=None,
        check_exit_code=None,
        measure_exit_code=0,
        timed_out=False,
        output_tail=f'{{"score": {score}}}',
        check_ran=False,
        measure_ran=True,
    )


def test_missing_objective_is_idle(tmp_path: Path) -> None:
    calls: list[str] = []
    _seed(tmp_path, [_task(1, status="done")], None)

    result = advance_iteration(
        tmp_path,
        tag=TAG,
        measure=lambda *a, **k: calls.append("measure") or _fail_run(0),
    )

    assert result == "idle"
    assert calls == []


def test_stopped_objective_does_not_promote(tmp_path: Path) -> None:
    calls: list[str] = []
    _seed(
        tmp_path,
        [
            _task(1, status="done"),
            _task(2, status="deferred", attempt=1),
        ],
        _objective(status="stopped", reason="operator"),
    )

    result = advance_iteration(
        tmp_path,
        tag=TAG,
        clock=_clock_at("2026-06-01T00:00:00+00:00"),
        measure=lambda *a, **k: calls.append("measure") or _fail_run(0),
    )

    assert result == "idle"
    assert calls == []
    assert _status(tmp_path, 2) == "deferred"
    stored = load_objective(resolve_objectives_path(tmp_path), TAG)
    assert stored is not None
    assert stored.status == "stopped"


def test_scaffold_pending_waits_before_deferred_attempt(tmp_path: Path) -> None:
    calls: list[str] = []
    _seed(
        tmp_path,
        [
            _task(1, status="pending"),
            _task(2, status="deferred", attempt=1, dependencies=[1]),
        ],
        _objective(),
    )

    result = advance_iteration(
        tmp_path,
        tag=TAG,
        clock=_clock_at("2026-06-01T00:00:00+00:00"),
        measure=lambda *a, **k: calls.append("measure") or _fail_run(0),
    )

    assert result == "idle"
    assert calls == []
    assert _status(tmp_path, 2) == "deferred"


@pytest.mark.parametrize("status", ["deferred", "blocked", "review", "in-progress"])
def test_unfinished_scaffold_statuses_idle(tmp_path: Path, status: str) -> None:
    _seed(tmp_path, [_task(1, status=status)], _objective())
    assert advance_iteration(tmp_path, tag=TAG, clock=_clock_at("2026-06-01T00:00:00+00:00")) == "idle"


def test_pending_attempt_idles_without_promoting_sibling(tmp_path: Path) -> None:
    _seed(
        tmp_path,
        [
            _task(1, status="done"),
            _task(2, status="pending", attempt=1),
            _task(3, status="deferred", attempt=1),
        ],
        _objective(),
    )

    result = advance_iteration(tmp_path, tag=TAG, clock=_clock_at("2026-06-01T00:00:00+00:00"))

    assert result == "idle"
    assert _status(tmp_path, 3) == "deferred"


def test_promotes_lowest_eligible_deferred_attempt(tmp_path: Path) -> None:
    calls: list[str] = []
    _seed(
        tmp_path,
        [
            _task(1, status="done"),
            _task(2, status="cancelled"),
            _task(4, status="deferred", attempt=1),
            _task(3, status="deferred", attempt=1, dependencies=[1]),
            _task(5, status="deferred", attempt=1, dependencies=[9]),
        ],
        _objective(),
    )

    result = advance_iteration(
        tmp_path,
        tag=TAG,
        clock=_clock_at("2026-06-01T00:00:00+00:00"),
        measure=lambda *a, **k: calls.append("measure") or _fail_run(0),
    )

    assert result == "promoted"
    assert calls == []
    assert _status(tmp_path, 3) == "pending"
    assert _status(tmp_path, 4) == "deferred"


def test_past_deadline_finishes_without_promoting(tmp_path: Path) -> None:
    restored: list[dict] = []
    _seed(
        tmp_path,
        [
            _task(1, status="done"),
            _task(2, status="deferred", attempt=1),
        ],
        _objective(deadline=_PAST),
    )

    result = advance_iteration(
        tmp_path,
        tag=TAG,
        clock=_clock_at("2026-06-01T00:00:00+00:00"),
        restore=lambda root, *, tree, became_best, preserve_paths=(): restored.append(
            {"tree": tree, "became_best": became_best}
        )
        or False,
        measure=lambda *a, **k: (_ for _ in ()).throw(AssertionError("measured")),
    )

    assert result == "finished"
    assert _status(tmp_path, 2) == "deferred"
    stored = load_objective(resolve_objectives_path(tmp_path), TAG)
    assert stored is not None
    assert stored.status == "done"
    assert stored.reason == "deadline"
    assert restored == [{"tree": None, "became_best": False}]


def test_measure_stop_restores_and_skips_planner(tmp_path: Path) -> None:
    order: list[str] = []
    _seed(tmp_path, [_task(1, status="done")], _objective(max_attempts=1, deadline=None))

    result = advance_iteration(
        tmp_path,
        tag=TAG,
        config=IterationConfig(),
        measure=lambda *a, **k: order.append("measure") or _fail_run(0),
        diffstat=lambda *a, **k: order.append("diffstat") or "",
        restore=lambda *a, **k: order.append("restore") or False,
        plan=lambda *a, **k: order.append("plan") or IterationPlanRun(outcome="barren", barren_plans=1),
    )

    assert result == "finished"
    assert order == ["measure", "restore"]
    stored = load_objective(resolve_objectives_path(tmp_path), TAG)
    assert stored is not None
    assert stored.status == "done"
    assert stored.reason == "attempts"
    assert len(stored.measurements) == 1


def test_continue_path_orders_diffstat_restore_then_plan(tmp_path: Path) -> None:
    order: list[str] = []
    _seed(tmp_path, [_task(1, status="done")], _objective(deadline=None))

    def _plan(*_a, **_k):
        order.append("plan")
        return IterationPlanRun(outcome="barren", barren_plans=1, reason="empty")

    result = advance_iteration(
        tmp_path,
        tag=TAG,
        config=IterationConfig(),
        measure=lambda *a, **k: order.append("measure") or _fail_run(0),
        diffstat=lambda root, *, baseline_tree, preserve_paths=(): order.append(f"diffstat:{baseline_tree}") or "",
        restore=lambda root, *, tree, became_best, preserve_paths=(): order.append(f"restore:{became_best}") or False,
        plan=_plan,
    )

    assert result == "idle"
    assert order == ["measure", "diffstat:None", "restore:False", "plan"]
    stored = load_objective(resolve_objectives_path(tmp_path), TAG)
    assert stored is not None
    assert stored.status == "running"
    assert stored.reason is None


def test_winning_measurement_skips_restore_and_promotes_plan(tmp_path: Path) -> None:
    order: list[tuple] = []
    _seed(tmp_path, [_task(1, status="done")], _objective(deadline=None))

    def _plan(root, **_k):
        order.append(("plan",))
        tasks = load_tag_tasks(resolve_tasks_json_path(root), TAG)
        tasks.append(_task(2, status="pending", attempt=1))
        from cyclopsctl.tasks.store import save_tag_tasks

        save_tag_tasks(resolve_tasks_json_path(root), tasks, tag=TAG)
        return IterationPlanRun(outcome="applied", barren_plans=0, added_ids=(2,))

    result = advance_iteration(
        tmp_path,
        tag=TAG,
        config=IterationConfig(),
        measure=lambda *a, **k: order.append(("measure",)) or _score_run(0),
        commit_tree=lambda root, *, tag, measurement, preserve_paths=(): order.append(("commit",)) or "abc123",
        diffstat=lambda *a, **k: order.append(("diffstat",)) or "",
        restore=lambda root, *, tree, became_best, preserve_paths=(): order.append(("restore", became_best, tree)) or False,
        plan=_plan,
    )

    assert result == "promoted"
    assert ("restore", True, "abc123") in order
    assert [name[0] for name in order] == ["measure", "commit", "diffstat", "restore", "plan"]
    assert _status(tmp_path, 2) == "pending"


def test_planner_stop_returns_finished(tmp_path: Path) -> None:
    _seed(tmp_path, [_task(1, status="done")], _objective(deadline=None))

    result = advance_iteration(
        tmp_path,
        tag=TAG,
        config=IterationConfig(),
        measure=lambda *a, **k: _fail_run(0),
        diffstat=lambda *a, **k: "",
        restore=lambda *a, **k: False,
        plan=lambda *a, **k: IterationPlanRun(outcome="stopped", barren_plans=2, reason="planner"),
    )

    assert result == "finished"


def test_deadline_during_measurement_stops_without_planning(tmp_path: Path) -> None:
    """No deferred attempt, so a past deadline is applied after the measurement."""
    planned = {"called": False}
    _seed(
        tmp_path,
        [_task(1, status="done")],
        _objective(deadline=_PAST, max_failures=5),
    )

    result = advance_iteration(
        tmp_path,
        tag=TAG,
        config=IterationConfig(),
        clock=_clock_at("2026-06-01T00:00:00+00:00"),
        measure=lambda *a, **k: _fail_run(0),
        restore=lambda *a, **k: False,
        plan=lambda *a, **k: planned.__setitem__("called", True),
    )

    assert result == "finished"
    assert planned["called"] is False
    stored = load_objective(resolve_objectives_path(tmp_path), TAG)
    assert stored is not None
    assert stored.reason == "deadline"


def test_interrupted_measure_does_not_plan_or_restore(tmp_path: Path) -> None:
    order: list[str] = []
    _seed(tmp_path, [_task(1, status="done")], _objective(status="pending", deadline=None))

    def _measure(*_a, **_k):
        order.append("measure")
        return IterationMeasureRun(
            n=0,
            log_path=Path("iteration-measure.log"),
            interrupted=True,
            error=None,
            check_exit_code=None,
            measure_exit_code=None,
            timed_out=False,
            output_tail="",
            check_ran=False,
            measure_ran=False,
        )

    with pytest.raises(RunInterruptedError):
        advance_iteration(
            tmp_path,
            tag=TAG,
            config=IterationConfig(),
            measure=_measure,
            restore=lambda *a, **k: order.append("restore") or False,
            plan=lambda *a, **k: order.append("plan"),
        )

    assert order == ["measure"]
    stored = load_objective(resolve_objectives_path(tmp_path), TAG)
    assert stored is not None
    assert stored.measurements == []
    assert stored.status == "running"


def _barren_plan(*_args, **_kwargs) -> IterationPlanRun:
    return IterationPlanRun(outcome="barren", barren_plans=1)


def _install_faked_advance(monkeypatch: pytest.MonkeyPatch, measures: list[float]):
    """Run the real advance rules with a fake measure and a barren planner."""
    from cyclopsctl.iteration import advance_iteration as real_advance

    def _advance(project_root: Path, **kwargs):
        def _measure(*_args, **_kwargs) -> IterationMeasureRun:
            measures.append(1.0)
            return _score_run(len(measures) - 1, 1.0)

        kwargs["measure"] = _measure
        kwargs["plan"] = _barren_plan
        kwargs["restore"] = lambda *_a, **_k: False
        kwargs["commit_tree"] = lambda *_a, **_k: "abc"
        kwargs["diffstat"] = lambda *_a, **_k: ""
        kwargs["clock"] = _clock_at("2026-06-01T00:00:00+00:00")
        return real_advance(project_root, **kwargs)

    monkeypatch.setattr("cyclopsctl.iteration.advance_iteration", _advance)


def _loop_repo(root: Path) -> None:
    (root / "prompts").mkdir(parents=True)
    (root / ".cyclopsctl" / "reports").mkdir(parents=True)
    (root / "prompts" / "first.md").write_text("# First\n", encoding="utf-8")
    (root / "current-handover-prompt.md").write_text(
        "# Task ID: 1\n\nImplement task 1.\n", encoding="utf-8"
    )
    (root / "update-handover-prompt.md").write_text("# Update\n", encoding="utf-8")
    (root / ".cyclopsctl" / "reports" / "complexity-report.json").write_text(
        '{"complexityAnalysis": []}', encoding="utf-8"
    )


def _loop_config(root: Path, *, cycles: int):
    from cyclopsctl.config import build_run_config

    return build_run_config(
        {
            "cycles": cycles,
            "project_root": root,
            "first_prompt": root / "prompts" / "first.md",
            "current_handover": root / "current-handover-prompt.md",
            "update_handover": root / "update-handover-prompt.md",
            "task_source": "sequential",
            "tag": TAG,
            "verification_run_by": "off",
        }
    )


def _loop_router():
    from cursor_sdk import ModelSelection

    from cyclopsctl.models import COMPOSER_MODEL_ID, ModelCapabilities
    from cyclopsctl.routing import ComplexityReport, ModelRouter

    return ModelRouter(
        default_model=COMPOSER_MODEL_ID,
        complexity_report=ComplexityReport(scores={}),
        capabilities=ModelCapabilities(
            composer=ModelSelection(id=COMPOSER_MODEL_ID),
            composer_standard=ModelSelection(id=COMPOSER_MODEL_ID),
            opus_available=False,
            opus=None,
        ),
    )


def _run_faked(root: Path, *, cycles: int):
    from cyclopsctl.loop import run_cycles
    from cyclopsctl.session import CycleSession
    from tests.test_loop import _FakeAgent

    def session_factory(**kwargs) -> CycleSession:
        return CycleSession(
            project_root=root,
            model=kwargs["model"],
            create_agent=lambda **_kw: _FakeAgent(),
        )

    return run_cycles(
        _loop_config(root, cycles=cycles),
        router=_loop_router(),
        session_factory=session_factory,
    )


def test_three_same_attempt_tasks_measure_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "repo"
    _loop_repo(root)
    _seed(
        root,
        [
            _task(1, status="pending", attempt=1),
            _task(2, status="deferred", attempt=1, dependencies=[1]),
            _task(3, status="deferred", attempt=1, dependencies=[2]),
        ],
        _objective(),
    )
    measures: list[float] = []
    _install_faked_advance(monkeypatch, measures)

    result = _run_faked(root, cycles=5)

    assert result.completed_cycles == 3
    assert measures == [1.0]
    assert _status(root, 1) == "done"
    assert _status(root, 2) == "done"
    assert _status(root, 3) == "done"
    assert result.empty_queue is True


def test_promotion_continues_without_an_extra_cycle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "repo"
    _loop_repo(root)
    _seed(root, [_task(1, status="deferred", attempt=1)], _objective())
    measures: list[float] = []
    _install_faked_advance(monkeypatch, measures)

    result = _run_faked(root, cycles=1)

    assert result.completed_cycles == 1
    assert result.outcomes[0].task_id == 1
    assert _status(root, 1) == "done"
    assert measures == [1.0]


def test_phase_hold_and_cloud_hold_do_not_measure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import json

    from cyclopsctl.cloud_executor import PreconditionFailure
    from cyclopsctl.loop import CloudCycleResult, CycleOutcome, run_cycles
    from cyclopsctl.session import CycleSession
    from tests.test_loop import _FakeAgent
    from cyclopsctl.phases.definitions import resolve_phases_json_path
    from cyclopsctl.phases.state import GateRuntimeState, PhaseTagState, resolve_phase_state_path, save_phase_state
    from cyclopsctl.tasks.store import save_tag_tasks

    measures: list[float] = []
    _install_faked_advance(monkeypatch, measures)

    phase_root = tmp_path / "phase"
    _loop_repo(phase_root)
    path = resolve_phases_json_path(phase_root)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                TAG: {
                    "phases": [
                        {"name": "orient", "gate": {"id": "G0", "replan": False, "human": False}},
                        {"name": "calibrate"},
                    ]
                }
            }
        ),
        encoding="utf-8",
    )
    save_phase_state(
        resolve_phase_state_path(phase_root),
        PhaseTagState(tag=TAG, gates={"G0": GateRuntimeState(state="waiting")}),
        merge=False,
    )
    _seed(
        phase_root,
        [_task(1, status="deferred", attempt=1)],
        _objective(),
    )
    # The seeded task has no phase; put it behind the gate by rewriting phase.
    save_tag_tasks(
        phase_root / ".cyclopsctl" / "tasks" / "tasks.json",
        [{**_task(1, status="deferred", attempt=1), "phase": "calibrate"}],
        tag=TAG,
        merge=False,
    )

    phase_result = _run_faked(phase_root, cycles=2)

    assert phase_result.completed_cycles == 0
    assert phase_result.phase_stop_exit == 3
    assert measures == []

    cloud_root = tmp_path / "cloud"
    _loop_repo(cloud_root)
    save_tag_tasks(
        cloud_root / ".cyclopsctl" / "tasks" / "tasks.json",
        [
            {
                "id": 1,
                "title": "Cloud",
                "status": "pending",
                "dependencies": [],
                "priority": "medium",
                "executor": "cloud",
                "executorReason": "runs remotely",
            }
        ],
        tag=TAG,
        merge=False,
    )
    save_objective(resolve_objectives_path(cloud_root), TAG, _objective())

    def _hold(ctx, task):
        return CloudCycleResult(
            outcome=PreconditionFailure(reason="needs the repository", advice="push"),
            cycle=CycleOutcome(
                cycle_number=ctx.cycle_number,
                task_id=task.numeric_id,
                task_title=task.title,
                model_id="cloud",
                agent_id="",
                impl_run_id="",
                update_run_id="",
                verification_result="PreconditionFailure",
                duration_seconds=0.0,
            ),
        )

    monkeypatch.setattr("cyclopsctl.loop.run_cloud_cycle", _hold)
    cloud_result = run_cycles(
        _loop_config(cloud_root, cycles=2),
        router=_loop_router(),
        session_factory=lambda **kwargs: CycleSession(
            project_root=cloud_root,
            model=kwargs["model"],
            create_agent=lambda **_kw: _FakeAgent(),
        ),
    )

    assert cloud_result.phase_stop_exit == 6
    assert cloud_result.completed_cycles == 0
    assert cloud_result.completed_tasks == 0
    assert measures == []


def test_stopped_objective_does_not_promote_through_run_cycles(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A stopped objective leaves deferred attempts deferred and does not measure."""
    from cyclopsctl.loop import run_cycles
    from cyclopsctl.session import CycleSession
    from tests.test_loop import _FakeAgent

    root = tmp_path / "repo"
    _loop_repo(root)
    _seed(
        root,
        [_task(1, status="deferred", attempt=1)],
        _objective(status="stopped", reason="operator"),
    )
    measures: list[str] = []
    agents: list[_FakeAgent] = []

    def _measure(*_args, **_kwargs):
        measures.append("measure")
        return _fail_run(0)

    monkeypatch.setattr("cyclopsctl.iteration.run_iteration_measure", _measure)

    def session_factory(**kwargs) -> CycleSession:
        def _make_agent(**_kw) -> _FakeAgent:
            agent = _FakeAgent()
            agents.append(agent)
            return agent

        return CycleSession(
            project_root=root,
            model=kwargs["model"],
            create_agent=_make_agent,
        )

    result = run_cycles(
        _loop_config(root, cycles=2),
        router=_loop_router(),
        session_factory=session_factory,
    )

    assert result.completed_cycles == 0
    assert result.empty_queue is True
    assert result.phase_stop_exit is None
    assert measures == []
    assert agents == []
    assert _status(root, 1) == "deferred"
    stored = load_objective(resolve_objectives_path(root), TAG)
    assert stored is not None
    assert stored.status == "stopped"
    assert stored.reason == "operator"
    handover = (root / "current-handover-prompt.md").read_text(encoding="utf-8")
    assert "# Task ID: 0" not in handover


def test_finished_iteration_writes_task_id_zero(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from cyclopsctl.iteration import advance_iteration as real_advance

    root = tmp_path / "repo"
    _loop_repo(root)
    _seed(root, [_task(1, status="done")], _objective(max_attempts=1))

    def _advance(project_root: Path, **kwargs):
        def _measure(*_args, **_kwargs) -> IterationMeasureRun:
            return _score_run(0, 2.5)

        kwargs["measure"] = _measure
        kwargs["plan"] = lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("planned"))
        kwargs["restore"] = lambda *_a, **_k: False
        kwargs["commit_tree"] = lambda *_a, **_k: "abc"
        kwargs["diffstat"] = lambda *_a, **_k: ""
        kwargs["clock"] = _clock_at("2026-06-01T00:00:00+00:00")
        return real_advance(project_root, **kwargs)

    monkeypatch.setattr("cyclopsctl.iteration.advance_iteration", _advance)

    result = _run_faked(root, cycles=1)

    handover = (root / "current-handover-prompt.md").read_text(encoding="utf-8")
    assert result.completed_cycles == 0
    assert result.empty_queue is True
    assert result.phase_stop_exit is None
    assert "# Task ID: 0" in handover
    assert "Status: done" in handover
    assert "Reason: attempts" in handover
    assert "Winning score: 2.5" in handover


def test_scaffold_cycle_runs_verify_and_update(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import cyclopsctl.loop as loop_mod

    from cyclopsctl.session import CycleSession
    from tests.test_loop import _FakeAgent

    root = tmp_path / "repo"
    _loop_repo(root)
    _seed(root, [_task(1, status="pending"), _task(2, status="pending")], None)

    calls = {"verify": 0, "update": 0}

    def _spy_verify(*_args, **_kwargs):
        calls["verify"] += 1
        return None

    monkeypatch.setattr(loop_mod, "_run_orchestrator_verification", _spy_verify)
    monkeypatch.setattr(loop_mod, "_run_advance_iteration", lambda *a, **k: "idle")

    def session_factory(**kwargs) -> CycleSession:
        class _Session(CycleSession):
            def run_update(self, prompt: str):
                calls["update"] += 1
                return super().run_update(prompt)

        return _Session(
            project_root=root,
            model=kwargs["model"],
            create_agent=lambda **_kw: _FakeAgent(),
        )

    from cyclopsctl.loop import run_cycles

    result = run_cycles(
        _loop_config(root, cycles=1),
        router=_loop_router(),
        session_factory=session_factory,
    )

    assert result.completed_cycles == 1
    assert calls == {"verify": 1, "update": 1}


def test_attempt_cycle_skips_verify_update_and_per_task_commit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import subprocess

    import cyclopsctl.loop as loop_mod

    from cyclopsctl.session import CycleSession
    from cyclopsctl.task_commit import commit_baseline_path
    from tests.test_loop import _FakeAgent

    def _git_init(repo: Path) -> None:
        subprocess.run(["git", "init", "-b", "master"], cwd=repo, check=True, capture_output=True)
        subprocess.run(
            ["git", "config", "user.email", "dev@example.com"],
            cwd=repo,
            check=True,
            capture_output=True,
        )
        subprocess.run(
            ["git", "config", "user.name", "Dev"],
            cwd=repo,
            check=True,
            capture_output=True,
        )

    root = tmp_path / "repo"
    _loop_repo(root)
    _git_init(root)
    subprocess.run(
        ["git", "config", "commit.gpgsign", "false"],
        cwd=root,
        check=True,
        capture_output=True,
    )
    tasks = [
        {**_task(1, status="pending", attempt=1), "paths": ["src/iter.py"]},
        _task(2, status="pending"),
    ]
    _seed(root, tasks, _objective())
    subprocess.run(["git", "add", "--", "."], cwd=root, check=True, capture_output=True)
    subprocess.run(
        ["git", "commit", "-m", "init"],
        cwd=root,
        check=True,
        capture_output=True,
    )

    calls = {"verify": 0, "update": 0}

    def _spy_verify(*_args, **_kwargs):
        calls["verify"] += 1
        return None

    monkeypatch.setattr(loop_mod, "_run_orchestrator_verification", _spy_verify)
    monkeypatch.setattr(loop_mod, "_run_advance_iteration", lambda *a, **k: "idle")

    class _WritingAgent(_FakeAgent):
        def send(self, prompt: str):
            run = super().send(prompt)
            if len(self.sent) == 1:
                (root / "src").mkdir(exist_ok=True)
                (root / "src" / "iter.py").write_text("attempt\n", encoding="utf-8")
            return run

    agents: list[_WritingAgent] = []

    def session_factory(**kwargs) -> CycleSession:
        class _Session(CycleSession):
            def run_update(self, prompt: str):
                calls["update"] += 1
                return super().run_update(prompt)

        def _make_agent(**_kw) -> _WritingAgent:
            agent = _WritingAgent()
            agents.append(agent)
            return agent

        return _Session(
            project_root=root,
            model=kwargs["model"],
            create_agent=_make_agent,
        )

    from cyclopsctl.config import build_run_config
    from cyclopsctl.loop import run_cycles

    cfg = build_run_config(
        {
            "cycles": 1,
            "project_root": root,
            "first_prompt": root / "prompts" / "first.md",
            "current_handover": root / "current-handover-prompt.md",
            "update_handover": root / "update-handover-prompt.md",
            "task_source": "sequential",
            "tag": TAG,
            "verification_run_by": "off",
            "commit_per_task": True,
            "plain": True,
        }
    )

    result = run_cycles(
        cfg,
        router=_loop_router(),
        session_factory=session_factory,
    )

    assert result.completed_cycles == 1
    assert calls == {"verify": 0, "update": 0}
    assert _status(root, 1) == "done"
    assert len(agents) == 1
    assert len(agents[0].sent) == 1
    impl_prompt = agents[0].sent[0]
    assert "## Iteration" in impl_prompt
    assert "Measure command: `python score.py`" in impl_prompt
    assert "Attempt: 1" in impl_prompt
    assert "Do not commit" in impl_prompt
    assert not commit_baseline_path(root, TAG, 1).exists()
    head = subprocess.run(
        ["git", "log", "-1", "--format=%B"],
        cwd=root,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    assert head == "init"


def test_scaffold_budget_matching_queue_measures_and_plans(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """10 scaffold tasks and --cycles 10 must measure and plan, not stop as a finished queue."""
    root = tmp_path / "repo"
    _loop_repo(root)
    _seed(
        root,
        [_task(task_id, status="pending") for task_id in range(1, 11)],
        _objective(status="pending"),
    )
    measures: list[float] = []
    _install_faked_advance(monkeypatch, measures)

    result = _run_faked(root, cycles=10)

    assert result.completed_cycles == 10
    assert measures == [1.0]
    assert result.empty_queue is True
    stored = load_objective(resolve_objectives_path(root), TAG)
    assert stored is not None
    assert stored.status == "running"
    assert len(stored.measurements) == 1
    assert all(_status(root, task_id) == "done" for task_id in range(1, 11))


def test_partial_scaffold_budget_does_not_measure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "repo"
    _loop_repo(root)
    _seed(
        root,
        [_task(1, status="pending"), _task(2, status="pending")],
        _objective(status="pending"),
    )
    measures: list[float] = []
    _install_faked_advance(monkeypatch, measures)

    result = _run_faked(root, cycles=1)

    assert result.completed_cycles == 1
    assert measures == []
    assert result.empty_queue is False
    assert _status(root, 1) == "done"
    assert _status(root, 2) == "pending"


def test_attempt_after_scaffold_budget_is_implemented(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from cyclopsctl.tasks.store import save_tag_tasks

    root = tmp_path / "repo"
    _loop_repo(root)
    _seed(root, [_task(1, status="pending")], _objective(status="pending"))

    def _advance(project_root: Path, **_kwargs: object) -> str:
        tasks = load_tag_tasks(resolve_tasks_json_path(project_root), TAG)
        if not any(task.get("id") == 2 for task in tasks):
            tasks.append(_task(2, status="pending", attempt=1))
            save_tag_tasks(resolve_tasks_json_path(project_root), tasks, tag=TAG)
            return "promoted"
        return "idle"

    monkeypatch.setattr("cyclopsctl.iteration.advance_iteration", _advance)

    result = _run_faked(root, cycles=1)

    assert result.completed_cycles == 2
    assert _status(root, 1) == "done"
    assert _status(root, 2) == "done"


def test_missing_objective_after_scaffold_raises(tmp_path: Path) -> None:
    from cyclopsctl.config import ConfigError
    from cyclopsctl.prd_capabilities import CapabilityChoice, save_capability_choice

    root = tmp_path / "repo"
    _loop_repo(root)
    _seed(root, [_task(1, status="done")], None)
    save_capability_choice(
        root,
        TAG,
        CapabilityChoice(
            allow_phases=False,
            mark_cloud=False,
            prd_sha256="abc",
            allow_iteration=True,
        ),
    )

    with pytest.raises(ConfigError, match="no objective"):
        _run_faked(root, cycles=1)


def _runner_from_results(results: list):
    queue = list(results)

    def _run(command: str, *, project_root: Path, log_path: Path, timeout_seconds: float, stop_requested=None):
        assert queue, f"unexpected command invocation: {command}"
        return queue.pop(0)

    return _run


def _ver_result(
    *,
    exit_code: int = 0,
    output_tail: str = "",
    timed_out: bool = False,
    interrupted: bool = False,
    command: str = "python score.py",
):
    from cyclopsctl.verification import VerificationResult

    return VerificationResult(
        command=command,
        exit_code=exit_code,
        duration_seconds=0.1,
        output_tail=output_tail,
        log_path=Path("iteration-measure.log"),
        timed_out=timed_out,
        interrupted=interrupted,
    )


def test_confirmed_median_below_min_delta_does_not_update_best_or_commit(tmp_path: Path) -> None:
    from cyclopsctl.iteration_measure import run_iteration_measure
    from cyclopsctl.iteration_objectives import BestRecord, Measurement

    prior_best = BestRecord(n=0, score=10.0, tree="best000", at="2026-06-01T00:00:00+00:00")
    prior_measurement = Measurement(
        n=0,
        ok=True,
        at="2026-06-01T00:00:00+00:00",
        score=10.0,
        tree="best000",
    )
    objective = _objective(
        confirm_runs=3,
        min_delta=0.5,
        deadline=None,
        best=prior_best,
        measurements=[prior_measurement],
    )
    _seed(tmp_path, [_task(1, status="done")], objective)

    # First run beats 10.0 + 0.5 (11.0), but confirmation runs pull median to 10.3 (< 10.5).
    runner = _runner_from_results(
        [
            _ver_result(output_tail='{"score": 11.0, "cost": 1.0}'),
            _ver_result(output_tail='{"score": 10.3, "cost": 1.0}'),
            _ver_result(output_tail='{"score": 10.1, "cost": 1.0}'),
        ]
    )
    commits: list[str] = []
    restored: list[tuple[str | None, bool]] = []

    result = advance_iteration(
        tmp_path,
        tag=TAG,
        config=IterationConfig(),
        clock=_clock_at("2026-06-01T01:00:00+00:00"),
        measure=lambda obj, **kw: run_iteration_measure(obj, runner=runner, **kw),
        commit_tree=lambda root, *, tag, measurement, preserve_paths=(): commits.append(tag) or "newtree",
        diffstat=lambda *a, **k: "",
        restore=lambda root, *, tree, became_best, preserve_paths=(): restored.append((tree, became_best)) or True,
        plan=_barren_plan,
    )

    assert result == "idle"
    assert commits == []
    assert restored == [("best000", False)]
    stored = load_objective(resolve_objectives_path(tmp_path), TAG)
    assert stored is not None
    assert stored.best == prior_best
    assert len(stored.measurements) == 2
    assert stored.measurements[1].ok is True
    assert stored.measurements[1].score == 10.3
    assert stored.measurements[1].samples == [11.0, 10.3, 10.1]
    assert stored.measurements[1].cost == 3.0


def test_confirmed_median_above_min_delta_commits_after_confirmation(tmp_path: Path) -> None:
    from cyclopsctl.iteration_measure import run_iteration_measure
    from cyclopsctl.iteration_objectives import BestRecord, Measurement

    prior_best = BestRecord(n=0, score=10.0, tree="best000", at="2026-06-01T00:00:00+00:00")
    prior_measurement = Measurement(
        n=0,
        ok=True,
        at="2026-06-01T00:00:00+00:00",
        score=10.0,
        tree="best000",
    )
    objective = _objective(
        confirm_runs=3,
        min_delta=0.5,
        deadline=None,
        best=prior_best,
        measurements=[prior_measurement],
    )
    _seed(tmp_path, [_task(1, status="done")], objective)

    events: list[str] = []
    results = [
        _ver_result(output_tail='{"score": 11.0, "cost": 1.0}'),
        _ver_result(output_tail='{"score": 10.8, "cost": 1.0}'),
        _ver_result(output_tail='{"score": 10.6, "cost": 1.0}'),
    ]

    def _runner(command: str, *, project_root: Path, log_path: Path, timeout_seconds: float, stop_requested=None):
        events.append(f"run:{log_path.name}")
        return results.pop(0)

    def _commit(root: Path, *, tag: str, measurement: Measurement, preserve_paths: object = ()) -> str:
        events.append("commit")
        return "best001"

    result = advance_iteration(
        tmp_path,
        tag=TAG,
        config=IterationConfig(),
        clock=_clock_at("2026-06-01T01:00:00+00:00"),
        measure=lambda obj, **kw: run_iteration_measure(obj, runner=_runner, **kw),
        commit_tree=_commit,
        diffstat=lambda *a, **k: "",
        restore=lambda root, *, tree, became_best, preserve_paths=(): events.append(f"restore:{became_best}") or False,
        plan=_barren_plan,
    )

    assert result == "idle"
    assert events == [
        "run:iteration-measure-1.log",
        "run:iteration-measure-1-confirm-1.log",
        "run:iteration-measure-1-confirm-2.log",
        "commit",
        "restore:True",
    ]
    stored = load_objective(resolve_objectives_path(tmp_path), TAG)
    assert stored is not None
    assert stored.best is not None
    assert stored.best.n == 1
    assert stored.best.score == 10.8
    assert stored.best.tree == "best001"


def test_confirmation_failure_leaves_best_unchanged_and_restores(tmp_path: Path) -> None:
    from cyclopsctl.iteration_measure import run_iteration_measure
    from cyclopsctl.iteration_objectives import BestRecord, Measurement

    prior_best = BestRecord(n=0, score=10.0, tree="best000", at="2026-06-01T00:00:00+00:00")
    prior_measurement = Measurement(
        n=0,
        ok=True,
        at="2026-06-01T00:00:00+00:00",
        score=10.0,
        tree="best000",
    )
    objective = _objective(
        confirm_runs=3,
        min_delta=0.5,
        deadline=None,
        best=prior_best,
        measurements=[prior_measurement],
    )
    _seed(tmp_path, [_task(1, status="done")], objective)

    runner = _runner_from_results(
        [
            _ver_result(output_tail='{"score": 12.0, "cost": 1.5}'),
            _ver_result(exit_code=1, output_tail="boom"),
        ]
    )
    commits: list[str] = []
    restored: list[tuple[str | None, bool]] = []

    result = advance_iteration(
        tmp_path,
        tag=TAG,
        config=IterationConfig(),
        clock=_clock_at("2026-06-01T01:00:00+00:00"),
        measure=lambda obj, **kw: run_iteration_measure(obj, runner=runner, **kw),
        commit_tree=lambda root, *, tag, measurement, preserve_paths=(): commits.append(tag) or "badtree",
        diffstat=lambda *a, **k: "",
        restore=lambda root, *, tree, became_best, preserve_paths=(): restored.append((tree, became_best)) or True,
        plan=_barren_plan,
    )

    assert result == "idle"
    assert commits == []
    assert restored == [("best000", False)]
    stored = load_objective(resolve_objectives_path(tmp_path), TAG)
    assert stored is not None
    assert stored.best == prior_best
    assert len(stored.measurements) == 2
    assert stored.measurements[1].ok is False
    assert stored.measurements[1].error == "confirm failed: exit 1"
    assert stored.measurements[1].cost == 1.5


def test_confirmation_interrupt_raises_without_measurement_or_restore(tmp_path: Path) -> None:
    from cyclopsctl.iteration_measure import run_iteration_measure
    from cyclopsctl.iteration_objectives import BestRecord, Measurement

    prior_best = BestRecord(n=0, score=10.0, tree="best000", at="2026-06-01T00:00:00+00:00")
    prior_measurement = Measurement(
        n=0,
        ok=True,
        at="2026-06-01T00:00:00+00:00",
        score=10.0,
        tree="best000",
    )
    objective = _objective(
        confirm_runs=3,
        min_delta=0.5,
        deadline=None,
        best=prior_best,
        measurements=[prior_measurement],
    )
    _seed(tmp_path, [_task(1, status="done")], objective)

    runner = _runner_from_results(
        [
            _ver_result(output_tail='{"score": 12.0, "cost": 1.5}'),
            _ver_result(exit_code=130, interrupted=True),
        ]
    )
    events: list[str] = []

    with pytest.raises(RunInterruptedError):
        advance_iteration(
            tmp_path,
            tag=TAG,
            config=IterationConfig(),
            clock=_clock_at("2026-06-01T01:00:00+00:00"),
            measure=lambda obj, **kw: run_iteration_measure(obj, runner=runner, **kw),
            commit_tree=lambda *a, **k: events.append("commit") or "badtree",
            restore=lambda *a, **k: events.append("restore") or False,
            plan=lambda *a, **k: events.append("plan") or _barren_plan(),
        )

    assert events == []
    stored = load_objective(resolve_objectives_path(tmp_path), TAG)
    assert stored is not None
    assert stored.best == prior_best
    assert len(stored.measurements) == 1


def test_budget_stop_finishes_when_cumulative_cost_reaches_max_cost(tmp_path: Path) -> None:
    from cyclopsctl.iteration_measure import run_iteration_measure
    from cyclopsctl.iteration_objectives import BestRecord, Measurement

    prior_best = BestRecord(n=0, score=10.0, tree="best000", at="2026-06-01T00:00:00+00:00")
    prior_measurement = Measurement(
        n=0,
        ok=True,
        at="2026-06-01T00:00:00+00:00",
        score=10.0,
        tree="best000",
        cost=4.0,
    )
    objective = _objective(
        max_attempts=10,
        max_cost=6.0,
        deadline=None,
        best=prior_best,
        measurements=[prior_measurement],
    )
    _seed(tmp_path, [_task(1, status="done")], objective)

    runner = _runner_from_results(
        [
            _ver_result(output_tail='{"score": 9.5, "cost": 2.0}'),
        ]
    )
    planned = {"called": False}
    restored: list[tuple[str | None, bool]] = []

    result = advance_iteration(
        tmp_path,
        tag=TAG,
        config=IterationConfig(),
        clock=_clock_at("2026-06-01T01:00:00+00:00"),
        measure=lambda obj, **kw: run_iteration_measure(obj, runner=runner, **kw),
        commit_tree=lambda *a, **k: (_ for _ in ()).throw(AssertionError("should not commit")),
        restore=lambda root, *, tree, became_best, preserve_paths=(): restored.append((tree, became_best)) or True,
        plan=lambda *a, **k: planned.__setitem__("called", True) or _barren_plan(),
    )

    assert result == "finished"
    assert planned["called"] is False
    assert restored == [("best000", False)]
    stored = load_objective(resolve_objectives_path(tmp_path), TAG)
    assert stored is not None
    assert stored.status == "done"
    assert stored.reason == "budget"
    assert len(stored.measurements) == 2
    assert stored.measurements[1].cost == 2.0


def test_baseline_tree_captured_on_attempt_zero_without_protected_check(tmp_path: Path) -> None:
    snaps: list[list[str]] = []
    seen: list[dict] = []
    _seed(
        tmp_path,
        [_task(1, status="done")],
        _objective(deadline=None, preserve_paths=["experiments/**"], protected_paths=["src/**"]),
    )

    def _snap(root: Path, *, preserve_paths: list[str] = ()) -> str:
        snaps.append(list(preserve_paths))
        return "baselineabc"

    def _measure(obj, **kwargs):
        seen.append(kwargs)
        return _score_run(0, score=1.0)

    advance_iteration(
        tmp_path,
        tag=TAG,
        config=IterationConfig(),
        clock=_clock_at("2026-06-01T00:00:00+00:00"),
        measure=_measure,
        snapshot=_snap,
        diffstat=lambda *a, **k: "",
        restore=lambda *a, **k: False,
        plan=_barren_plan,
    )

    assert snaps == [["experiments/**"]]
    assert seen[0]["attempt_index"] == 0
    assert "protected_paths" not in seen[0]
    assert "reference_tree" not in seen[0]
    stored = load_objective(resolve_objectives_path(tmp_path), TAG)
    assert stored is not None
    assert stored.baseline_tree == "baselineabc"


def test_protected_path_breach_rejects_attempt_after_baseline(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from cyclopsctl.iteration_measure import run_iteration_measure
    from cyclopsctl.iteration_objectives import BestRecord, Measurement

    calls: list[str] = []

    def _violations(root, tree, paths):
        calls.append(f"{tree}:{list(paths)}")
        return ["src/secret.py"]

    monkeypatch.setattr("cyclopsctl.iteration_measure.verify_protected_paths", _violations)
    prior = Measurement(n=0, ok=True, at="2026-06-01T00:00:00+00:00", score=1.0, tree="best000")
    objective = _objective(
        deadline=None,
        protected_paths=["src/**"],
        best=BestRecord(n=0, score=1.0, tree="best000", at="2026-06-01T00:00:00+00:00"),
        measurements=[prior],
        baseline_tree="baselineabc",
    )
    _seed(tmp_path, [_task(1, status="done")], objective)

    def _runner(command: str, *, project_root: Path, log_path: Path, timeout_seconds: float, stop_requested=None):
        raise AssertionError("commands must not run after a protected-path breach")

    result = advance_iteration(
        tmp_path,
        tag=TAG,
        config=IterationConfig(),
        clock=_clock_at("2026-06-01T01:00:00+00:00"),
        measure=lambda obj, **kw: run_iteration_measure(obj, runner=_runner, **kw),
        diffstat=lambda *a, **k: "",
        restore=lambda *a, **k: False,
        plan=_barren_plan,
    )

    assert result == "idle"
    assert calls == ["best000:['src/**']"]
    stored = load_objective(resolve_objectives_path(tmp_path), TAG)
    assert stored is not None
    assert stored.measurements[-1].ok is False
    assert stored.measurements[-1].error is not None
    assert stored.measurements[-1].error.startswith("protected path modified:")


def test_preserve_paths_passed_through_revert(tmp_path: Path) -> None:
    from cyclopsctl.iteration_objectives import BestRecord, Measurement

    preserved: list[list[str]] = []
    prior = Measurement(n=0, ok=True, at="2026-06-01T00:00:00+00:00", score=5.0, tree="best000")
    objective = _objective(
        deadline=None,
        preserve_paths=["experiments/**"],
        best=BestRecord(n=0, score=5.0, tree="best000", at="2026-06-01T00:00:00+00:00"),
        measurements=[prior],
    )
    _seed(tmp_path, [_task(1, status="done")], objective)

    def _restore(root, *, tree, became_best, preserve_paths=()):
        preserved.append(list(preserve_paths))
        return True

    result = advance_iteration(
        tmp_path,
        tag=TAG,
        config=IterationConfig(),
        clock=_clock_at("2026-06-01T01:00:00+00:00"),
        measure=lambda *a, **k: _score_run(1, score=1.0),
        diffstat=lambda *a, **k: "",
        restore=_restore,
        plan=_barren_plan,
    )

    assert result == "idle"
    assert preserved == [["experiments/**"]]
    stored = load_objective(resolve_objectives_path(tmp_path), TAG)
    assert stored is not None
    assert stored.best is not None
    assert stored.best.tree == "best000"


def test_invalid_score_skips_confirmation_and_restores(tmp_path: Path) -> None:
    from cyclopsctl.iteration_measure import run_iteration_measure
    from cyclopsctl.iteration_objectives import BestRecord, Measurement

    commands: list[str] = []
    restored: list[tuple[str | None, bool]] = []
    commits: list[str] = []
    prior = Measurement(n=0, ok=True, at="2026-06-01T00:00:00+00:00", score=1.0, tree="best000")
    objective = _objective(
        deadline=None,
        confirm_runs=3,
        best=BestRecord(n=0, score=1.0, tree="best000", at="2026-06-01T00:00:00+00:00"),
        measurements=[prior],
    )
    _seed(tmp_path, [_task(1, status="done")], objective)

    def _runner(command: str, *, project_root: Path, log_path: Path, timeout_seconds: float, stop_requested=None):
        commands.append(log_path.name)
        return _ver_result(output_tail='{"score": 99.0, "valid": false, "cost": 1.0}')

    result = advance_iteration(
        tmp_path,
        tag=TAG,
        config=IterationConfig(),
        clock=_clock_at("2026-06-01T01:00:00+00:00"),
        measure=lambda obj, **kw: run_iteration_measure(obj, runner=_runner, **kw),
        commit_tree=lambda *a, **k: commits.append("commit") or "nope",
        diffstat=lambda *a, **k: "",
        restore=lambda root, *, tree, became_best, preserve_paths=(): restored.append((tree, became_best)) or True,
        plan=_barren_plan,
    )

    assert result == "idle"
    assert commands == ["iteration-measure-1.log"]
    assert commits == []
    assert restored == [("best000", False)]
    stored = load_objective(resolve_objectives_path(tmp_path), TAG)
    assert stored is not None
    assert stored.best is not None
    assert stored.best.n == 0
    assert stored.best.score == 1.0
    assert stored.measurements[-1].ok is True
    assert stored.measurements[-1].valid is False


def test_hypothesis_and_strategy_attach_to_saved_measurement(tmp_path: Path) -> None:
    from types import SimpleNamespace

    _seed(tmp_path, [_task(1, status="done")], _objective(deadline=None))

    def _plan(*_a, **_k):
        return SimpleNamespace(
            outcome="barren",
            barren_plans=1,
            added_ids=(),
            reason="empty",
            summary="try a new weighting",
            attempt=1,
            hypothesis="Replace the Euclidean weight.",
            strategy="explore",
        )

    advance_iteration(
        tmp_path,
        tag=TAG,
        config=IterationConfig(),
        clock=_clock_at("2026-06-01T00:00:00+00:00"),
        measure=lambda *a, **k: _score_run(0, score=1.0),
        snapshot=lambda *a, **k: "baselineabc",
        diffstat=lambda *a, **k: "",
        restore=lambda *a, **k: False,
        commit_tree=lambda *a, **k: "best000",
        plan=_plan,
    )

    advance_iteration(
        tmp_path,
        tag=TAG,
        config=IterationConfig(),
        clock=_clock_at("2026-06-01T01:00:00+00:00"),
        measure=lambda *a, **k: _score_run(1, score=0.5),
        diffstat=lambda *a, **k: "",
        restore=lambda *a, **k: False,
        plan=_barren_plan,
    )

    stored = load_objective(resolve_objectives_path(tmp_path), TAG)
    assert stored is not None
    assert stored.measurements[0].hypothesis is None
    assert stored.measurements[1].hypothesis == "Replace the Euclidean weight."
    assert stored.measurements[1].strategy == "explore"


def test_baseline_timeout_calibration_persists_and_lets_subsequent_attempt_succeed(
    tmp_path: Path,
) -> None:
    import json

    from cyclopsctl.iteration_measure import run_iteration_measure
    from cyclopsctl.iteration_plan import load_iteration_ledger
    from cyclopsctl.verification import VerificationResult

    _seed(
        tmp_path,
        [_task(1, status="done")],
        _objective(
            check="python -m pytest harness/tests/test_harness.py",
            check_timeout_seconds=60,
            max_failures=3,
            protected_paths=["harness/**"],
        ),
    )

    seen_timeouts: list[tuple[str, float]] = []

    def fake_runner(command: str, **kwargs: object) -> VerificationResult:
        timeout = float(kwargs["timeout_seconds"])  # type: ignore[arg-type]
        seen_timeouts.append((command, timeout))
        if "pytest" in command and len(seen_timeouts) == 1:
            return VerificationResult(
                command=command,
                exit_code=None,
                duration_seconds=60.0,
                log_path=tmp_path / "m.log",
                output_tail="harness/tests/test_harness.py ...",
                timed_out=True,
            )
        if "pytest" in command:
            return VerificationResult(
                command=command,
                exit_code=0,
                duration_seconds=84.0,
                log_path=tmp_path / "m.log",
                output_tail="4 passed",
            )
        score = 50.0 if len([c for c, _ in seen_timeouts if "score" in c]) == 1 else 62.0
        return VerificationResult(
            command=command,
            exit_code=0,
            duration_seconds=10.0,
            log_path=tmp_path / "m.log",
            output_tail=json.dumps({"score": score}),
        )

    def real_measure(objective, **kwargs):
        return run_iteration_measure(objective, runner=fake_runner, **kwargs)

    res0 = advance_iteration(
        tmp_path,
        tag=TAG,
        config=IterationConfig(measure_timeout_seconds=600),
        clock=_clock_at("2026-06-01T00:00:00+00:00"),
        measure=real_measure,
        snapshot=lambda *a, **k: "base000",
        diffstat=lambda *a, **k: "",
        restore=lambda *a, **k: False,
        commit_tree=lambda *a, **k: "win000",
        plan=lambda *a, **k: IterationPlanRun(outcome="barren", barren_plans=1, reason="ok"),
    )
    assert res0 == "idle"
    stored0 = load_objective(resolve_objectives_path(tmp_path), TAG)
    assert stored0 is not None
    assert stored0.check_timeout_seconds == 126
    assert stored0.best is not None
    assert stored0.best.score == 50.0
    assert stored0.measurements[0].ok is True
    assert stored0.measurements[0].stage_durations == {"check": 84.0, "measure": 10.0}
    ledger0 = load_iteration_ledger(tmp_path, tag=TAG)
    assert any("checkTimeoutSeconds calibrated from 60s -> 126s" in n for e in ledger0 for n in e.get("notes", []))

    res1 = advance_iteration(
        tmp_path,
        tag=TAG,
        config=IterationConfig(measure_timeout_seconds=600),
        clock=_clock_at("2026-06-01T01:00:00+00:00"),
        measure=real_measure,
        diffstat=lambda *a, **k: "",
        restore=lambda *a, **k: False,
        commit_tree=lambda *a, **k: "win001",
        plan=lambda *a, **k: IterationPlanRun(outcome="barren", barren_plans=1, reason="ok"),
    )
    assert res1 == "idle"
    stored1 = load_objective(resolve_objectives_path(tmp_path), TAG)
    assert stored1 is not None
    assert stored1.best is not None
    assert stored1.best.score == 62.0
    # Attempt 1 used the calibrated 126s check timeout directly without re-probing.
    assert seen_timeouts[-2] == ("python -m pytest harness/tests/test_harness.py", 126.0)


def test_baseline_timeout_stops_without_burning_max_failures(tmp_path: Path) -> None:
    import json

    from cyclopsctl.iteration import resolve_iteration_log_path
    from cyclopsctl.iteration_measure import run_iteration_measure
    from cyclopsctl.verification import VerificationResult

    _seed(
        tmp_path,
        [_task(1, status="done")],
        _objective(
            check="python -m pytest harness/tests/test_harness.py",
            check_timeout_seconds=60,
            max_failures=3,
            protected_paths=["harness/**"],
        ),
    )

    def always_timeout(command: str, **kwargs: object) -> VerificationResult:
        timeout = float(kwargs["timeout_seconds"])  # type: ignore[arg-type]
        return VerificationResult(
            command=command,
            exit_code=None,
            duration_seconds=timeout,
            log_path=tmp_path / "m.log",
            output_tail="harness/tests/test_harness.py ...",
            timed_out=True,
        )

    plan_called = False

    def fail_if_planned(*_a, **_k):
        nonlocal plan_called
        plan_called = True
        raise AssertionError("planner must not be called on baseline_timeout")

    res = advance_iteration(
        tmp_path,
        tag=TAG,
        config=IterationConfig(measure_timeout_seconds=600),
        clock=_clock_at("2026-06-01T00:00:00+00:00"),
        measure=lambda objective, **kw: run_iteration_measure(
            objective, runner=always_timeout, **kw
        ),
        snapshot=lambda *a, **k: "base000",
        restore=lambda *a, **k: False,
        plan=fail_if_planned,
    )
    assert res == "finished"
    assert plan_called is False
    stored = load_objective(resolve_objectives_path(tmp_path), TAG)
    assert stored is not None
    assert stored.status == "stopped"
    assert stored.reason == "baseline_timeout"
    assert len(stored.measurements) == 1
    assert stored.measurements[0].failure_kind == "check_timeout"
    assert stored.measurements[0].timeout_seconds == 180.0

    log_lines = resolve_iteration_log_path(tmp_path).read_text(encoding="utf-8").splitlines()
    assert len(log_lines) == 1
    entry = json.loads(log_lines[0])
    assert entry["outcome"] == "baseline_timeout"
    assert entry["failure_kind"] == "check_timeout"
    assert entry["timeout_seconds"] == 180.0

    facts_path = tmp_path / ".cyclopsctl" / "memory" / "facts.jsonl"
    assert facts_path.is_file()
    facts_text = facts_path.read_text(encoding="utf-8")
    assert "baseline_timeout" in facts_text
    assert "harness/**" in facts_text



