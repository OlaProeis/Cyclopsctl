"""Tests for cycle recovery extraction, repeated path-breach escalation, and restart context."""

from __future__ import annotations

import argparse
import json
import logging
import subprocess
from dataclasses import replace
from pathlib import Path

import pytest

from cyclopsctl import cycle_commit, cycle_recovery, loop
from cyclopsctl.config import CyclopsctlConfig, GitConfig
from cyclopsctl.failure_recovery import recover_failed_run, restore_introduced_paths
from cyclopsctl.logging import CycleLogger
from cyclopsctl.task_commit import (
    PathBreachError,
    commit_baseline_path,
    write_commit_baseline,
)
from cyclopsctl.tasks.store import TaskStore
from cyclopsctl.tasks.types import NextTaskResult


def _init_git_repo(root: Path) -> None:
    subprocess.run(["git", "init"], cwd=root, check=True, capture_output=True)
    subprocess.run(
        ["git", "config", "user.name", "Test User"],
        cwd=root,
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "config", "user.email", "test@example.com"],
        cwd=root,
        check=True,
        capture_output=True,
    )


def _git_commit_all(root: Path, message: str) -> None:
    subprocess.run(["git", "add", "-A"], cwd=root, check=True, capture_output=True)
    subprocess.run(
        ["git", "commit", "-m", message],
        cwd=root,
        check=True,
        capture_output=True,
    )


def _make_config(root: Path) -> CyclopsctlConfig:
    return CyclopsctlConfig(
        project_root=root,
        cycles=1,
        first_prompt=root / "prompts" / "setup-ai-workflow.md",
        current_handover=root / "current-handover-prompt.md",
        update_handover=root / "update-handover-prompt.md",
        complexity_report=root / ".cyclopsctl" / "reports" / "complexity-report.json",
        ai_context=root / "ai-context.md",
        git=GitConfig(commit_per_task=True),
    )


def _seed_task(root: Path, task_id: int, paths: list[str]) -> NextTaskResult:
    store = TaskStore(root)
    store.save_tag_tasks(
        [
            {
                "id": task_id,
                "title": f"Task {task_id}",
                "description": "desc",
                "status": "in-progress",
                "priority": "high",
                "dependencies": [],
                "paths": paths,
            }
        ],
        tag="master",
    )
    return NextTaskResult(
        task_id=str(task_id),
        title=f"Task {task_id}",
        status="in-progress",
        priority="high",
        complexity=None,
        tag="master",
    )


def test_loop_reexports_cycle_commit_symbols() -> None:
    for name in (
        "REPEATED_RESTORE_THRESHOLD",
        "capture_run_start_porcelain",
        "reset_unrestored_paths",
        "_local_commit_baseline",
        "_task_paths_for_commit",
        "_effective_task_paths",
        "_plan_local_task_commit",
        "_revert_done_to_in_progress",
        "_done_dependency_owners_for",
        "_raise_path_breach",
        "_reopen_breach_owners",
        "_restore_other_breaches",
        "_repair_path_breach_or_abort",
        "_commit_verified_local_task",
        "_ensure_commit_baseline_before_implementation",
    ):
        assert getattr(loop, name) is getattr(cycle_commit, name)


def test_consecutive_restore_loop_breaker_halts_on_second_cycle(tmp_path: Path) -> None:
    _init_git_repo(tmp_path)
    (tmp_path / "allowed.py").write_text("ok = 1\n", encoding="utf-8")
    (tmp_path / "conflict.py").write_text("orig = 1\n", encoding="utf-8")
    _git_commit_all(tmp_path, "initial")

    config = _make_config(tmp_path)
    task = _seed_task(tmp_path, 1, ["allowed.py"])
    write_commit_baseline(tmp_path, "master", 1, "")
    log = CycleLogger()
    consecutive: dict[str, int] = {}

    # Cycle 1: conflict.py is modified outside paths -> restored once, count == 1.
    (tmp_path / "conflict.py").write_text("cycle1 edit\n", encoding="utf-8")
    cycle1_restored: set[str] = set()
    restored = cycle_commit._restore_other_breaches(
        config,
        task=task,
        paths=("conflict.py",),
        log=log,
        cycle_number=1,
        consecutive_restored_paths=consecutive,
        cycle_restored_paths=cycle1_restored,
    )
    assert restored is True
    assert consecutive == {"conflict.py": 1}
    assert cycle1_restored == {"conflict.py"}
    assert (tmp_path / "conflict.py").read_text(encoding="utf-8") == "orig = 1\n"
    cycle_commit.reset_unrestored_paths(consecutive, cycle1_restored)
    assert consecutive == {"conflict.py": 1}

    # Cycle 2: conflict.py is modified again -> count reaches 2, stops reverting, raises PathBreachError.
    (tmp_path / "conflict.py").write_text("cycle2 edit\n", encoding="utf-8")
    cycle2_restored: set[str] = set()
    with pytest.raises(PathBreachError) as exc_info:
        cycle_commit._restore_other_breaches(
            config,
            task=task,
            paths=("conflict.py",),
            log=log,
            cycle_number=2,
            consecutive_restored_paths=consecutive,
            cycle_restored_paths=cycle2_restored,
        )
    assert exc_info.value.task_id == 1
    assert exc_info.value.paths == ("conflict.py",)
    # File was NOT silently reverted on the second consecutive cycle.
    assert (tmp_path / "conflict.py").read_text(encoding="utf-8") == "cycle2 edit\n"


