"""Tests for two-tier cycle verification, periodic full runs, and tag-final gate."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from cyclopsctl import cycle_verification as cv
from cyclopsctl import loop as loop_mod
from cyclopsctl.config import build_run_config
from cyclopsctl.logging import CycleLogger
from cyclopsctl.runner import SendRunResult
from cyclopsctl.tasks import NextTaskResult
from cyclopsctl.tui import RichCycleLogger, RunDashboardState
from cyclopsctl.verification import VerificationConfig, VerificationFailedError, VerificationResult


def _setup_project(tmp_path: Path) -> Path:
    root = tmp_path / "proj"
    (root / "src" / "pkg").mkdir(parents=True)
    (root / "tests").mkdir(parents=True)
    (root / ".cyclopsctl" / "logs").mkdir(parents=True)
    (root / ".cyclopsctl" / "reports").mkdir(parents=True)
    (root / ".cyclopsctl" / "reports" / "complexity-report.json").write_text(
        '{"complexityAnalysis": []}', encoding="utf-8"
    )
    (root / "src" / "pkg" / "widget.py").write_text("VALUE = 1\n", encoding="utf-8")
    (root / "tests" / "test_widget.py").write_text("def test_ok(): assert True\n", encoding="utf-8")
    (root / "current-handover-prompt.md").write_text("# Task ID: 1\n", encoding="utf-8")
    (root / "update-handover-prompt.md").write_text("update\n", encoding="utf-8")
    (root / "ai-context.md").write_text("# Context\n", encoding="utf-8")
    return root


def _config(root: Path, **ver_overrides):
    base = build_run_config(
        {
            "cycles": 1,
            "project_root": root,
            "current_handover": root / "current-handover-prompt.md",
            "update_handover": root / "update-handover-prompt.md",
            "task_source": "handover",
            "verification_command": "python -m pytest",
        }
    )
    return replace(base, verification=replace(base.verification, **ver_overrides))


def _task(task_id: str = "1") -> NextTaskResult:
    return NextTaskResult(
        task_id=task_id,
        title="Widget task",
        status="in-progress",
        priority="high",
        complexity=5,
        tag="master",
    )


def _impl() -> SendRunResult:
    return SendRunResult(agent_id="agent-1", run_id="impl-1", status="finished")


class _CaptureLogger(CycleLogger):
    def __init__(self) -> None:
        super().__init__()
        self.events: list[dict] = []
        self.warnings: list[tuple[str, dict]] = []

    def _emit(self, message: str, *, payload: dict, **kwargs) -> None:
        self.events.append(payload)
        super()._emit(message, payload=payload, **kwargs)

    def log_warning(self, message: str, **context) -> None:
        self.warnings.append((message, context))
        super().log_warning(message, **context)


def _vresult(
    command: str,
    *,
    exit_code: int = 0,
    log_path: Path | None = None,
    output_tail: str = "",
) -> VerificationResult:
    return VerificationResult(
        command=command,
        exit_code=exit_code,
        duration_seconds=0.1,
        log_path=log_path,
        output_tail=output_tail,
    )


class _DummySession:
    def __init__(self) -> None:
        self.prompts: list[str] = []

    def run_verify_fix(self, prompt: str) -> SendRunResult:
        self.prompts.append(prompt)
        return SendRunResult(agent_id="agent-1", run_id="fix-1", status="finished")


def test_loop_reexports_cycle_verification_symbols():
    names = (
        "_OrchestratorVerificationCapture",
        "_collect_verify_fix_allowed_paths",
        "_describe_verify_fix_failure",
        "_escalate_new_verification_regression",
        "_failure_ids",
        "_paths_changed_between_porcelain",
        "_porcelain_status_index",
        "_resolve_verification_command",
        "_run_orchestrator_verification",
        "_run_tag_final_verification",
        "_split_baseline_failures",
        "_sync_known_baseline_failures",
        "_sync_prior_red_signature",
        "_verification_metrics_text",
        "_verify_fix_diff_text",
        "_verify_fix_keeps_tests",
    )
    for name in names:
        assert getattr(loop_mod, name) is getattr(cv, name)


def test_targeted_cycle_runs_targeted_command_and_emits_tier_labels(tmp_path: Path, monkeypatch):
    root = _setup_project(tmp_path)
    cfg = _config(root, mode="targeted", full_every_n_cycles=5)
    calls: list[dict] = []

    def _fake_run(command, *, project_root, log_path, **kwargs):
        calls.append({"command": command, "log_path": log_path})
        return _vresult(command, exit_code=0, log_path=log_path)

    monkeypatch.setattr(loop_mod, "run_verification_command", _fake_run)
    logger = _CaptureLogger()
    events = logger.events
    tier_state = {"completed_since_full": 0}

    result = loop_mod._run_orchestrator_verification(
        cfg,
        session=_DummySession(),
        task=_task(),
        cycle_number=1,
        impl=_impl(),
        log=logger,
        interrupt=None,
        state_tracker=None,
        verification_tier_state=tier_state,
        task_paths=("src/pkg/widget.py",),
        changed_paths=("src/pkg/widget.py",),
    )

    assert result is not None and result.passed
    assert len(calls) == 1
    assert "tests/test_widget.py" in calls[0]["command"]
    assert tier_state["completed_since_full"] == 1
    suite_starts = [e for e in events if e.get("event") == "suite_start"]
    suite_results = [e for e in events if e.get("event") == "suite_result"]
    assert suite_starts[0]["tier"] == "targeted"
    assert suite_starts[0]["target_count"] == 1
    assert suite_results[0]["tier"] == "targeted"
    assert suite_results[0]["target_count"] == 1


def test_targeted_cycle_updates_rich_tui_state(tmp_path: Path, monkeypatch):
    root = _setup_project(tmp_path)
    cfg = _config(root, mode="targeted", full_every_n_cycles=5)

    def _fake_run(command, *, project_root, log_path, **kwargs):
        return _vresult(command, exit_code=0, log_path=log_path)

    monkeypatch.setattr(loop_mod, "run_verification_command", _fake_run)
    state = RunDashboardState()
    logger = RichCycleLogger(state=state, _monotonic=lambda: 10.0)

    result = loop_mod._run_orchestrator_verification(
        cfg,
        session=_DummySession(),
        task=_task(),
        cycle_number=1,
        impl=_impl(),
        log=logger,
        interrupt=None,
        state_tracker=None,
        verification_tier_state={"completed_since_full": 0},
        task_paths=("src/pkg/widget.py",),
        changed_paths=("src/pkg/widget.py",),
    )

    assert result is not None and result.passed
    assert state.suite_tier == "targeted"
    assert state.suite_targeted_files == 1


def test_periodic_full_trigger_resets_completed_since_full(tmp_path: Path, monkeypatch):
    root = _setup_project(tmp_path)
    cfg = _config(root, mode="targeted", full_every_n_cycles=3)
    commands: list[str] = []

    def _fake_run(command, *, project_root, log_path, **kwargs):
        commands.append(command)
        return _vresult(command, exit_code=0, log_path=log_path)

    monkeypatch.setattr(loop_mod, "run_verification_command", _fake_run)
    tier_state = {"completed_since_full": 0}
    logger = CycleLogger()

    for cycle in (1, 2, 3):
        res = loop_mod._run_orchestrator_verification(
            cfg,
            session=_DummySession(),
            task=_task(str(cycle)),
            cycle_number=cycle,
            impl=_impl(),
            log=logger,
            interrupt=None,
            state_tracker=None,
            verification_tier_state=tier_state,
            task_paths=("src/pkg/widget.py",),
            changed_paths=("src/pkg/widget.py",),
        )
        assert res is not None and res.passed

    assert "tests/test_widget.py" in commands[0]
    assert "tests/test_widget.py" in commands[1]
    assert commands[2] == "python -m pytest"
    assert tier_state["completed_since_full"] == 0


def test_docs_only_change_skips_verification_and_increments_counter(tmp_path: Path, monkeypatch):
    root = _setup_project(tmp_path)
    cfg = _config(root, mode="targeted", full_every_n_cycles=5)
    called = False

    def _fake_run(*args, **kwargs):
        nonlocal called
        called = True
        raise AssertionError("should not run verification for docs-only change")

    monkeypatch.setattr(loop_mod, "run_verification_command", _fake_run)
    tier_state = {"completed_since_full": 0}
    res = loop_mod._run_orchestrator_verification(
        cfg,
        session=_DummySession(),
        task=_task(),
        cycle_number=1,
        impl=_impl(),
        log=CycleLogger(),
        interrupt=None,
        state_tracker=None,
        verification_tier_state=tier_state,
        task_paths=("docs/guide.md",),
        changed_paths=("docs/guide.md",),
    )

    assert res is None
    assert not called
    assert tier_state["completed_since_full"] == 1


def test_tag_final_gate_runs_full_suite_and_resets_counter(tmp_path: Path, monkeypatch):
    root = _setup_project(tmp_path)
    cfg = _config(root, mode="targeted", full_on_tag_complete=True)
    calls: list[dict] = []

    def _fake_run(command, *, project_root, log_path, **kwargs):
        calls.append({"command": command, "log_path": log_path})
        return _vresult(command, exit_code=0, log_path=log_path)

    monkeypatch.setattr(loop_mod, "run_verification_command", _fake_run)
    logger = _CaptureLogger()
    events = logger.events
    tier_state = {"completed_since_full": 2}

    res = loop_mod._run_tag_final_verification(
        cfg,
        tag="phase-1",
        cycle_number=3,
        verification_tier_state=tier_state,
        log=logger,
        interrupt=None,
    )

    assert res is not None and res.passed
    assert len(calls) == 1
    assert calls[0]["command"] == "python -m pytest"
    assert calls[0]["log_path"].name == "verify-tag-final-phase-1.log"
    assert tier_state["completed_since_full"] == 0
    suite_starts = [e for e in events if e.get("event") == "suite_start"]
    assert suite_starts[0]["run_kind"] == "tag_full"
    assert suite_starts[0]["tier"] == "full"


def test_tag_final_gate_skips_when_not_needed(tmp_path: Path, monkeypatch):
    root = _setup_project(tmp_path)
    called = False

    def _fake_run(*args, **kwargs):
        nonlocal called
        called = True
        raise AssertionError("should not run")

    monkeypatch.setattr(loop_mod, "run_verification_command", _fake_run)
    logger = CycleLogger()

    # completed_since_full == 0
    assert (
        loop_mod._run_tag_final_verification(
            _config(root, mode="targeted", full_on_tag_complete=True),
            tag="master",
            cycle_number=1,
            verification_tier_state={"completed_since_full": 0},
            log=logger,
            interrupt=None,
        )
        is None
    )
    # full_on_tag_complete == False
    assert (
        loop_mod._run_tag_final_verification(
            _config(root, mode="targeted", full_on_tag_complete=False),
            tag="master",
            cycle_number=1,
            verification_tier_state={"completed_since_full": 2},
            log=logger,
            interrupt=None,
        )
        is None
    )
    # mode == "full"
    assert (
        loop_mod._run_tag_final_verification(
            _config(root, mode="full", full_on_tag_complete=True),
            tag="master",
            cycle_number=1,
            verification_tier_state={"completed_since_full": 2},
            log=logger,
            interrupt=None,
        )
        is None
    )
    assert not called


def test_tag_final_gate_failure_stop_raises_verification_failed(tmp_path: Path, monkeypatch):
    root = _setup_project(tmp_path)
    cfg = _config(root, mode="targeted", full_on_tag_complete=True, on_failure="stop")

    def _fake_run(command, *, project_root, log_path, **kwargs):
        return _vresult(
            command,
            exit_code=1,
            log_path=log_path,
            output_tail="FAILED tests/test_widget.py::test_ok",
        )

    monkeypatch.setattr(loop_mod, "run_verification_command", _fake_run)

    with pytest.raises(VerificationFailedError) as exc_info:
        loop_mod._run_tag_final_verification(
            cfg,
            tag="master",
            cycle_number=2,
            verification_tier_state={"completed_since_full": 1},
            log=CycleLogger(),
            interrupt=None,
        )
    assert exc_info.value.log_path is not None
    assert exc_info.value.log_path.name == "verify-tag-final-master.log"


def test_tag_final_gate_failure_continue_records_fact_and_logs_failures(tmp_path: Path, monkeypatch):
    root = _setup_project(tmp_path)
    cfg = _config(root, mode="targeted", full_on_tag_complete=True, on_failure="continue")
    facts: list[tuple[int, str, tuple[str, ...]]] = []

    def _fake_run(command, *, project_root, log_path, **kwargs):
        return _vresult(
            command,
            exit_code=1,
            log_path=log_path,
            output_tail="FAILED tests/test_widget.py::test_ok",
        )

    def _fake_fact(_config, *, task_id, text, extra_tags=()):
        facts.append((task_id, text, tuple(extra_tags)))

    monkeypatch.setattr(loop_mod, "run_verification_command", _fake_run)
    monkeypatch.setattr(loop_mod, "_record_runtime_fact", _fake_fact)
    logger = _CaptureLogger()
    events = logger.events

    res = loop_mod._run_tag_final_verification(
        cfg,
        tag="master",
        cycle_number=2,
        verification_tier_state={"completed_since_full": 1},
        log=logger,
        interrupt=None,
    )

    assert res is not None and not res.passed
    assert len(facts) == 1
    assert "tag-final" in facts[0][2]
    assert "tests/test_widget.py::test_ok" in facts[0][1]
    assert any(
        "tests/test_widget.py::test_ok" in (ctx.get("failing_tests") or [])
        and str(ctx.get("log_path", "")).endswith("verify-tag-final-master.log")
        for _msg, ctx in logger.warnings
    )


def test_tag_final_gate_invokes_bounded_recovery_and_reruns(tmp_path: Path, monkeypatch):
    root = _setup_project(tmp_path)
    cfg = _config(root, mode="targeted", full_on_tag_complete=True, on_failure="stop")
    outcomes = iter(
        [
            _vresult(
                "python -m pytest",
                exit_code=1,
                output_tail="FAILED tests/test_widget.py::test_ok",
            ),
            _vresult("python -m pytest", exit_code=0),
        ]
    )
    recovery_calls: list[dict] = []

    def _fake_run(command, *, project_root, log_path, **kwargs):
        res = next(outcomes)
        return replace(res, log_path=log_path)

    def _fake_recovery(project_root, config, **kwargs):
        recovery_calls.append(kwargs)
        return SimpleNamespace(action="resolved", diagnosis="fixed flaky fixture")

    monkeypatch.setattr(loop_mod, "run_verification_command", _fake_run)
    recovery_state = loop_mod._RecoveryRun(
        config=cfg,
        guard=loop_mod.LoopGuard(3),
        incident_attempts={},
        run_recovery_attempts=0,
        api_key="test-key",
        run_recovery_fn=_fake_recovery,
        stop_requested=None,
        result=loop_mod.RunLoopResult(completed_cycles=0),
    )
    token = loop_mod._recovery_run.set(recovery_state)
    try:
        res = loop_mod._run_tag_final_verification(
            cfg,
            tag="master",
            cycle_number=2,
            verification_tier_state={"completed_since_full": 1},
            log=CycleLogger(),
            interrupt=None,
        )
    finally:
        loop_mod._recovery_run.reset(token)

    assert res is not None and res.passed
    assert len(recovery_calls) == 1
    assert recovery_calls[0]["kind"] == "tag_final_verification_failed"
    assert recovery_state.result.recovery_attempts == 1
