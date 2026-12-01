"""One repair attempt after a local path breach, and the log of what happened."""

from __future__ import annotations

import json
from collections.abc import Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

PATH_REPAIR_LOG_REL = Path(".cyclopsctl/logs/path-repair.jsonl")


def resolve_path_repair_log_path(project_root: Path) -> Path:
    """``.cyclopsctl/logs/path-repair.jsonl`` under *project_root*."""
    return (project_root.resolve() / PATH_REPAIR_LOG_REL).resolve()


def append_path_repair_log(
    project_root: Path,
    *,
    tag: str,
    task_id: int,
    breach_paths: Sequence[str],
    action: str,
    reopened_task_ids: Sequence[int] = (),
    remaining_paths: Sequence[str] = (),
    timestamp: datetime | None = None,
    log_path: Path | None = None,
) -> dict[str, Any]:
    """Append one JSON line for a path-breach repair.

    ``action`` is ``repaired`` when the extra paths were moved back into the
    allowlist, ``reopened`` when a done dependency was set back to
    ``in-progress``, or ``aborted`` when a breach remained.
    """
    if action not in {"repaired", "reopened", "aborted"}:
        raise ValueError(f"path repair action must be repaired, reopened, or aborted (got: {action!r})")
    tag_name = tag.strip()
    if not tag_name:
        raise ValueError("path repair log tag must be a non-empty string")
    ts = timestamp or datetime.now(timezone.utc)
    record: dict[str, Any] = {
        "action": action,
        "breach_paths": list(breach_paths),
        "remaining_paths": list(remaining_paths),
        "reopened_task_ids": list(reopened_task_ids),
        "tag": tag_name,
        "task_id": task_id,
        "time": ts.isoformat(),
    }
    path = log_path or resolve_path_repair_log_path(project_root)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, sort_keys=True) + "\n")
    return record


def render_path_repair_prompt(
    *,
    task_id: int,
    allowed_paths: Sequence[str],
    breach_paths: Sequence[str],
    owned_paths: Sequence[str] = (),
) -> str:
    """Tell the same implementation agent to move stray edits back into ``paths``."""
    lines = [
        "Path breach repair",
        "",
        f"Task {task_id} changed paths outside its allowlist. "
        "Move the work that belongs in this task back into the allowed paths, "
        "and delete or revert the extra files. Do not mark the task done. "
        "Do not edit current-handover-prompt.md or update-handover-prompt.md.",
        "",
        "Allowed paths:",
        *[f"- `{path}`" for path in allowed_paths],
        "",
        "Move these back into the allowed paths:",
        *[f"- `{path}`" for path in breach_paths],
    ]
    if owned_paths:
        lines.extend(
            [
                "",
                "Leave these files alone. They belong to an earlier task, "
                "and cyclopsctl will reopen that task:",
                *[f"- `{path}`" for path in owned_paths],
            ]
        )
    return "\n".join(lines) + "\n"
