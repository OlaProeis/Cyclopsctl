"""Tests for content-aware worktree digests in git_summary."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from cyclopsctl.git_summary import (
    capture_worktree_content_digest,
    capture_worktree_fingerprint,
    worktree_contents_changed_since,
)


def _git(root: Path, *args: str) -> None:
    subprocess.run(
        ["git", *args],
        cwd=root,
        check=True,
        capture_output=True,
        env={
            **__import__("os").environ,
            "GIT_AUTHOR_NAME": "t",
            "GIT_AUTHOR_EMAIL": "t@example.com",
            "GIT_COMMITTER_NAME": "t",
            "GIT_COMMITTER_EMAIL": "t@example.com",
        },
    )


@pytest.fixture
def git_repo(tmp_path: Path) -> Path:
    root = tmp_path / "gitrepo"
    root.mkdir()
    try:
        _git(root, "init", "-q")
    except (OSError, subprocess.CalledProcessError):
        pytest.skip("git not available")
    (root / "a.txt").write_text("committed\n", encoding="utf-8")
    _git(root, "add", "a.txt")
    _git(root, "commit", "-q", "-m", "init")
    return root


def test_content_digest_unchanged_when_tree_unchanged(git_repo: Path):
    first = capture_worktree_content_digest(git_repo)
    second = capture_worktree_content_digest(git_repo)
    assert first is not None and len(first) == 64
    assert first == second
    assert worktree_contents_changed_since(git_repo, first) is False


def test_content_digest_changes_when_already_dirty_tracked_file_edited(git_repo: Path):
    (git_repo / "a.txt").write_text("dirty v1\n", encoding="utf-8")
    baseline = capture_worktree_content_digest(git_repo)
    fingerprint = capture_worktree_fingerprint(git_repo)
    assert baseline is not None
    (git_repo / "a.txt").write_text("dirty v2\n", encoding="utf-8")
    after = capture_worktree_content_digest(git_repo)
    assert after is not None and after != baseline
    assert worktree_contents_changed_since(git_repo, baseline) is True
    # Porcelain path/flags unchanged; fingerprint status hash may match.
    fingerprint_again = capture_worktree_fingerprint(git_repo)
    assert fingerprint.status_hash == fingerprint_again.status_hash


def test_content_digest_changes_when_untracked_file_edited(git_repo: Path):
    untracked = git_repo / "new.txt"
    untracked.write_text("one\n", encoding="utf-8")
    before = capture_worktree_content_digest(git_repo)
    untracked.write_text("two\n", encoding="utf-8")
    after = capture_worktree_content_digest(git_repo)
    assert before is not None and after is not None
    assert before != after


def test_content_digest_ignores_cyclopsctl_writes(git_repo: Path):
    before = capture_worktree_content_digest(git_repo)
    state_dir = git_repo / ".cyclopsctl" / "logs"
    state_dir.mkdir(parents=True)
    (git_repo / ".cyclopsctl" / "state.json").write_text("{}", encoding="utf-8")
    (state_dir / "run.log").write_text("log line\n", encoding="utf-8")
    after = capture_worktree_content_digest(git_repo)
    assert before is not None and after is not None
    assert before == after


def test_content_digest_none_outside_git(tmp_path: Path):
    plain = tmp_path / "plain"
    plain.mkdir()
    assert capture_worktree_content_digest(plain) is None
    assert worktree_contents_changed_since(plain, "abc") is None
    assert worktree_contents_changed_since(plain, None) is None