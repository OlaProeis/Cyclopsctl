"""Git diff summary helpers for run observability (task 16)."""

from __future__ import annotations

import hashlib
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from cyclopsctl.subprocess_util import run_bytes, run_text

RunFn = Callable[..., subprocess.CompletedProcess[str]]


def _default_run_fn(args: list[str], *, cwd: Path, timeout: float) -> subprocess.CompletedProcess[str]:
    return run_text(args, cwd=str(cwd), timeout=timeout)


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


def _porcelain_path(porcelain_line: str) -> str:
    path = porcelain_line[3:].strip().strip('"')
    if " -> " in path:
        path = path.split(" -> ", 1)[1].strip().strip('"')
    return path.replace("\\", "/")


_GIT_DIFF_EXCLUDE_CYCLOPSCTL: tuple[str, ...] = (".", ":(exclude).cyclopsctl")


def _resolve_head_label(
    project_root: Path,
    *,
    runner: RunFn,
    timeout: float,
) -> str | None:
    """Return ``HEAD`` hash, ``UNBORN`` for an empty repo, or ``None`` when not in git."""
    try:
        inside = runner(
            ["git", "rev-parse", "--is-inside-work-tree"],
            cwd=project_root,
            timeout=timeout,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if inside.returncode != 0 or inside.stdout.strip() != "true":
        return None
    try:
        completed = runner(
            ["git", "rev-parse", "HEAD"],
            cwd=project_root,
            timeout=timeout,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if completed.returncode == 0:
        head = completed.stdout.strip()
        return head or "UNBORN"
    return "UNBORN"


def _git_diff_bytes(
    project_root: Path,
    *,
    runner: RunFn,
    timeout: float,
    cached: bool,
) -> bytes | None:
    args = ["git", "diff", "--no-ext-diff"]
    if cached:
        args.append("--cached")
    args.extend(["--", *_GIT_DIFF_EXCLUDE_CYCLOPSCTL])
    try:
        if runner is _default_run_fn:
            completed_bytes = run_bytes(args, cwd=str(project_root), timeout=timeout)
            if completed_bytes.returncode != 0:
                return None
            return completed_bytes.stdout
        completed = runner(args, cwd=project_root, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if completed.returncode != 0:
        return None
    if isinstance(completed.stdout, bytes):
        return completed.stdout
    return completed.stdout.encode("utf-8", errors="surrogateescape")


def _untracked_content_lines(
    project_root: Path,
    porcelain_stdout: str,
) -> list[str]:
    lines: list[str] = []
    for raw in porcelain_stdout.splitlines():
        if len(raw) < 4 or not raw.startswith("??"):
            continue
        if _is_orchestrator_state_line(raw):
            continue
        rel = _porcelain_path(raw)
        if rel.startswith(".cyclopsctl/"):
            continue
        file_path = project_root / rel
        if file_path.is_file():
            digest = hashlib.sha256(file_path.read_bytes()).hexdigest()
        else:
            digest = "MISSING"
        lines.append(f"{rel}\0{digest}")
    lines.sort()
    return lines


def capture_worktree_content_digest(
    project_root: Path,
    *,
    run_fn: RunFn | None = None,
    timeout: float = 15.0,
) -> str | None:
    """Snapshot working-tree contents so content edits count even when status is unchanged."""
    runner = run_fn or _default_run_fn
    head = _resolve_head_label(project_root, runner=runner, timeout=timeout)
    if head is None:
        return None
    try:
        status_completed = runner(
            ["git", "status", "--porcelain", "--untracked-files=all"],
            cwd=project_root,
            timeout=timeout,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if status_completed.returncode != 0:
        return None
    status_lines = sorted(
        line
        for line in status_completed.stdout.splitlines()
        if line and not _is_orchestrator_state_line(line)
    )
    status_blob = "\n".join(status_lines)
    diff_worktree = _git_diff_bytes(project_root, runner=runner, timeout=timeout, cached=False)
    diff_cached = _git_diff_bytes(project_root, runner=runner, timeout=timeout, cached=True)
    if diff_worktree is None or diff_cached is None:
        return None
    untracked_lines = _untracked_content_lines(project_root, status_completed.stdout)
    untracked_blob = "\n".join(untracked_lines)
    payload = (
        f"HEAD:{head}\n".encode("utf-8")
        + b"STATUS:\n"
        + status_blob.encode("utf-8", errors="replace")
        + b"\nDIFF_WORKTREE:\n"
        + diff_worktree
        + b"\nDIFF_CACHED:\n"
        + diff_cached
        + b"\nUNTRACKED:\n"
        + untracked_blob.encode("utf-8", errors="replace")
        + b"\n"
    )
    return hashlib.sha256(payload).hexdigest()


def worktree_contents_changed_since(
    project_root: Path,
    before_digest: str | None,
    *,
    run_fn: RunFn | None = None,
) -> bool | None:
    """Return whether file contents differ from ``before_digest``.

    ``None`` means unknown (missing baseline, not git, or git unavailable).
    """
    if before_digest is None:
        return None
    now = capture_worktree_content_digest(project_root, run_fn=run_fn)
    if now is None:
        return None
    return now != before_digest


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
