"""In-cycle baseline failures, verify-fix path allowance, and regression recovery."""

from __future__ import annotations

import json
import subprocess
from dataclasses import replace
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from cursor_sdk import ModelSelection

from cyclopsctl.config import MaintenanceConfig, build_run_config
from cyclopsctl.logging import CycleLogger
from cyclopsctl.loop import (
    RunLoopResult,
    _RecoveryRun,
    _commit_verified_local_task,
    _recovery_run,
    _run_orchestrator_verification,
)
from cyclopsctl.recovery import LoopGuard, RecoveryResult
from cyclopsctl.runner import SendRunResult
from cyclopsctl.task_commit import commit_baseline_path
from cyclopsctl.tasks.types import NextTaskResult
from cyclopsctl.verification import VerificationResult


class _Session:
    def __init__(self, on_fix=None) -> None:
        self.prompts: list[str] = []
        self.on_fix = on_fix

    def run_verify_fix(self, prompt: str) -> SendRunResult:
        self.prompts.append(prompt)
        if self.on_fix is not None:
            self.on_fix()
        return SendRunResult(agent_id="agent-1", run_id="fix-1", status="finished")


class _Runner:
    def __init__(self, specs: list[dict]) -> None:
        self.specs = list(specs)
        self.calls: list[dict] = []

    def __call__(self, command: str, *, project_root, log_path, timeout_seconds, **kwargs):
        spec = self.specs.pop(0) if len(self.specs) > 1 else self.specs[0]
        self.calls.append({"log_path": Path(log_path)})
        return VerificationResult(
            command=command,
            exit_code=spec.get("exit_code", 1),
            duration_seconds=0.1,
            log_path=Path(log_path),
            output_tail=spec.get("tail", ""),
            timed_out=False,
            interrupted=False,
            launch_error=None,
        )


