"""Repo-relative task path normalization and validation (parallel PRD track)."""

from __future__ import annotations

import re
from pathlib import Path
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from cyclopsctl.tasks.store import TaskStoreValidationError

_DRIVE_LETTER_RE = re.compile(r"^[A-Za-z]:")

_FORBIDDEN_ROOTS = frozenset({".env", ".cyclopsctl"})


def normalize_prd_text(text: str) -> str:
    """Normalize PRD or excerpt text for substring matching."""
    collapsed = text.replace("\r\n", "\n").replace("\r", "\n")
    lines = [line.rstrip() for line in collapsed.split("\n")]
    return "\n".join(lines)


def _forbidden_path_root(normalized: str) -> bool:
    lowered = normalized.replace("\\", "/").lower()
    if lowered in _FORBIDDEN_ROOTS:
        return True
    for root in _FORBIDDEN_ROOTS:
        if lowered == root or lowered.startswith(f"{root}/"):
            return True
    return False


def validate_normalize_path_entry(
    raw: Any,
    *,
    task_id: str,
    index: int | None = None,
) -> str:
    """Validate one path entry and return a normalized repo-relative path."""
    at = f"paths[{index}]" if index is not None else "path"
    label = f"task {task_id} {at}"
    if not isinstance(raw, str):
        raise TaskStoreValidationError(f"{label} must be a string")
    stripped = raw.strip()
    if not stripped:
        raise TaskStoreValidationError(f"{label} must be a non-empty string")
    if "\\" in stripped:
        raise TaskStoreValidationError(
            f"{label} must use forward slashes, not backslashes"
        )
    if stripped.startswith("/"):
        raise TaskStoreValidationError(f"{label} must be relative to the project root")
    if _DRIVE_LETTER_RE.match(stripped):
        raise TaskStoreValidationError(f"{label} must not include a drive letter")
    candidate = Path(stripped)
    if candidate.is_absolute():
        raise TaskStoreValidationError(f"{label} must be relative to the project root")
    posix = stripped.replace("\\", "/")
    parts = posix.split("/")
    if any(part == ".." for part in parts):
        raise TaskStoreValidationError(f"{label} must not contain '..'")
    if _forbidden_path_root(posix):
        raise TaskStoreValidationError(
            f"{label} must not be .env, .cyclopsctl, or under those directories"
        )
    while posix.endswith("/") and len(posix) > 1:
        posix = posix.rstrip("/")
    if posix.endswith("/"):
        raise TaskStoreValidationError(f"{label} must not end with a trailing slash")
    return posix


def normalize_task_paths(
    raw: Any,
    *,
    task_id: int | str,
    required: bool,
) -> list[str]:
    """Validate and normalize a task ``paths`` array."""
    label = str(task_id)
    if raw is None:
        if required:
            raise TaskStoreValidationError(f"task {label} is missing paths")
        return []
    if not isinstance(raw, list):
        raise TaskStoreValidationError(f"task {label} paths must be a list")
    seen: set[str] = set()
    normalized: list[str] = []
    for index, entry in enumerate(raw):
        path = validate_normalize_path_entry(entry, task_id=label, index=index)
        if path in seen:
            continue
        seen.add(path)
        normalized.append(path)
    return normalized


def paths_overlap(
    a: str | Sequence[str],
    b: str | Sequence[str],
) -> bool:
    """Return whether two path entries or lists share a file or directory prefix."""
    left = (a,) if isinstance(a, str) else tuple(a)
    right = (b,) if isinstance(b, str) else tuple(b)
    return any(_path_entry_overlap(x, y) for x in left for y in right)


def _path_entry_overlap(left: str, right: str) -> bool:
    if left == right:
        return True
    if left.startswith(f"{right}/"):
        return True
    if right.startswith(f"{left}/"):
        return True
    return False


def task_paths_overlap_any(
    paths: Sequence[str],
    other_path_lists: Iterable[Sequence[str]],
) -> bool:
    """Return whether ``paths`` overlaps any path list in ``other_path_lists``."""
    for other in other_path_lists:
        if paths_overlap(paths, other):
            return True
    return False


def is_exclusive(task: Mapping[str, Any]) -> bool:
    """Return whether the task has no path list (missing or empty ``paths``)."""
    raw = task.get("paths")
    if raw is None:
        return True
    if not isinstance(raw, list):
        return False
    return len(raw) == 0