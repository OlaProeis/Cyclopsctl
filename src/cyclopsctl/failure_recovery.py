"""Catch a failed run, undo paths that run introduced, and let the desk restart it.

This is project-agnostic. It does not edit a task's ``paths`` list or the task
store. A path that was already dirty when the task started is left alone, and
that failure is not restarted.
"""

from __future__ import annotations

import json
import re
import subprocess
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from cyclopsctl.git_summary import RunFn, _default_run_fn
from cyclopsctl.task_commit import commit_baseline_path, read_commit_baseline

FAILURE_RECOVERY_LOG_REL = Path(".cyclopsctl/logs/failure-recovery.jsonl")

_PATH_BREACH = re.compile(
    r"^Task (?P<task>\d+): (?P<worktree>worktree )?path breach: (?P<paths>.+)\s*$",
    re.DOTALL,
)
_BATCH_INCOMPLETE = "parallel batch incomplete"


@dataclass(frozen=True)
class RecoverableFailure:
    """A run failure the desk can repair and restart."""

    kind: str
    task_id: int | None
    paths: tuple[str, ...]
    error_type: str
    reason: str


@dataclass(frozen=True)
class PathRestoreResult:
    """Paths put back to the pre-task tree, and paths left untouched."""

    restored: tuple[str, ...]
    unrestored: tuple[str, ...]


@dataclass(frozen=True)
class RecoveryDecision:
    """Whether ``apply_outcome`` should enqueue a restart."""

    restart: bool
    event: str


def classify_run_failure(error_type: str, reason: str) -> RecoverableFailure | None:
    """Return a recoverable failure, or ``None`` when the desk must stop."""
    kind_name = (error_type or "").strip()
    text = (reason or "").strip()
    match = _PATH_BREACH.match(text)
    if match is not None:
        kind = "worktree_path_breach" if match.group("worktree") else "path_breach"
        return RecoverableFailure(
            kind=kind,
            task_id=int(match.group("task")),
            paths=_split_breach_paths(match.group("paths")),
            error_type=kind_name,
            reason=text,
        )
    if kind_name == "PathBreachError":
        return None
    if kind_name == "ParallelBatchIncompleteError" or text.startswith(_BATCH_INCOMPLETE):
        return RecoverableFailure(
            kind="batch_incomplete",
            task_id=None,
            paths=(),
            error_type=kind_name or "ParallelBatchIncompleteError",
            reason=text,
        )
    return None


def restore_introduced_paths(
    project_root: Path,
    paths: Sequence[str],
    *,
    baseline_porcelain: str,
    run_start_porcelain: str = "",
    run_fn: RunFn | None = None,
    timeout: float = 15.0,
) -> PathRestoreResult:
    """Put breach paths back when this task is what made them dirty.

    A path listed in ``baseline_porcelain`` or ``run_start_porcelain`` was
    already dirty and is not touched. A path the task added is deleted. A path
    the task modified is checked out from ``HEAD``. Paths that escape the
    project root are refused.
    """
    root = project_root.resolve()
    baseline = _index_porcelain(baseline_porcelain)
    run_start = _index_porcelain(run_start_porcelain)
    runner = run_fn or _default_run_fn
    restored: list[str] = []
    unrestored: list[str] = []
    for raw in paths:
        path = _safe_relative(raw)
        if path is None or path in baseline or path in run_start:
            unrestored.append(raw.replace("\\", "/").strip())
            continue
        if _restore_one(root, path, runner=runner, timeout=timeout):
            restored.append(path)
        else:
            unrestored.append(path)
    return PathRestoreResult(restored=tuple(restored), unrestored=tuple(unrestored))


def recover_failed_run(
    desk_dir: Path,
    result: Mapping[str, Any] | None,
    *,
    run_start_porcelain: str = "",
    run_fn: RunFn | None = None,
) -> RecoveryDecision:
    """Repair a failed desk result in the project worktree.

    A path breach restores paths the task introduced, then asks for a restart.
    A worktree breach or a parked parallel batch restarts without editing the
    main worktree. Anything else, including a path that was already dirty, is
    not restarted.
    """
    if not isinstance(result, Mapping):
        return RecoveryDecision(False, "")
    outcome = result.get("outcome")
    if outcome != "failed":
        return RecoveryDecision(False, "")
    error_type = result.get("error_type")
    reason = result.get("reason")
    classified = classify_run_failure(
        error_type if isinstance(error_type, str) else "",
        reason if isinstance(reason, str) else "",
    )
    if classified is None:
        return RecoveryDecision(False, "")
    if classified.kind in {"worktree_path_breach", "batch_incomplete"}:
        event = (
            "worktree path breach; restarting"
            if classified.kind == "worktree_path_breach"
            else "batch stopped early; restarting"
        )
        _log_recovery(
            _project_root(desk_dir),
            action="restart",
            kind=classified.kind,
            task_id=classified.task_id,
            tag=_result_tag(result),
            restored=(),
            unrestored=(),
        )
        return RecoveryDecision(True, event)
    if classified.kind != "path_breach" or not classified.paths:
        return RecoveryDecision(False, "")
    project_root = _project_root(desk_dir)
    if project_root is None:
        return RecoveryDecision(False, "recovery skipped; desk directory is not under .cyclopsctl")
    tag = _result_tag(result)
    baseline = _baseline_text(project_root, tag, classified.task_id)
    effective_run_start = run_start_porcelain or _registration_run_start_porcelain(
        desk_dir,
        result,
    )
    restored = restore_introduced_paths(
        project_root,
        classified.paths,
        baseline_porcelain=baseline,
        run_start_porcelain=effective_run_start,
        run_fn=run_fn,
    )
    if restored.unrestored:
        listed = ", ".join(restored.unrestored)
        _log_recovery(
            project_root,
            action="unrestored",
            kind=classified.kind,
            task_id=classified.task_id,
            tag=tag,
            restored=restored.restored,
            unrestored=restored.unrestored,
        )
        return RecoveryDecision(False, f"could not restore {listed}")
    _log_recovery(
        project_root,
        action="restored",
        kind=classified.kind,
        task_id=classified.task_id,
        tag=tag,
        restored=restored.restored,
        unrestored=(),
    )
    count = len(restored.restored)
    noun = "path" if count == 1 else "paths"
    return RecoveryDecision(True, f"restored {count} {noun}; restarting")


