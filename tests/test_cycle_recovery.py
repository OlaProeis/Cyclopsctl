"""Tests for cycle_commit extraction, consecutive-restore loop breaker, and run-start dirty guard."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from cyclopsctl import cycle_commit, loop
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
