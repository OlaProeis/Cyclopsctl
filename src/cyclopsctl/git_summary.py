"""Git diff summary helpers for run observability (task 16)."""

from __future__ import annotations

import hashlib
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

RunFn = Callable[..., subprocess.CompletedProcess[str]]


def _default_run_fn(args: list[str], *, cwd: Path, timeout: float) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        args,
        cwd=cwd,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


def capture_git_head(
    project_root: Path,
    *,
    run_fn: RunFn | None = None,
    timeout: float = 10.0,
) -> str | None:
    """Return ``HEAD`` commit hash when ``project_root`` is a git repository."""
    runner = run_fn or _default_run_fn
    try:
        completed = runner(
            ["git", "rev-parse", "HEAD"],
            cwd=project_root,
            timeout=timeout,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if completed.returncode != 0:
        return None
    head = completed.stdout.strip()
    return head or None


def capture_git_diff_stat_since(
    project_root: Path,
    start_head: str,
    *,
    run_fn: RunFn | None = None,
    timeout: float = 10.0,
) -> str | None:
    """
    Return ``git diff --stat`` output from ``start_head`` to the working tree.

    Returns ``None`` when git is unavailable or the repository cannot be read.
    Returns an empty string when there are no changes.
    """
    runner = run_fn or _default_run_fn
    try:
        completed = runner(
            ["git", "diff", "--stat", start_head],
            cwd=project_root,
            timeout=timeout,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if completed.returncode != 0:
        return None
    return completed.stdout.strip()


@dataclass(frozen=True)
class WorktreeFingerprint:
    """``HEAD`` plus a hash of ``git status --porcelain`` (untracked included)."""

    head: str | None
    status_hash: str | None

    @property
    def available(self) -> bool:
        return self.status_hash is not None


def capture_worktree_fingerprint(
    project_root: Path,
    *,
    run_fn: RunFn | None = None,
    timeout: float = 15.0,
) -> WorktreeFingerprint:
    """Snapshot the working tree cheaply so later changes can be detected.

    Uses ``git status --porcelain --untracked-files=all`` so new files count
    as changes. Returns an unavailable fingerprint outside git repositories.
    """
    runner = run_fn or _default_run_fn
    head = capture_git_head(project_root, run_fn=run_fn, timeout=timeout)
    try:
        completed = runner(
            ["git", "status", "--porcelain", "--untracked-files=all"],
            cwd=project_root,
            timeout=timeout,
        )
    except (OSError, subprocess.TimeoutExpired):
        return WorktreeFingerprint(head=head, status_hash=None)
    if completed.returncode != 0:
        return WorktreeFingerprint(head=head, status_hash=None)
    relevant = "\n".join(
        line for line in completed.stdout.splitlines() if not _is_orchestrator_state_line(line)
    )
    digest = hashlib.sha256(relevant.encode("utf-8", errors="replace")).hexdigest()
    return WorktreeFingerprint(head=head, status_hash=digest)


_ORCHESTRATOR_STATE_PREFIXES: tuple[str, ...] = (".cyclopsctl/",)


def _is_orchestrator_state_line(porcelain_line: str) -> bool:
    """Ignore cyclopsctl's own state/history/memory writes under ``.cyclopsctl/``.

    Porcelain v1 lines are ``XY <path>`` (renames: ``XY old -> new``); paths
    with special characters are quoted.
    """
    path = porcelain_line[3:].strip().strip('"')
    if " -> " in path:
        path = path.split(" -> ", 1)[1].strip().strip('"')
    return path.startswith(_ORCHESTRATOR_STATE_PREFIXES)


def worktree_changed_since(
    project_root: Path,
    start: WorktreeFingerprint,
    *,
    run_fn: RunFn | None = None,
) -> bool | None:
    """Return whether the working tree differs from ``start``.

    ``None`` means "unknown" (not a git repo or git unavailable); callers
    should treat that conservatively.
    """
    if not start.available:
        return None
    now = capture_worktree_fingerprint(project_root, run_fn=run_fn)
    if not now.available:
        return None
    return now.head != start.head or now.status_hash != start.status_hash


def capture_cycle_git_diff_summary(
    project_root: Path,
    start_head: str | None,
    *,
    run_fn: RunFn | None = None,
) -> str | None:
    """
    Capture a per-cycle diff summary when git is available.

    When ``start_head`` is missing, attempts to resolve ``HEAD`` at capture time.
    Returns ``None`` when git is unavailable; returns ``None`` when there are no changes.
    """
    head = start_head or capture_git_head(project_root, run_fn=run_fn)
    if head is None:
        return None
    stat = capture_git_diff_stat_since(project_root, head, run_fn=run_fn)
    if stat is None or not stat:
        return None
    return stat