def test_reset_unrestored_paths_clears_non_consecutive_entries() -> None:
    consecutive = {"a.py": 1, "b.py": 1}
    cycle_commit.reset_unrestored_paths(consecutive, {"b.py"})
    assert consecutive == {"b.py": 1}

    cycle_commit.reset_unrestored_paths(consecutive, set())
    assert consecutive == {}


def test_failure_recovery_respects_run_start_porcelain(tmp_path: Path) -> None:
    _init_git_repo(tmp_path)
    dirty_file = tmp_path / "preexisting.py"
    dirty_file.write_text("committed\n", encoding="utf-8")
    _git_commit_all(tmp_path, "initial")

    # Pre-existing uncommitted edit before run_cycles started.
    dirty_file.write_text("operator wip\n", encoding="utf-8")
    run_start = cycle_commit.capture_run_start_porcelain(tmp_path)
    assert "preexisting.py" in run_start

    # Even if baseline_porcelain is empty, run_start_porcelain protects the file.
    result = restore_introduced_paths(
        tmp_path,
        ["preexisting.py"],
        baseline_porcelain="",
        run_start_porcelain=run_start,
    )
    assert result.restored == ()
    assert result.unrestored == ("preexisting.py",)
    assert dirty_file.read_text(encoding="utf-8") == "operator wip\n"


def test_recover_failed_run_respects_run_start_porcelain(tmp_path: Path) -> None:
    _init_git_repo(tmp_path)
    dirty_file = tmp_path / "preexisting.py"
    dirty_file.write_text("committed\n", encoding="utf-8")
    _git_commit_all(tmp_path, "initial")

    dirty_file.write_text("operator wip\n", encoding="utf-8")
    run_start = cycle_commit.capture_run_start_porcelain(tmp_path)

    desk_dir = tmp_path / ".cyclopsctl" / "desk"
    desk_dir.mkdir(parents=True, exist_ok=True)
    baseline = commit_baseline_path(tmp_path, "master", 5)
    baseline.parent.mkdir(parents=True, exist_ok=True)
    baseline.write_text("", encoding="utf-8")

    decision = recover_failed_run(
        desk_dir,
        {
            "outcome": "failed",
            "error_type": "PathBreachError",
            "reason": "Task 5: path breach: preexisting.py",
            "tag": "master",
        },
        run_start_porcelain=run_start,
    )
    assert decision.restart is False
    assert "preexisting.py" in decision.event
    assert dirty_file.read_text(encoding="utf-8") == "operator wip\n"


def test_cycle_commit_restore_protects_run_start_dirty_file(tmp_path: Path) -> None:
    _init_git_repo(tmp_path)
    (tmp_path / "allowed.py").write_text("ok = 1\n", encoding="utf-8")
    dirty_file = tmp_path / "wip.py"
    dirty_file.write_text("committed\n", encoding="utf-8")
    _git_commit_all(tmp_path, "initial")

    # Dirty before run started.
    dirty_file.write_text("operator wip\n", encoding="utf-8")
    run_start = cycle_commit.capture_run_start_porcelain(tmp_path)

    config = _make_config(tmp_path)
    task = _seed_task(tmp_path, 2, ["allowed.py"])
    # Suppose baseline was empty (e.g. stale or omitted).
    write_commit_baseline(tmp_path, "master", 2, "")
    log = CycleLogger()

    restored = cycle_commit._restore_other_breaches(
        config,
        task=task,
        paths=("wip.py",),
        log=log,
        cycle_number=1,
        run_start_porcelain=run_start,
    )
    assert restored is False
    assert dirty_file.read_text(encoding="utf-8") == "operator wip\n"


