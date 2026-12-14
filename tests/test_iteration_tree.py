"""Winning tree ref without moving HEAD."""

from __future__ import annotations

import subprocess
from datetime import datetime, timezone
from pathlib import Path

import pytest

from cyclopsctl.cli import main
from cyclopsctl.phases.operator import AGENT_SESSION_ENV
from cyclopsctl.iteration_objectives import (
    BestRecord,
    IterationObjective,
    Measurement,
    resolve_objectives_path,
    save_objective,
)
from cyclopsctl.iteration_tree import (
    commit_winning_tree,
    matches_iteration_patterns,
    restore_winning_tree,
    snapshot_baseline_tree,
    verify_protected_paths,
)
from cyclopsctl.tasks.store import resolve_tasks_json_path, save_tasks_document

AT = datetime(2026, 6, 2, 12, 0, tzinfo=timezone.utc).isoformat()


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


def _init_repo(root: Path) -> str:
    _git(root, "init")
    _git(root, "config", "user.email", "cyclopsctl@example.com")
    _git(root, "config", "user.name", "cyclopsctl")
    (root / "a.txt").write_text("v1\n", encoding="utf-8")
    _git(root, "add", "a.txt")
    _git(root, "commit", "-m", "base")
    return _git(root, "rev-parse", "HEAD")


def _measurement(score: float = 2.0) -> Measurement:
    return Measurement(n=1, ok=True, at=AT, score=score)


def test_improvement_creates_ref_without_moving_head(tmp_path: Path) -> None:
    head = _init_repo(tmp_path)
    (tmp_path / "a.txt").write_text("v2\n", encoding="utf-8")
    _git(tmp_path, "add", "a.txt")
    (tmp_path / "a.txt").write_text("v3\n", encoding="utf-8")
    (tmp_path / ".env").write_text("SECRET\n", encoding="utf-8")
    cyclops = tmp_path / ".cyclopsctl"
    cyclops.mkdir()
    (cyclops / "state.json").write_text("{}\n", encoding="utf-8")

    measurement = _measurement()
    tree = commit_winning_tree(tmp_path, tag="demo", measurement=measurement)

    assert tree
    assert measurement.tree == tree
    assert measurement.ok is True
    assert _git(tmp_path, "rev-parse", "HEAD") == head
    assert _git(tmp_path, "show", ":a.txt") == "v2"
    assert (tmp_path / "a.txt").read_text(encoding="utf-8") == "v3\n"
    assert _git(tmp_path, "rev-parse", "refs/cyclopsctl/best/demo^{tree}") == tree
    assert _git(tmp_path, "rev-parse", "refs/cyclopsctl/best/demo^") == head
    names = _git(tmp_path, "ls-tree", "-r", "--name-only", tree).splitlines()
    assert names == ["a.txt"]
    assert _git(tmp_path, "show", f"{tree}:a.txt") == "v3"
    message = _git(tmp_path, "log", "-1", "--format=%B", "refs/cyclopsctl/best/demo")
    assert message == "iteration demo measurement 1: 2.0\n\nCyclopsctl-Iteration: demo"


def test_worse_and_tie_restore_content_and_drop_added_files(tmp_path: Path) -> None:
    head = _init_repo(tmp_path)
    (tmp_path / "a.txt").write_text("best\n", encoding="utf-8")
    measurement = _measurement(score=3.0)
    tree = commit_winning_tree(tmp_path, tag="demo", measurement=measurement)
    assert tree

    (tmp_path / "a.txt").write_text("worse\n", encoding="utf-8")
    _git(tmp_path, "add", "a.txt")
    (tmp_path / "added.txt").write_text("new\n", encoding="utf-8")
    (tmp_path / ".env").write_text("SECRET\n", encoding="utf-8")
    cyclops = tmp_path / ".cyclopsctl"
    cyclops.mkdir()
    (cyclops / "state.json").write_text("{}\n", encoding="utf-8")

    assert restore_winning_tree(tmp_path, tree=tree, became_best=False) is True

    assert (tmp_path / "a.txt").read_text(encoding="utf-8") == "best\n"
    assert not (tmp_path / "added.txt").exists()
    assert (tmp_path / ".env").read_text(encoding="utf-8") == "SECRET\n"
    assert (cyclops / "state.json").read_text(encoding="utf-8") == "{}\n"
    assert _git(tmp_path, "rev-parse", "HEAD") == head
    assert _git(tmp_path, "show", ":a.txt") == "worse"

    (tmp_path / "a.txt").write_text("tie\n", encoding="utf-8")
    (tmp_path / "added.txt").write_text("again\n", encoding="utf-8")
    assert restore_winning_tree(tmp_path, tree=tree, became_best=False) is True
    assert (tmp_path / "a.txt").read_text(encoding="utf-8") == "best\n"
    assert not (tmp_path / "added.txt").exists()
    assert _git(tmp_path, "show", ":a.txt") == "worse"
    (tmp_path / "a.txt").unlink()
    assert restore_winning_tree(tmp_path, tree=tree, became_best=False) is True
    assert (tmp_path / "a.txt").read_text(encoding="utf-8") == "best\n"
    assert _git(tmp_path, "show", ":a.txt") == "worse"