def _tree(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    (root / "current-handover-prompt.md").write_text(
        "# Task ID: 13\n\n## Verification\n\n```bash\npython -m pytest\n```\n",
        encoding="utf-8",
    )
    (root / "update-handover-prompt.md").write_text("# Update\n", encoding="utf-8")
    report = root / ".cyclopsctl" / "reports" / "complexity-report.json"
    report.parent.mkdir(parents=True)
    report.write_text('{"complexityAnalysis": []}', encoding="utf-8")
    return root.resolve()


def _config(root: Path, **verification):
    cfg = build_run_config(
        {
            "cycles": 1,
            "project_root": root,
            "first_prompt": root / "first.md",
            "current_handover": root / "current-handover-prompt.md",
            "update_handover": root / "update-handover-prompt.md",
            "task_source": "handover",
            "verification_command": "python -m pytest",
        }
    )
    if verification:
        cfg = replace(cfg, verification=replace(cfg.verification, **verification))
    return cfg


def _task() -> NextTaskResult:
    return NextTaskResult(
        task_id="13",
        title="Regression wiring",
        status="in-progress",
        priority="high",
        complexity=6,
        tag="master",
    )


def _impl() -> SendRunResult:
    return SendRunResult(agent_id="agent-1", run_id="impl-1", status="finished")


def _git(root: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=root, check=True, capture_output=True)


def _init_repo(root: Path) -> None:
    _git(root, "init")
    _git(root, "config", "user.email", "test@example.com")
    _git(root, "config", "user.name", "Test")
    src = root / "src"
    src.mkdir()
    (src / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
    _git(root, "add", "src/app.py")
    _git(root, "commit", "-m", "init")
    baseline = commit_baseline_path(root, "master", 13)
    baseline.parent.mkdir(parents=True, exist_ok=True)
    baseline.write_text("", encoding="utf-8")


_OLD = "tests/test_old.py::test_legacy"
_NEW = "tests/test_app.py::test_one"


def _pytest_tail(*failed: str, passed: int, failed_count: int, skipped: int = 0) -> str:
    parts = []
    if failed_count:
        parts.append(f"{failed_count} failed")
    parts.append(f"{passed} passed")
    if skipped:
        parts.append(f"{skipped} skipped")
    lines = [f"collected {passed + failed_count + skipped} items", ", ".join(parts)]
    lines.extend(f"FAILED {item}" for item in failed)
    return "\n".join(lines)


def _run(
    root: Path,
    runner: _Runner,
    *,
    session: _Session | None = None,
    known: set[str] | None = None,
    allowed: list[str] | None = None,
    config=None,
    recovery_fn=None,
):
    cfg = config or _config(root, flake_retry=False)
    state = None
    token = None
    if recovery_fn is not None:
        state = _RecoveryRun(
            config=cfg,
            guard=LoopGuard(3),
            incident_attempts={},
            run_recovery_attempts=0,
            api_key="test-key",
            run_recovery_fn=recovery_fn,
            stop_requested=None,
            result=RunLoopResult(completed_cycles=0),
        )
        token = _recovery_run.set(state)
    try:
        result = _run_orchestrator_verification(
            cfg,
            session=session or _Session(),
            task=_task(),
            cycle_number=1,
            impl=_impl(),
            log=CycleLogger(),
            interrupt=None,
            state_tracker=None,
            known_baseline_failures=known,
            verify_fix_allowed_paths=allowed,
        )
    finally:
        if token is not None:
            _recovery_run.reset(token)
    return result, state


def test_preexisting_failures_skip_flake_and_verify_fix(tmp_path: Path, monkeypatch):
    root = _tree(tmp_path)
    tail = _pytest_tail(_OLD, passed=1, failed_count=1)
    runner = _Runner([{"exit_code": 1, "tail": tail}])
    monkeypatch.setattr("cyclopsctl.loop.run_verification_command", runner)
    known = {_OLD}
    session = _Session()
    result, _state = _run(root, runner, session=session, known=known)
    assert result is not None and not result.passed
    assert session.prompts == []
    assert len(runner.calls) == 1
    assert known == {_OLD}


def test_new_failures_are_named_in_the_fix_prompt(tmp_path: Path, monkeypatch):
    root = _tree(tmp_path)
    tail = _pytest_tail(_OLD, _NEW, passed=1, failed_count=2)
    runner = _Runner(
        [
            {"exit_code": 1, "tail": tail},
            {"exit_code": 1, "tail": tail},
        ]
    )
    monkeypatch.setattr("cyclopsctl.loop.run_verification_command", runner)
    session = _Session()
    _run(
        root,
        runner,
        session=session,
        known={_OLD},
        config=_config(root, flake_retry=False, escalate_new_regressions=False),
    )
    assert len(session.prompts) == 1
    assert "New failures introduced by this task" in session.prompts[0]
    assert _NEW in session.prompts[0]
    assert "Pre-existing baseline failures" in session.prompts[0]
    assert _OLD in session.prompts[0]


def test_verify_fix_test_edits_are_kept_for_commit(tmp_path: Path, monkeypatch):
    root = _tree(tmp_path)
    _init_repo(root)
    red = _pytest_tail(_NEW, passed=2, failed_count=1)
    green = _pytest_tail(passed=3, failed_count=0)

    def _edit() -> None:
        tests = root / "tests"
        tests.mkdir()
        (tests / "test_app.py").write_text("def test_one():\n    assert True\n", encoding="utf-8")

    runner = _Runner(
        [
            {"exit_code": 1, "tail": red},
            {"exit_code": 0, "tail": green},
        ]
    )
    monkeypatch.setattr("cyclopsctl.loop.run_verification_command", runner)
    monkeypatch.setattr("cyclopsctl.loop._task_paths_for_commit", lambda _c, _t: ["src/app.py"])
    monkeypatch.setattr("cyclopsctl.loop.git_author_ident_configured", lambda _root: True)
    staged: list[tuple[str, ...]] = []

    def _commit(project_root, plan):
        staged.append(plan.stage_paths)
        class _Done:
            returncode = 0
            stdout = ""
            stderr = ""
        return _Done()

    monkeypatch.setattr("cyclopsctl.loop.commit_staged_plan", _commit)
    allowed: list[str] = []
    session = _Session(on_fix=_edit)
    result, _state = _run(root, runner, session=session, allowed=allowed)
    assert result is not None and result.passed
    assert allowed == ["tests/test_app.py"]
    committed = _commit_verified_local_task(
        _config(root, flake_retry=False),
        task=_task(),
        verification_result=result,
        get_task_by_id_fn=lambda *args, **kwargs: None,
        log=CycleLogger(),
        cycle_number=1,
        extra_allowed_paths=allowed,
    )
    assert committed is True
    assert staged == [("tests/test_app.py",)]


def test_weakening_and_non_test_edits_are_not_exempted(tmp_path: Path, monkeypatch):
    root = _tree(tmp_path)
    _init_repo(root)
    red = _pytest_tail(_NEW, passed=2, failed_count=1)
    green = _pytest_tail(passed=3, failed_count=0)
    weakened = _pytest_tail(_NEW, passed=2, failed_count=0, skipped=1)

    def _weaken() -> None:
        tests = root / "tests"
        tests.mkdir(exist_ok=True)
        (tests / "test_app.py").write_text(
            "import pytest\n\n@pytest.mark.skip\ndef test_one():\n    assert True\n",
            encoding="utf-8",
        )
        (root / "src" / "other.py").write_text("VALUE = 2\n", encoding="utf-8")

    runner = _Runner(
        [
            {"exit_code": 1, "tail": red},
            {"exit_code": 1, "tail": weakened},
            {"exit_code": 0, "tail": green},
        ]
    )
    monkeypatch.setattr("cyclopsctl.loop.run_verification_command", runner)
    allowed: list[str] = []
    _run(
        root,
        runner,
        session=_Session(on_fix=_weaken),
        allowed=allowed,
        config=_config(root, flake_retry=False, max_fix_attempts=2, escalate_new_regressions=False),
    )
    assert "tests/test_app.py" not in allowed
    assert "src/other.py" not in allowed


def test_unresolved_new_regressions_escalate_and_rerun_when_resolved(
    tmp_path: Path, monkeypatch
):
    root = _tree(tmp_path)
    red = _pytest_tail(_NEW, passed=1, failed_count=1)
    green = _pytest_tail(passed=2, failed_count=0)
    runner = _Runner(
        [
            {"exit_code": 1, "tail": red},
            {"exit_code": 1, "tail": red},
            {"exit_code": 0, "tail": green},
        ]
    )
    monkeypatch.setattr("cyclopsctl.loop.run_verification_command", runner)
    seen: dict = {}

    def run_recovery_fn(_root, _config, **kwargs):
        seen.update(kwargs)
        return RecoveryResult(
            action="resolved",
            diagnosis="fixed the new regression",
            add_paths=(),
            target_task_id=13,
            incident_key=kwargs["incident_key"],
            agent_id="rec",
            run_id="rec-1",
        )

    result, state = _run(root, runner, recovery_fn=run_recovery_fn)
    assert result is not None and result.passed
    assert seen["kind"] == "new_verification_regression"
    assert seen["exit_code"] == 2
    assert seen["incident_key"] == "regression:13"
    assert seen["affected_task_ids"] == (13,)
    assert _NEW in seen["error_text"]
    assert len(runner.calls) == 3
    assert state is not None and state.result.recovery_attempts == 1


def test_halted_or_capped_recovery_falls_back_to_continue(tmp_path: Path, monkeypatch):
    root = _tree(tmp_path)
    red = _pytest_tail(_NEW, passed=1, failed_count=1)
    runner = _Runner([{"exit_code": 1, "tail": red}, {"exit_code": 1, "tail": red}])
    monkeypatch.setattr("cyclopsctl.loop.run_verification_command", runner)

    def run_recovery_fn(_root, _config, **kwargs):
        return RecoveryResult(
            action="halt",
            diagnosis="needs a human",
            add_paths=(),
            target_task_id=13,
            incident_key="regression:13",
            agent_id=None,
            run_id=None,
        )

    result, state = _run(root, runner, recovery_fn=run_recovery_fn)
    assert result is not None and not result.passed
    assert len(runner.calls) == 2
    assert state is not None and state.result.recovery_attempts == 0

    runner_capped = _Runner([{"exit_code": 1, "tail": red}, {"exit_code": 1, "tail": red}])
    monkeypatch.setattr("cyclopsctl.loop.run_verification_command", runner_capped)

    def capped(_root, _config, **kwargs):
        raise RuntimeError("recovery agent unavailable")

    result, _state = _run(root, runner_capped, recovery_fn=capped)
    assert result is not None and not result.passed
    assert len(runner_capped.calls) == 2


# --- Between-cycle run-health maintenance in ``_run_cycle_loop`` ---

from cyclopsctl.maintenance import (
    CycleVerificationSample,
    MaintenanceOutcome,
    VerificationMetrics,
    resolve_maintenance_log_path,
)
from cyclopsctl.loop import CycleOutcome, run_cycles
from cyclopsctl.models import COMPOSER_MODEL_ID, ModelCapabilities
from cyclopsctl.routing import ComplexityReport, ModelRouter
from cyclopsctl.session import CycleSession
from cyclopsctl.tasks.store import load_tag_tasks
from tests.conftest import scripted_next_task, seed_native_tasks

_PERSISTENT_SIG = "baseline-red-sig"
_BASELINE_FAIL = ("tests/test_broken.py::test_red",)


def _failed_metrics() -> VerificationMetrics:
    return VerificationMetrics(
        runner="pytest",
        total=5,
        passed=4,
        failed=1,
        skipped=0,
        filtered_out=0,
        failed_tests=_BASELINE_FAIL,
        failure_signature=_PERSISTENT_SIG,
    )


def _passed_metrics() -> VerificationMetrics:
    return VerificationMetrics(
        runner="pytest",
        total=5,
        passed=5,
        failed=0,
        skipped=0,
        filtered_out=0,
        failed_tests=(),
        failure_signature=None,
    )


def _health_sample(
    *,
    cycle_number: int,
    task_id: int,
    passed: bool,
    duration: float = 12.0,
) -> CycleVerificationSample:
    return CycleVerificationSample(
        cycle_number=cycle_number,
        task_id=task_id,
        passed=passed,
        timed_out=False,
        initial_duration_seconds=duration,
        suite_runs=1,
        flake_recovered=False,
        commit_skipped_red=not passed,
        metrics=_passed_metrics() if passed else _failed_metrics(),
        log_path=None,
    )


def _cycle_outcome(
    *,
    cycle_number: int,
    task_id: int,
    passed: bool,
    duration: float = 12.0,
) -> CycleOutcome:
    return CycleOutcome(
        cycle_number=cycle_number,
        task_id=task_id,
        task_title=f"Task {task_id}",
        model_id=COMPOSER_MODEL_ID,
        agent_id="agent-maint",
        impl_run_id=f"impl-{cycle_number}",
        update_run_id=f"upd-{cycle_number}",
        verification_result="passed",
        duration_seconds=0.5,
        health_sample=_health_sample(
            cycle_number=cycle_number,
            task_id=task_id,
            passed=passed,
            duration=duration,
        ),
    )


@pytest.fixture
def maintenance_loop_tree(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    (root / "prompts").mkdir()
    (root / ".cyclopsctl" / "reports").mkdir(parents=True)
    (root / "prompts" / "first.md").write_text("# First\n", encoding="utf-8")
    (root / "current-handover-prompt.md").write_text(
        "# Task ID: 1\n\n## Verification\n\n```bash\npython -m pytest\n```\n",
        encoding="utf-8",
    )
    (root / "update-handover-prompt.md").write_text("# Update\n", encoding="utf-8")
    (root / ".cyclopsctl" / "reports" / "complexity-report.json").write_text(
        '{"complexityAnalysis": [{"taskId": 1, "complexityScore": 5}, '
        '{"taskId": 2, "complexityScore": 5}, {"taskId": 3, "complexityScore": 5}]}',
        encoding="utf-8",
    )
    seed_native_tasks(root, task_ids=(1, 2, 3))
    return root.resolve()


def _maintenance_loop_config(root: Path, *, cycles: int = 3):
    cfg = build_run_config(
        {
            "cycles": cycles,
            "project_root": root,
            "first_prompt": root / "prompts" / "first.md",
            "current_handover": root / "current-handover-prompt.md",
            "update_handover": root / "update-handover-prompt.md",
            "task_source": "handover",
            "plain": True,
            "verification_run_by": "off",
        }
    )
    return replace(
        cfg,
        maintenance=MaintenanceConfig(
            enabled=True,
            persistent_red_threshold=2,
            cooldown_tasks=0,
        ),
    )


def _maintenance_router() -> ModelRouter:
    return ModelRouter(
        default_model=COMPOSER_MODEL_ID,
        complexity_report=ComplexityReport(scores={1: 5, 2: 5, 3: 5}),
        capabilities=ModelCapabilities(
            composer=ModelSelection(id=COMPOSER_MODEL_ID),
            composer_standard=ModelSelection(id=COMPOSER_MODEL_ID),
            opus_available=False,
            opus=None,
        ),
    )


def test_persistent_red_triggers_maintenance_without_consuming_task_budget(
    maintenance_loop_tree: Path,
) -> None:
    root = maintenance_loop_tree
    tasks_before = load_tag_tasks(root / ".cyclopsctl" / "tasks" / "tasks.json", "master")
    planned_outcomes = [
        _cycle_outcome(cycle_number=1, task_id=1, passed=False),
        _cycle_outcome(cycle_number=2, task_id=2, passed=False),
        _cycle_outcome(cycle_number=3, task_id=3, passed=True),
    ]
    maintenance_calls: list[dict] = []

    def run_maintenance_fn(project_root, config, **kwargs):
        maintenance_calls.append(kwargs)
        log_path = resolve_maintenance_log_path(project_root)
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_path.write_text(
            json.dumps(
                {
                    "status": "applied",
                    "anomaly_kind": kwargs["anomaly"].kind,
                    "trigger_key": kwargs["anomaly"].trigger_key,
                }
            )
            + "\n",
            encoding="utf-8",
        )
        return MaintenanceOutcome(
            status="applied",
            diagnosis="repaired persistent red baseline",
            anomaly_kind=kwargs["anomaly"].kind,
            trigger_key=kwargs["anomaly"].trigger_key,
            after_metrics=_passed_metrics(),
        )

    with patch(
        "cyclopsctl.loop._run_cycle_with_retry",
        side_effect=planned_outcomes,
    ):
        with patch(
            "cyclopsctl.loop._task_done_checker",
            return_value=lambda _task_id: True,
        ):
            result = run_cycles(
                _maintenance_loop_config(root, cycles=3),
                router=_maintenance_router(),
                session_factory=lambda **kwargs: CycleSession(
                    project_root=root,
                    model=kwargs["model"],
                    create_agent=lambda **_kw: object(),
                ),
                sleep_fn=lambda _s: None,
                get_next_task_fn=scripted_next_task(1, 2, 3, 3, 3, 3),
                run_maintenance_fn=run_maintenance_fn,
            )

    assert result.completed_tasks == 3
    assert result.maintenance_runs == 1
    assert len(maintenance_calls) == 1
    assert maintenance_calls[0]["anomaly"].kind == "persistent_red_suite"
    assert resolve_maintenance_log_path(root).is_file()
    tasks_after = load_tag_tasks(root / ".cyclopsctl" / "tasks" / "tasks.json", "master")
    assert {int(t["id"]) for t in tasks_after} == {int(t["id"]) for t in tasks_before}


def test_steady_slow_suites_never_trigger_maintenance(
    maintenance_loop_tree: Path,
) -> None:
    root = maintenance_loop_tree
    slow_outcomes = [
        _cycle_outcome(
            cycle_number=i,
            task_id=((i - 1) % 3) + 1,
            passed=True,
            duration=600.0,
        )
        for i in range(1, 11)
    ]
    maintenance_fn = MagicMock()

    with patch(
        "cyclopsctl.loop._run_cycle_with_retry",
        side_effect=slow_outcomes,
    ):
        with patch(
            "cyclopsctl.loop._task_done_checker",
            return_value=lambda _task_id: True,
        ):
            with patch(
                "cyclopsctl.loop._max_total_loop_attempts",
                return_value=20,
            ):
                result = run_cycles(
                    _maintenance_loop_config(root, cycles=3),
                    router=_maintenance_router(),
                    session_factory=lambda **kwargs: CycleSession(
                        project_root=root,
                        model=kwargs["model"],
                        create_agent=lambda **_kw: object(),
                    ),
                    sleep_fn=lambda _s: None,
                    get_next_task_fn=scripted_next_task(
                        1, 2, 3, 1, 2, 3, 1, 2, 3, 1
                    ),
                    run_maintenance_fn=maintenance_fn,
                )

    assert result.maintenance_runs == 0
    maintenance_fn.assert_not_called()


# --- Post-run banner maintenance_runs (cli.py) ---

from cyclopsctl.cli import format_post_run_completion_message


@pytest.mark.parametrize(
    ("reopen_attempts", "recovery_attempts", "maintenance_runs", "expected_suffix"),
    [
        (0, 0, 0, ""),
        (1, 2, 0, " (1 reopen(s), 2 recovery attempt(s))"),
        (0, 0, 2, " (0 reopen(s), 0 recovery attempt(s), 2 maintenance run(s))"),
        (1, 0, 3, " (1 reopen(s), 0 recovery attempt(s), 3 maintenance run(s))"),
    ],
)
def test_completion_banner_maintenance_runs_only_when_nonzero(
    tmp_path: Path,
    reopen_attempts: int,
    recovery_attempts: int,
    maintenance_runs: int,
    expected_suffix: str,
) -> None:
    result = RunLoopResult(
        completed_cycles=2,
        completed_tasks=2,
        reopen_attempts=reopen_attempts,
        recovery_attempts=recovery_attempts,
        maintenance_runs=maintenance_runs,
    )
    line = format_post_run_completion_message(result, tmp_path)
    assert line == f"Completed 2 task(s) at {tmp_path}.{expected_suffix}"