def test_loop_reexports_cycle_recovery_symbols() -> None:
    for name in (
        "_recovery_case",
        "_offer_exception_recovery",
        "_invoke_run_recovery",
        "_affected_task_ids",
        "_reset_guard_after_recovery",
        "_refresh_after_recovery",
        "escalate_repeated_path_breach",
        "load_and_consume_restart_context",
        "apply_restart_context_tier",
    ):
        assert getattr(loop, name) is getattr(cycle_recovery, name)


def test_escalate_repeated_path_breach_calls_recovery_once() -> None:
    exc = PathBreachError(7, ("conflict.py",))
    calls: list[dict] = []

    def resume(**kwargs):
        calls.append(kwargs)
        return True

    resumed = cycle_recovery.escalate_repeated_path_breach(
        exc,
        consecutive_restored_paths={"conflict.py": 2},
        task_id=7,
        resume=resume,
    )
    assert resumed is True
    assert len(calls) == 1
    assert calls[0]["kind"] == "repeated_path_breach_loop"
    assert calls[0]["incident_key"] == "repeated_restore:conflict.py"
    assert calls[0]["affected_task_ids"] == (7,)
    assert "conflict.py" in calls[0]["error_text"]
    assert calls[0]["exc"] is exc


def test_escalate_repeated_path_breach_raises_when_recovery_does_not_resume() -> None:
    exc = PathBreachError(7, ("conflict.py",))

    def resume(**kwargs):
        return False

    with pytest.raises(PathBreachError) as exc_info:
        cycle_recovery.escalate_repeated_path_breach(
            exc,
            consecutive_restored_paths={"conflict.py": 2},
            task_id=7,
            resume=resume,
        )
    assert exc_info.value is exc
    assert exc_info.value.paths == ("conflict.py",)
    assert "conflict.py" in str(exc_info.value)


def test_escalate_repeated_path_breach_ignores_first_restore() -> None:
    exc = PathBreachError(7, ("conflict.py",))

    def resume(**kwargs):
        raise AssertionError("recovery should not run before the second restore")

    assert (
        cycle_recovery.escalate_repeated_path_breach(
            exc,
            consecutive_restored_paths={"conflict.py": 1},
            task_id=7,
            resume=resume,
        )
        is False
    )


def test_load_and_consume_restart_context_reads_and_deletes(tmp_path: Path) -> None:
    run_id = "run-abc"
    path = cycle_recovery.restart_context_path(tmp_path, run_id)
    path.parent.mkdir(parents=True)
    payload = {
        "previous_run_id": "run-prev",
        "attempt": 2,
        "reason": "host_pressure",
        "error_type": "AgentRunError",
        "failure_class": "infra_transient",
        "task_id": 13,
        "native_crash": False,
        "extra": "ignored",
    }
    path.write_text(json.dumps(payload), encoding="utf-8")

    context = cycle_recovery.load_and_consume_restart_context(tmp_path, run_id)
    assert context == {
        "previous_run_id": "run-prev",
        "attempt": 2,
        "reason": "host_pressure",
        "error_type": "AgentRunError",
        "failure_class": "infra_transient",
        "task_id": 13,
        "native_crash": False,
    }
    assert not path.exists()
    assert cycle_recovery.load_and_consume_restart_context(tmp_path, None) is None
    assert cycle_recovery.load_and_consume_restart_context(tmp_path, run_id) is None
    assert cycle_recovery.load_and_consume_restart_context(tmp_path, "../escape") is None