def test_iterate_stop_restores_losing_worktree(tmp_path: Path) -> None:
    _init_repo(tmp_path)
    (tmp_path / "a.txt").write_text("kept\n", encoding="utf-8")
    measurement = _measurement(score=4.0)
    tree = commit_winning_tree(tmp_path, tag="demo", measurement=measurement)
    assert tree
    (tmp_path / "a.txt").write_text("stopped\n", encoding="utf-8")
    (tmp_path / "extra.txt").write_text("drop\n", encoding="utf-8")

    assert restore_winning_tree(tmp_path, tree=tree, became_best=False) is True
    assert (tmp_path / "a.txt").read_text(encoding="utf-8") == "kept\n"
    assert not (tmp_path / "extra.txt").exists()

    (tmp_path / "a.txt").write_text("winner\n", encoding="utf-8")
    assert restore_winning_tree(tmp_path, tree=tree, became_best=True) is False
    assert (tmp_path / "a.txt").read_text(encoding="utf-8") == "winner\n"
    assert restore_winning_tree(tmp_path, tree=None, became_best=False) is False
    assert (tmp_path / "a.txt").read_text(encoding="utf-8") == "winner\n"


def test_missing_repo_is_initialized_and_stores_tree(tmp_path: Path) -> None:
    (tmp_path / "a.txt").write_text("scaffold\n", encoding="utf-8")
    (tmp_path / ".env").write_text("SECRET\n", encoding="utf-8")
    measurement = _measurement(score=1.0)

    tree = commit_winning_tree(tmp_path, tag="demo", measurement=measurement)

    assert tree
    assert measurement.tree == tree
    assert measurement.ok is True
    assert (tmp_path / ".git").is_dir()
    assert (tmp_path / "a.txt").read_text(encoding="utf-8") == "scaffold\n"
    assert _git(tmp_path, "rev-parse", "refs/cyclopsctl/best/demo^{tree}") == tree
    assert _git(tmp_path, "show", f"{tree}:a.txt") == "scaffold"
    names = _git(tmp_path, "ls-tree", "-r", "--name-only", tree).splitlines()
    assert names == ["a.txt"]
    missing_head = subprocess.run(
        ["git", "rev-parse", "--verify", "HEAD"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
    )
    assert missing_head.returncode != 0


def test_git_missing_stores_null_tree(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _missing(args, root, env):
        return subprocess.CompletedProcess(args, 127, "", "git not found")

    monkeypatch.setattr("cyclopsctl.iteration_tree._git", _missing)
    measurement = _measurement(score=1.0)
    tree = commit_winning_tree(tmp_path, tag="demo", measurement=measurement)
    assert tree is None
    assert measurement.tree is None
    assert measurement.ok is True
    assert measurement.score == 1.0
    assert not (tmp_path / ".git").exists()


def test_iterate_stop_cli_restores_winning_worktree(
    tmp_path: Path, capsys, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(AGENT_SESSION_ENV, raising=False)
    _init_repo(tmp_path)
    (tmp_path / "a.txt").write_text("kept\n", encoding="utf-8")
    measurement = _measurement(score=9.0)
    tree = commit_winning_tree(tmp_path, tag="demo", measurement=measurement)
    assert tree
    (tmp_path / "a.txt").write_text("stop\n", encoding="utf-8")
    (tmp_path / "extra.txt").write_text("drop\n", encoding="utf-8")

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
        best=BestRecord(n=1, score=9.0, tree=tree, at=AT),
    )
    save_objective(resolve_objectives_path(tmp_path), "demo", objective)
    save_tasks_document(
        resolve_tasks_json_path(tmp_path),
        {
            "demo": {
                "tasks": [
                    {
                        "id": 1,
                        "title": "attempt",
                        "status": "in-progress",
                        "dependencies": [],
                        "attempt": 1,
                    }
                ]
            }
        },
    )

    code = main(
        [
            "iterate",
            "stop",
            "--project-root",
            str(tmp_path),
            "--tag",
            "demo",
            "--yes",
        ]
    )
    captured = capsys.readouterr()
    assert code == 0
    assert "stopped" in captured.out.lower()
    assert (tmp_path / "a.txt").read_text(encoding="utf-8") == "kept\n"
    assert not (tmp_path / "extra.txt").exists()


def test_preserve_paths_survive_restore_and_stay_out_of_winning_tree(
    tmp_path: Path,
) -> None:
    _init_repo(tmp_path)
    experiments = tmp_path / "experiments"
    experiments.mkdir()
    (experiments / "tracked.txt").write_text("original\n", encoding="utf-8")
    _git(tmp_path, "add", "experiments/tracked.txt")
    _git(tmp_path, "commit", "-m", "artifact")
    (tmp_path / "a.txt").write_text("best\n", encoding="utf-8")
    (experiments / "tracked.txt").write_text("during-win\n", encoding="utf-8")

    measurement = _measurement(score=3.0)
    tree = commit_winning_tree(
        tmp_path,
        tag="demo",
        measurement=measurement,
        preserve_paths=["experiments/"],
    )
    assert tree
    names = _git(tmp_path, "ls-tree", "-r", "--name-only", tree).splitlines()
    assert names == ["a.txt"]
    assert _git(tmp_path, "show", f"{tree}:a.txt") == "best"

    (tmp_path / "a.txt").write_text("worse\n", encoding="utf-8")
    (tmp_path / "noise.txt").write_text("drop\n", encoding="utf-8")
    (experiments / "tracked.txt").write_text("mutated\n", encoding="utf-8")
    (experiments / "scratch.txt").write_text("untracked\n", encoding="utf-8")

    assert (
        restore_winning_tree(
            tmp_path,
            tree=tree,
            became_best=False,
            preserve_paths=["experiments/"],
        )
        is True
    )
    assert (tmp_path / "a.txt").read_text(encoding="utf-8") == "best\n"
    assert not (tmp_path / "noise.txt").exists()
    assert (experiments / "tracked.txt").read_text(encoding="utf-8") == "mutated\n"
    assert (experiments / "scratch.txt").read_text(encoding="utf-8") == "untracked\n"


def test_matches_iteration_patterns_globs() -> None:
    assert matches_iteration_patterns("src/app.py", ["src/*.py"])
    assert not matches_iteration_patterns("src/pkg/app.py", ["src/*.py"])
    assert matches_iteration_patterns("src/pkg/app.py", ["src/**/*.py"])
    assert matches_iteration_patterns("notes/a.md", ["notes/"])
    assert matches_iteration_patterns("notes/sub/b.md", ["notes/"])
    assert not matches_iteration_patterns("notes-extra/a.md", ["notes/"])
    assert matches_iteration_patterns("src\\pkg\\mod.py", ["src/**/*.py"])
    assert matches_iteration_patterns("keep/log.txt", ["keep/**"])
    assert not matches_iteration_patterns("other/log.txt", ["keep/**"])


def test_snapshot_baseline_tree_excludes_secrets_and_preserve(tmp_path: Path) -> None:
    head = _init_repo(tmp_path)
    (tmp_path / "a.txt").write_text("dirty\n", encoding="utf-8")
    (tmp_path / ".env").write_text("SECRET=1\n", encoding="utf-8")
    (tmp_path / ".cyclopsctl").mkdir()
    (tmp_path / ".cyclopsctl" / "state.json").write_text("{}\n", encoding="utf-8")
    keep = tmp_path / "experiments"
    keep.mkdir()
    (keep / "run.json").write_text('{"n":1}\n', encoding="utf-8")
    index_before = _git(tmp_path, "write-tree")

    tree = snapshot_baseline_tree(tmp_path, preserve_paths=["experiments/"])

    assert tree
    assert _git(tmp_path, "rev-parse", "HEAD") == head
    assert _git(tmp_path, "write-tree") == index_before
    listed = _git(tmp_path, "ls-tree", "-r", "--name-only", tree)
    names = listed.splitlines()
    assert "a.txt" in names
    assert ".env" not in names
    assert ".cyclopsctl/state.json" not in names
    assert "experiments/run.json" not in names
    blob = _git(tmp_path, "cat-file", "blob", f"{tree}:a.txt")
    assert blob == "dirty"


def test_verify_protected_paths_flags_only_matching_changes(tmp_path: Path) -> None:
    _init_repo(tmp_path)
    protected = tmp_path / "locked"
    protected.mkdir()
    (protected / "keep.txt").write_text("base\n", encoding="utf-8")
    (tmp_path / "free.txt").write_text("base\n", encoding="utf-8")
    _git(tmp_path, "add", "locked/keep.txt", "free.txt")
    _git(tmp_path, "commit", "-m", "lock")
    reference = snapshot_baseline_tree(tmp_path)
    assert reference

    (tmp_path / "free.txt").write_text("changed\n", encoding="utf-8")
    assert verify_protected_paths(tmp_path, reference, ["locked/**"]) == []

    (protected / "keep.txt").write_text("changed\n", encoding="utf-8")
    assert verify_protected_paths(tmp_path, reference, ["locked/**"]) == [
        "locked/keep.txt",
    ]

    (protected / "keep.txt").unlink()
    (protected / "added.txt").write_text("new\n", encoding="utf-8")
    assert verify_protected_paths(tmp_path, reference, ["locked/**"]) == [
        "locked/added.txt",
        "locked/keep.txt",
    ]
