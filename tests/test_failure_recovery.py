"""Failure recovery: restore introduced paths, and restart only those runs."""

from __future__ import annotations

import subprocess
from pathlib import Path
from unittest.mock import MagicMock

from cyclopsctl.desk import apply_outcome
from cyclopsctl.desk_queue import QueueFile, Row
from cyclopsctl.failure_recovery import (
    classify_run_failure,
    recover_failed_run,
    restore_introduced_paths,
)
from cyclopsctl.task_commit import commit_baseline_path


def _git(root: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=root, check=True, capture_output=True, text=True)


def _repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init")
    _git(root, "config", "user.email", "recovery@example.com")
    _git(root, "config", "user.name", "Recovery")
    (root / "src").mkdir()
    (root / "src" / "app.py").write_text("v1\n", encoding="utf-8")
    _git(root, "add", "--", "src/app.py")
    _git(root, "commit", "-m", "init")
    return root


def _row(run_id: str) -> Row:
    return Row(
        id="row-a",
        kind="orchestrator",
        status="running",
        title="row-a",
        prd="docs/archive/prd.md",
        tag="phase",
        composer_tier="standard",
        grok_tier="standard",
        fable_enabled=False,
        cycles=4,
        run_id=run_id,
    )


def test_classify_path_breach_worktree_and_batch() -> None:
    breach = classify_run_failure(
        "PathBreachError",
        "Task 7: path breach: src/a.py, services/api/src/lib.rs",
    )
    assert breach is not None
    assert breach.kind == "path_breach"
    assert breach.task_id == 7
    assert breach.paths == ("src/a.py", "services/api/src/lib.rs")

    worktree = classify_run_failure("", "Task 8: worktree path breach: update-handover-prompt.md")
    assert worktree is not None
    assert worktree.kind == "worktree_path_breach"

    batch = classify_run_failure(
        "ParallelBatchIncompleteError",
        "parallel batch incomplete: parked 8",
    )
    assert batch is not None
    assert batch.kind == "batch_incomplete"
    assert classify_run_failure("ConfigError", "missing cyclopsctl.toml") is None
    assert classify_run_failure("PathBreachError", "") is None