def test_apply_restart_context_tier_promotes_one_rung(tmp_path: Path) -> None:
    class _Report:
        def tier_for(self, task_id: int):
            assert task_id == 13
            return "low"

    class _Router:
        complexity_report = _Report()

    config = _make_config(tmp_path)
    log = CycleLogger()
    escalated: dict = {}
    promoted = cycle_recovery.apply_restart_context_tier(
        {"task_id": "13", "reason": "native crash"},
        config=config,
        model_router=_Router(),  # type: ignore[arg-type]
        escalated_tiers=escalated,
        log=log,
    )
    assert promoted == "medium"
    assert escalated == {13: "medium"}

    already_high: dict = {}
    assert (
        cycle_recovery.apply_restart_context_tier(
            {"task_id": 13},
            config=config,
            model_router=type(
                "_Router",
                (),
                {"complexity_report": type("_Report", (), {"tier_for": staticmethod(lambda _task_id: "high")})()},
            )(),
            escalated_tiers=already_high,
            log=log,
        )
        is None
    )
    assert already_high == {}
    assert (
        cycle_recovery.apply_restart_context_tier(
            {"reason": "no task"},
            config=config,
            model_router=None,
            escalated_tiers={},
            log=log,
        )
        is None
    )


def test_require_clean_start_refuses_tracked_source_and_ignores_bookkeeping(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from cyclopsctl.cli import _enforce_require_clean_start

    _init_git_repo(tmp_path)
    source = tmp_path / "src" / "app.py"
    source.parent.mkdir()
    source.write_text("v1\n", encoding="utf-8")
    (tmp_path / "README.md").write_text("readme\n", encoding="utf-8")
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "guide.md").write_text("guide\n", encoding="utf-8")
    _git_commit_all(tmp_path, "init")
    source.write_text("v2\n", encoding="utf-8")
    (tmp_path / "README.md").write_text("dirty readme\n", encoding="utf-8")
    (tmp_path / "docs" / "guide.md").write_text("dirty guide\n", encoding="utf-8")
    (tmp_path / "src" / "new.py").write_text("untracked\n", encoding="utf-8")

    config = replace(_make_config(tmp_path), git=GitConfig(require_clean_start=True))
    assert _enforce_require_clean_start(config) == 1
    err = capsys.readouterr().err
    assert "src/app.py" in err.replace("\\", "/")
    assert "README.md" not in err
    assert "docs/guide.md" not in err
    assert "src/new.py" not in err


def test_require_clean_start_warns_with_dirty_source_count(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    from cyclopsctl.cli import _enforce_require_clean_start

    _init_git_repo(tmp_path)
    source = tmp_path / "src" / "app.py"
    source.parent.mkdir()
    source.write_text("v1\n", encoding="utf-8")
    _git_commit_all(tmp_path, "init")
    source.write_text("v2\n", encoding="utf-8")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_app.py").write_text("v2\n", encoding="utf-8")
    subprocess.run(["git", "add", "tests/test_app.py"], cwd=tmp_path, check=True, capture_output=True)

    config = replace(_make_config(tmp_path), git=GitConfig(require_clean_start=False))
    with caplog.at_level(logging.WARNING, logger="cyclopsctl.cli"):
        assert _enforce_require_clean_start(config) is None
    assert "2 pre-existing dirty source file(s)" in caplog.text


def test_execute_loaded_run_resume_banner_deletes_context_and_passes_tier(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from cyclopsctl.cli import _execute_loaded_run
    from cyclopsctl.loop import RunLoopResult

    run_id = "desk-run-1"
    monkeypatch.setenv("CYCLOPSCTL_DESK_RUN_ID", run_id)
    path = cycle_recovery.restart_context_path(tmp_path, run_id)
    path.parent.mkdir(parents=True)
    path.write_text(
        json.dumps(
            {
                "previous_run_id": "prev",
                "attempt": 2,
                "reason": "host_pressure",
                "error_type": "AgentRunError",
                "failure_class": "infra_transient",
                "task_id": 13,
                "native_crash": False,
            }
        ),
        encoding="utf-8",
    )
    seen: dict[str, object] = {}

    def fake_run_cycles(config, **_kwargs):
        seen["context"] = loop.load_and_consume_restart_context(config.project_root, run_id)
        return RunLoopResult(completed_cycles=0, dry_run=True)

    monkeypatch.setattr("cyclopsctl.cli.run_preflight", lambda: "test-key")
    monkeypatch.setattr("cyclopsctl.cli.run_cycles", fake_run_cycles)
    config = replace(_make_config(tmp_path), dry_run=True)
    code = _execute_loaded_run(argparse.Namespace(no_env=True), config)
    assert code == 0
    assert not path.exists()
    err = capsys.readouterr().err
    assert "Resumed by desk (restart #2 after AgentRunError: host_pressure)" in err
    context = seen["context"]
    assert isinstance(context, dict)
    assert context["task_id"] == 13
    assert context["attempt"] == 2
