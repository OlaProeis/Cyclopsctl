"""Tests for the retry amplification guard (git-based drop detection, attempt cap)."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
from cursor_sdk import RunResult

from cyclopsctl.git_summary import (
    WorktreeFingerprint,
    capture_worktree_fingerprint,
    worktree_changed_since,
)
from cyclopsctl.loop import run_cycles
from cyclopsctl.runner import (
    MAX_EMPTY_DETAIL_RUN_ATTEMPTS,
    AgentRunError,
    RunFailureKind,
    is_empty_detail_run_failure,
    is_transient_agent_failure,
    looks_like_productive_run_drop,
    should_retry_transient_failure,
)
from tests.test_retry import (  # noqa: F401  (fixtures re-registered by import)
    _FakeAgent,
    _FakeRun,
    _config,
    _make_session_factory,
    _next_task,
    _reset_agent_counter,
    _router,
    project_tree,
)


def _empty_run_error(**kw) -> AgentRunError:
    return AgentRunError(
        "run failed",
        kind=RunFailureKind.RUN,
        exit_code=4,
        agent_id="a",
        run_id="r",
        result_detail=None,
        **kw,
    )


def test_work_in_progress_overrides_text_hints():
    plain = _empty_run_error(same_agent_continued=True)
    assert not looks_like_productive_run_drop(plain)
    assert is_transient_agent_failure(plain)

    dirty = _empty_run_error(same_agent_continued=True, work_in_progress=True)
    assert looks_like_productive_run_drop(dirty)
    assert not is_transient_agent_failure(dirty)

    # Explicit "clean tree" wins over a misleading hint in the message.
    clean = AgentRunError(
        "run failed after cargo test",
        kind=RunFailureKind.RUN,
        exit_code=4,
        same_agent_continued=True,
        work_in_progress=False,
    )
    assert not looks_like_productive_run_drop(clean)
    assert is_transient_agent_failure(clean)


def test_empty_detail_run_errors_capped_at_one_fresh_retry():
    exc = _empty_run_error()
    assert is_empty_detail_run_failure(exc)
    assert MAX_EMPTY_DETAIL_RUN_ATTEMPTS == 2
    assert should_retry_transient_failure(
        exc, retry_on_transient=True, failed_attempt=1, max_attempts=5
    )
    assert not should_retry_transient_failure(
        exc, retry_on_transient=True, failed_attempt=2, max_attempts=5
    )
    # Startup blips keep the configured budget.
    from cursor_sdk import CursorAgentError

    startup = AgentRunError(
        "send failed",
        kind=RunFailureKind.STARTUP,
        exit_code=3,
        cause=CursorAgentError("network timeout", is_retryable=True),
    )
    assert should_retry_transient_failure(
        startup, retry_on_transient=True, failed_attempt=2, max_attempts=5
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
    (root / "a.txt").write_text("a\n", encoding="utf-8")
    _git(root, "add", "a.txt")
    _git(root, "commit", "-q", "-m", "init")
    return root


def test_worktree_fingerprint_detects_changes(git_repo: Path):
    start = capture_worktree_fingerprint(git_repo)
    assert start.available and start.head
    assert worktree_changed_since(git_repo, start) is False
    (git_repo / "b.txt").write_text("new untracked file\n", encoding="utf-8")
    assert worktree_changed_since(git_repo, start) is True
    (git_repo / "b.txt").unlink()
    (git_repo / "a.txt").write_text("modified\n", encoding="utf-8")
    assert worktree_changed_since(git_repo, start) is True


def test_worktree_fingerprint_ignores_cyclopsctl_state(git_repo: Path):
    start = capture_worktree_fingerprint(git_repo)
    state_dir = git_repo / ".cyclopsctl" / "memory"
    state_dir.mkdir(parents=True)
    (git_repo / ".cyclopsctl" / "state.json").write_text("{}", encoding="utf-8")
    (state_dir / "facts.jsonl").write_text("{}\n", encoding="utf-8")
    assert worktree_changed_since(git_repo, start) is False
    (git_repo / "src.py").write_text("x\n", encoding="utf-8")
    assert worktree_changed_since(git_repo, start) is True


def test_worktree_fingerprint_unknown_outside_git(tmp_path: Path):
    plain = tmp_path / "plain"
    plain.mkdir()
    start = capture_worktree_fingerprint(plain)
    assert not start.available
    assert worktree_changed_since(plain, start) is None
    assert worktree_changed_since(plain, WorktreeFingerprint(head=None, status_hash=None)) is None


def test_loop_suppresses_fresh_retry_when_agent_changed_files(project_tree: Path):
    """Drop after writing files -> same-agent continue only, no second agent."""
    try:
        _git(project_tree, "init", "-q")
        _git(project_tree, "add", ".")
        _git(project_tree, "commit", "-q", "-m", "init")
    except (OSError, subprocess.CalledProcessError):
        pytest.skip("git not available")

    class _DropAfterWritingAgent(_FakeAgent):
        def send(self, prompt: str) -> _FakeRun:
            run = super().send(prompt)
            (project_tree / "src.py").write_text(f"# work {len(self.sent)}\n", encoding="utf-8")
            # Dropped after a minute of work, not rejected up front.
            run.wait = lambda: RunResult(
                id=run.id, agent_id=run.agent_id, status="error", duration_ms=60_000
            )
            return run

    agents: list[_FakeAgent] = []

    def _factory() -> _FakeAgent:
        agent = _DropAfterWritingAgent()
        agents.append(agent)
        return agent

    cfg = _config(project_tree, retry_on="transient", retry_max_attempts=3)
    sleeps: list[float] = []
    with pytest.raises(AgentRunError) as exc_info:
        run_cycles(
            cfg,
            get_next_task_fn=lambda _root, tag=None: _next_task(),
            router=_router(),
            session_factory=_make_session_factory(project_tree, agent_factory=_factory),
            sleep_fn=lambda seconds: sleeps.append(seconds),
        )
    assert exc_info.value.work_in_progress is True
    assert len(agents) == 1  # no fresh agent
    assert len(agents[0].sent) == 2  # implementation + same-agent continue
    assert sleeps == []


def test_loop_allows_one_fresh_retry_when_tree_unchanged(project_tree: Path):
    class _AlwaysDropsAgent(_FakeAgent):
        def send(self, prompt: str) -> _FakeRun:
            run = super().send(prompt)
            run.wait = lambda: RunResult(id=run.id, agent_id=run.agent_id, status="error")
            return run

    agents: list[_FakeAgent] = []

    def _factory() -> _FakeAgent:
        agent = _AlwaysDropsAgent()
        agents.append(agent)
        return agent

    cfg = _config(project_tree, retry_on="transient", retry_max_attempts=5)
    sleeps: list[float] = []
    with pytest.raises(AgentRunError):
        run_cycles(
            cfg,
            get_next_task_fn=lambda _root, tag=None: _next_task(),
            router=_router(),
            session_factory=_make_session_factory(project_tree, agent_factory=_factory),
            sleep_fn=lambda seconds: sleeps.append(seconds),
        )
    assert len(agents) == MAX_EMPTY_DETAIL_RUN_ATTEMPTS
    assert len(sleeps) == MAX_EMPTY_DETAIL_RUN_ATTEMPTS - 1
