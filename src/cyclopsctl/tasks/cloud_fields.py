"""Optional cloud-executor fields on native task records."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from cyclopsctl.tasks.store import TaskStoreValidationError

CLOUD_EXECUTOR = "cloud"

_CLOUD_ONLY_KEYS = ("executorReason", "needsRepo", "resultPath")


def default_result_path(tag: str, task_id: int | str) -> str:
    """Default relative path for a cloud task result file."""
    return f".cyclopsctl/cloud/results/{tag}/{task_id}.md"


def _task_label(record: dict[str, Any]) -> str:
    task_id = record.get("id")
    if task_id is None:
        return "?"
    return str(task_id)


def _validate_result_path(
    raw: Any,
    *,
    project_root: Path,
    task_label: str,
) -> str:
    if not isinstance(raw, str):
        raise TaskStoreValidationError(
            f"task {task_label} resultPath must be a string"
        )
    stripped = raw.strip()
    if not stripped:
        raise TaskStoreValidationError(
            f"task {task_label} resultPath must be a non-empty string"
        )
    if stripped.startswith("/"):
        raise TaskStoreValidationError(
            f"task {task_label} resultPath must be relative to the project root"
        )
    candidate = Path(stripped)
    if candidate.is_absolute():
        raise TaskStoreValidationError(
            f"task {task_label} resultPath must be relative to the project root"
        )
    root = project_root.resolve()
    resolved = (root / stripped).resolve()
    try:
        resolved.relative_to(root)
    except ValueError as exc:
        raise TaskStoreValidationError(
            f"task {task_label} resultPath resolves outside the project root"
        ) from exc
    return stripped


def normalize_cloud_fields(record: dict[str, Any], *, project_root: Path) -> dict[str, Any]:
    """Validate and normalize optional cloud fields on a task record."""
    out = dict(record)
    label = _task_label(record)
    executor_raw = out.get("executor")

    if executor_raw is None:
        for key in _CLOUD_ONLY_KEYS:
            out.pop(key, None)
        out.pop("executor", None)
        return out

    if not isinstance(executor_raw, str):
        raise TaskStoreValidationError(
            f"task {label} executor must be a string"
        )
    executor = executor_raw.strip()
    if executor != CLOUD_EXECUTOR:
        raise TaskStoreValidationError(
            f"task {label} has invalid executor {executor_raw!r}; "
            f"only {CLOUD_EXECUTOR!r} is allowed"
        )
    out["executor"] = CLOUD_EXECUTOR

    reason_raw = out.get("executorReason")
    if reason_raw is None:
        raise TaskStoreValidationError(
            f"task {label} requires non-empty executorReason when executor is set"
        )
    if not isinstance(reason_raw, str):
        raise TaskStoreValidationError(
            f"task {label} executorReason must be a string"
        )
    reason = reason_raw.strip()
    if not reason:
        raise TaskStoreValidationError(
            f"task {label} requires non-empty executorReason when executor is set"
        )
    out["executorReason"] = reason

    out["needsRepo"] = bool(out.get("needsRepo", False))

    if "resultPath" in out and out.get("resultPath") is not None:
        out["resultPath"] = _validate_result_path(
            out["resultPath"],
            project_root=project_root,
            task_label=label,
        )
    else:
        out.pop("resultPath", None)

    return out


def apply_cloud_fields_in_place(record: dict[str, Any], *, project_root: Path) -> None:
    """Validate and merge normalized cloud fields into ``record``."""
    normalized = normalize_cloud_fields(record, project_root=project_root)
    for key in ("executor", *_CLOUD_ONLY_KEYS):
        if key in normalized:
            record[key] = normalized[key]
        else:
            record.pop(key, None)