def append_failure_recovery_log(
    project_root: Path,
    *,
    action: str,
    kind: str,
    task_id: int | None,
    tag: str,
    restored: Sequence[str] = (),
    unrestored: Sequence[str] = (),
    timestamp: datetime | None = None,
) -> dict[str, Any]:
    """Append one JSON line under ``.cyclopsctl/logs/failure-recovery.jsonl``."""
    ts = timestamp or datetime.now(timezone.utc)
    record: dict[str, Any] = {
        "action": action,
        "kind": kind,
        "restored": list(restored),
        "tag": tag,
        "task_id": task_id,
        "time": ts.isoformat(),
        "unrestored": list(unrestored),
    }
    path = (project_root.resolve() / FAILURE_RECOVERY_LOG_REL).resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, sort_keys=True) + "\n")
    return record


def _log_recovery(
    project_root: Path | None,
    *,
    action: str,
    kind: str,
    task_id: int | None,
    tag: str,
    restored: Sequence[str],
    unrestored: Sequence[str],
) -> None:
    if project_root is None:
        return
    append_failure_recovery_log(
        project_root,
        action=action,
        kind=kind,
        task_id=task_id,
        tag=tag or "master",
        restored=restored,
        unrestored=unrestored,
    )


def _project_root(desk_dir: Path) -> Path | None:
    resolved = desk_dir.resolve()
    if resolved.name != "desk" or resolved.parent.name != ".cyclopsctl":
        return None
    return resolved.parent.parent


def _result_tag(result: Mapping[str, Any]) -> str:
    tag = result.get("tag")
    if isinstance(tag, str) and tag.strip():
        return tag.strip()
    return ""


def _baseline_text(project_root: Path, tag: str, task_id: int | None) -> str:
    if task_id is None:
        return ""
    path = commit_baseline_path(project_root, tag or None, task_id)
    if not path.is_file():
        return ""
    return read_commit_baseline(path)


def _registration_run_start_porcelain(
    desk_dir: Path,
    result: Mapping[str, Any],
) -> str:
    run_id = result.get("run_id")
    if not isinstance(run_id, str) or not run_id.strip():
        return ""
    reg_path = desk_dir / "runs" / f"{run_id.strip()}.json"
    if not reg_path.is_file():
        return ""
    try:
        payload = json.loads(reg_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    if not isinstance(payload, dict):
        return ""
    text = payload.get("run_start_porcelain")
    return text if isinstance(text, str) else ""


def _split_breach_paths(text: str) -> tuple[str, ...]:
    paths = [part.strip() for part in text.split(",") if part.strip()]
    return tuple(paths)


def _safe_relative(raw: str) -> str | None:
    path = raw.replace("\\", "/").strip().strip("/")
    if not path or path.startswith("/") or ":" in path:
        return None
    parts = path.split("/")
    if any(part in {"", ".."} for part in parts):
        return None
    return path


def _index_porcelain(text: str) -> dict[str, str]:
    indexed: dict[str, str] = {}
    for line in text.splitlines():
        if len(line) < 4:
            continue
        path = line[3:].strip().strip('"')
        if " -> " in path:
            path = path.split(" -> ", 1)[1].strip().strip('"')
        path = path.replace("\\", "/").strip()
        if path:
            indexed[path] = line[:2]
    return indexed


def _inside(root: Path, path: Path) -> bool:
    try:
        path.resolve().relative_to(root)
    except ValueError:
        return False
    return True


def _restore_one(
    root: Path,
    path: str,
    *,
    runner: RunFn,
    timeout: float,
) -> bool:
    target = (root / path).resolve()
    if not _inside(root, target):
        return False
    in_head = _git(runner, root, ["cat-file", "-e", f"HEAD:{path}"], timeout)
    if in_head is not None and in_head.returncode == 0:
        checked = _git(runner, root, ["checkout", "HEAD", "--", path], timeout)
        return checked is not None and checked.returncode == 0
    _git(runner, root, ["reset", "-q", "HEAD", "--", path], timeout)
    if target.is_symlink() or target.is_file():
        target.unlink()
        return True
    return not target.exists()


def _git(
    runner: RunFn,
    root: Path,
    args: list[str],
    timeout: float,
) -> subprocess.CompletedProcess[str] | None:
    try:
        return runner(["git", *args], cwd=root, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired):
        return None