def test_restore_deletes_untracked_and_reverts_tracked(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    (root / "src" / "other.py").write_text("no\n", encoding="utf-8")
    (root / "src" / "app.py").write_text("v2\n", encoding="utf-8")

    result = restore_introduced_paths(
        root,
        ("src/other.py", "src/app.py"),
        baseline_porcelain="",
    )

    assert result.unrestored == ()
    assert result.restored == ("src/other.py", "src/app.py")
    assert not (root / "src" / "other.py").exists()
    assert (root / "src" / "app.py").read_text(encoding="utf-8") == "v1\n"


def test_restore_leaves_a_path_that_was_already_dirty(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    (root / "src" / "app.py").write_text("dirty\n", encoding="utf-8")

    result = restore_introduced_paths(
        root,
        ("src/app.py",),
        baseline_porcelain=" M src/app.py\n",
    )

    assert result.restored == ()
    assert result.unrestored == ("src/app.py",)
    assert (root / "src" / "app.py").read_text(encoding="utf-8") == "dirty\n"


def test_restore_refuses_a_path_outside_the_project(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    outside = tmp_path / "secret.txt"
    outside.write_text("keep\n", encoding="utf-8")

    result = restore_introduced_paths(
        root,
        ("../secret.txt",),
        baseline_porcelain="",
    )

    assert result.restored == ()
    assert outside.read_text(encoding="utf-8") == "keep\n"


def test_desk_restarts_after_restoring_an_introduced_path(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    (root / "src" / "other.py").write_text("no\n", encoding="utf-8")
    desk_dir = root / ".cyclopsctl" / "desk"
    desk_dir.mkdir(parents=True)
    baseline = commit_baseline_path(root, "phase", 7)
    baseline.parent.mkdir(parents=True, exist_ok=True)
    baseline.write_text("", encoding="utf-8")
    run_id = "a" * 32
    queue = QueueFile(pipeline=["row-a"], rows=[_row(run_id)])

    updated = apply_outcome(
        desk_dir,
        queue,
        run_id,
        {
            "outcome": "failed",
            "error_type": "PathBreachError",
            "reason": "Task 7: path breach: src/other.py",
            "tag": "phase",
        },
        lambda _tag: [{"status": "in-progress"}, {"status": "pending"}],
        MagicMock(),
        MagicMock(),
    )

    assert updated.rows[0].status == "waiting"
    assert "restarting" in updated.rows[0].last_event
    assert updated.pipeline == ["row-a"]
    assert updated.restart_requests == [{"run_id": run_id}]
    assert not (root / "src" / "other.py").exists()


def test_desk_does_not_restart_a_path_it_cannot_restore(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    (root / "src" / "app.py").write_text("dirty\n", encoding="utf-8")
    desk_dir = root / ".cyclopsctl" / "desk"
    desk_dir.mkdir(parents=True)
    baseline = commit_baseline_path(root, "phase", 4)
    baseline.parent.mkdir(parents=True, exist_ok=True)
    baseline.write_text(" M src/app.py\n", encoding="utf-8")
    run_id = "b" * 32
    queue = QueueFile(pipeline=["row-a"], rows=[_row(run_id)])

    updated = apply_outcome(
        desk_dir,
        queue,
        run_id,
        {
            "outcome": "failed",
            "error_type": "PathBreachError",
            "reason": "Task 4: path breach: src/app.py",
            "tag": "phase",
        },
        lambda _tag: [{"status": "in-progress"}],
        MagicMock(),
        MagicMock(),
    )

    assert updated.rows[0].status == "failed"
    assert updated.rows[0].last_event.startswith("could not restore")
    assert updated.pipeline == []
    assert not getattr(updated, "restart_requests", [])
    assert (root / "src" / "app.py").read_text(encoding="utf-8") == "dirty\n"


def test_desk_restarts_a_batch_stop_without_editing_files(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    (root / "src" / "app.py").write_text("keep\n", encoding="utf-8")
    desk_dir = root / ".cyclopsctl" / "desk"
    desk_dir.mkdir(parents=True)
    run_id = "c" * 32
    decision = recover_failed_run(
        desk_dir,
        {
            "outcome": "failed",
            "error_type": "ParallelBatchIncompleteError",
            "reason": "parallel batch incomplete: parked 8",
            "tag": "phase",
        },
    )
    assert decision.restart is True
    assert (root / "src" / "app.py").read_text(encoding="utf-8") == "keep\n"

    queue = QueueFile(pipeline=["row-a"], rows=[_row(run_id)])
    updated = apply_outcome(
        desk_dir,
        queue,
        run_id,
        {
            "outcome": "failed",
            "error_type": "ParallelBatchIncompleteError",
            "reason": "parallel batch incomplete: parked 8",
            "tag": "phase",
        },
        lambda _tag: [{"status": "in-progress"}],
        MagicMock(),
        MagicMock(),
    )
    assert updated.rows[0].status == "waiting"
    assert updated.pipeline == ["row-a"]
    assert (root / "src" / "app.py").read_text(encoding="utf-8") == "keep\n"


def test_desk_restarts_a_worktree_breach_without_editing_main(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    (root / "notes.md").write_text("keep\n", encoding="utf-8")
    desk_dir = root / ".cyclopsctl" / "desk"
    desk_dir.mkdir(parents=True)
    decision = recover_failed_run(
        desk_dir,
        {
            "outcome": "failed",
            "error_type": "ParallelBatchIncompleteError",
            "reason": "Task 8: worktree path breach: notes.md",
            "tag": "phase",
        },
    )
    assert decision.restart is True
    assert decision.event.startswith("worktree")
    assert (root / "notes.md").read_text(encoding="utf-8") == "keep\n"


def test_recover_failed_run_reads_run_start_porcelain_from_registration(
    tmp_path: Path,
) -> None:
    import json

    root = _repo(tmp_path)
    (root / "src" / "app.py").write_text("preexisting operator edit\n", encoding="utf-8")
    desk_dir = root / ".cyclopsctl" / "desk"
    runs_dir = desk_dir / "runs"
    runs_dir.mkdir(parents=True)
    run_id = "e" * 32
    (runs_dir / f"{run_id}.json").write_text(
        json.dumps(
            {
                "run_id": run_id,
                "run_start_porcelain": " M src/app.py\n",
            }
        ),
        encoding="utf-8",
    )

    decision = recover_failed_run(
        desk_dir,
        {
            "run_id": run_id,
            "outcome": "failed",
            "error_type": "PathBreachError",
            "reason": "Task 4: path breach: src/app.py",
            "tag": "phase",
        },
    )
    assert decision.restart is False
    assert decision.event == "could not restore src/app.py"
    assert (root / "src" / "app.py").read_text(encoding="utf-8") == "preexisting operator edit\n"
