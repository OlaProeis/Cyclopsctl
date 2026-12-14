"""``.cyclopsctl/desk/queue.json`` schema, load/save, and row helpers."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from cyclopsctl.state import write_atomic

QUEUE_JSON_NAME = "queue.json"

RowStatus = Literal[
    "queued",
    "setup",
    "running",
    "waiting",
    "completed",
    "partial",
    "needs_operator",
    "stopped",
    "skipped",
    "failed",
    "crashed",
]

_ROW_STATUSES = frozenset(
    {
        "queued",
        "setup",
        "running",
        "waiting",
        "completed",
        "partial",
        "needs_operator",
        "stopped",
        "skipped",
        "failed",
        "crashed",
    }
)

CyclesValue = int | Literal["all"]


class DeskQueueError(Exception):
    """Base error for desk queue operations."""


class DeskQueueCorruptError(DeskQueueError):
    """Raised when ``queue.json`` is invalid or fails schema validation."""


@dataclass
class Row:
    id: str
    kind: str
    status: RowStatus
    title: str
    prd: str
    tag: str
    composer_tier: str
    grok_tier: str
    fable_enabled: bool
    cycles: CyclesValue
    prd_sha256: str | None = None
    run_id: str | None = None
    done_at_start: int | None = None
    restarts_used: int = 0
    last_event: str = ""
    restart_done_seen: int | None = None
    last_spawn_at: str | None = None
    immediate_deaths: int = 0
    last_error_type: str = ""
    last_exit_code: int | None = None
    last_failure_fingerprint: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "kind": self.kind,
            "status": self.status,
            "title": self.title,
            "prd": self.prd,
            "prd_sha256": self.prd_sha256,
            "tag": self.tag,
            "composer_tier": self.composer_tier,
            "grok_tier": self.grok_tier,
            "fable_enabled": self.fable_enabled,
            "cycles": self.cycles,
            "run_id": self.run_id,
            "done_at_start": self.done_at_start,
            "restarts_used": self.restarts_used,
            "restart_done_seen": self.restart_done_seen,
            "last_spawn_at": self.last_spawn_at,
            "immediate_deaths": self.immediate_deaths,
            "last_error_type": self.last_error_type,
            "last_exit_code": self.last_exit_code,
            "last_failure_fingerprint": self.last_failure_fingerprint,
            "last_event": self.last_event,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any], *, label: str = "row") -> Row:
        row_id = _require_str(data.get("id"), f"{label}.id")
        status = data.get("status", "queued")
        if status not in _ROW_STATUSES:
            raise DeskQueueCorruptError(
                f"{label}: status must be one of {', '.join(sorted(_ROW_STATUSES))}"
            )
        cycles = _parse_cycles(data.get("cycles"), label=f"{label}.cycles")
        return cls(
            id=row_id,
            kind=_require_str(data.get("kind"), f"{label}.kind"),
            status=status,
            title=_require_str(data.get("title"), f"{label}.title"),
            prd=_require_str(data.get("prd"), f"{label}.prd"),
            prd_sha256=_optional_str(data.get("prd_sha256")),
            tag=_require_str(data.get("tag"), f"{label}.tag"),
            composer_tier=_require_str(data.get("composer_tier"), f"{label}.composer_tier"),
            grok_tier=_require_str(data.get("grok_tier"), f"{label}.grok_tier"),
            fable_enabled=_require_bool(data.get("fable_enabled"), f"{label}.fable_enabled"),
            cycles=cycles,
            run_id=_optional_str(data.get("run_id")),
            done_at_start=_optional_int(data.get("done_at_start"), f"{label}.done_at_start"),
            restarts_used=_require_int(data.get("restarts_used", 0), f"{label}.restarts_used"),
            last_event=_require_str(data.get("last_event", ""), f"{label}.last_event"),
            restart_done_seen=_optional_int(
                data.get("restart_done_seen"), f"{label}.restart_done_seen"
            ),
            last_spawn_at=_optional_str(data.get("last_spawn_at")),
            immediate_deaths=_require_int(
                data.get("immediate_deaths", 0), f"{label}.immediate_deaths"
            ),
            last_error_type=_require_str(
                data.get("last_error_type", ""), f"{label}.last_error_type"
            ),
            last_exit_code=_optional_int(data.get("last_exit_code"), f"{label}.last_exit_code"),
            last_failure_fingerprint=_require_str(
                data.get("last_failure_fingerprint", ""), f"{label}.last_failure_fingerprint"
            ),
        )


@dataclass
class ManualRun:
    run_id: str
    argv: list[str]
    cwd: str
    tag: str
    cycles_requested: CyclesValue
    done_at_start: int | None
    restarts_used: int
    status: RowStatus
    last_event: str = ""
    restart_done_seen: int | None = None
    last_spawn_at: str | None = None
    immediate_deaths: int = 0
    last_error_type: str = ""
    last_exit_code: int | None = None
    last_failure_fingerprint: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "argv": list(self.argv),
            "cwd": self.cwd,
            "tag": self.tag,
            "cycles_requested": self.cycles_requested,
            "done_at_start": self.done_at_start,
            "restarts_used": self.restarts_used,
            "restart_done_seen": self.restart_done_seen,
            "last_spawn_at": self.last_spawn_at,
            "immediate_deaths": self.immediate_deaths,
            "last_error_type": self.last_error_type,
            "last_exit_code": self.last_exit_code,
            "last_failure_fingerprint": self.last_failure_fingerprint,
            "status": self.status,
            "last_event": self.last_event,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any], *, label: str = "manual_run") -> ManualRun:
        status = data.get("status", "queued")
        if status not in _ROW_STATUSES:
            raise DeskQueueCorruptError(
                f"{label}: status must be one of {', '.join(sorted(_ROW_STATUSES))}"
            )
        return cls(
            run_id=_require_str(data.get("run_id"), f"{label}.run_id"),
            argv=_parse_str_list(data.get("argv"), label=f"{label}.argv"),
            cwd=_require_str(data.get("cwd"), f"{label}.cwd"),
            tag=_require_str(data.get("tag"), f"{label}.tag"),
            cycles_requested=_parse_cycles(
                data.get("cycles_requested"), label=f"{label}.cycles_requested"
            ),
            done_at_start=_optional_int(data.get("done_at_start"), f"{label}.done_at_start"),
            restarts_used=_require_int(
                data.get("restarts_used", 0), f"{label}.restarts_used"
            ),
            status=status,
            last_event=_require_str(data.get("last_event", ""), f"{label}.last_event"),
            restart_done_seen=_optional_int(
                data.get("restart_done_seen"), f"{label}.restart_done_seen"
            ),
            last_spawn_at=_optional_str(data.get("last_spawn_at")),
            immediate_deaths=_require_int(
                data.get("immediate_deaths", 0), f"{label}.immediate_deaths"
            ),
            last_error_type=_require_str(
                data.get("last_error_type", ""), f"{label}.last_error_type"
            ),
            last_exit_code=_optional_int(data.get("last_exit_code"), f"{label}.last_exit_code"),
            last_failure_fingerprint=_require_str(
                data.get("last_failure_fingerprint", ""), f"{label}.last_failure_fingerprint"
            ),
        )


@dataclass
class QueueFile:
    version: int = 1
    pipeline: list[str] = field(default_factory=list)
    rows: list[Row] = field(default_factory=list)
    manual_runs: list[ManualRun] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "pipeline": list(self.pipeline),
            "rows": [row.to_dict() for row in self.rows],
            "manual_runs": [run.to_dict() for run in self.manual_runs],
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> QueueFile:
        version = data.get("version", 1)
        if version != 1:
            raise DeskQueueCorruptError(f"queue version must be 1, got {version!r}")
        pipeline = _parse_str_list(data.get("pipeline", []), label="pipeline")
        rows_raw = data.get("rows", [])
        if not isinstance(rows_raw, list):
            raise DeskQueueCorruptError("rows must be a list")
        rows: list[Row] = []
        for index, item in enumerate(rows_raw):
            rows.append(
                Row.from_dict(_require_object(item, f"rows[{index}]"), label=f"rows[{index}]")
            )
        manual_raw = data.get("manual_runs", [])
        if not isinstance(manual_raw, list):
            raise DeskQueueCorruptError("manual_runs must be a list")
        manual_runs: list[ManualRun] = []
        for index, item in enumerate(manual_raw):
            manual_runs.append(
                ManualRun.from_dict(
                    _require_object(item, f"manual_runs[{index}]"),
                    label=f"manual_runs[{index}]",
                )
            )
        return cls(
            version=1,
            pipeline=pipeline,
            rows=rows,
            manual_runs=manual_runs,
        )


def resolve_queue_path(desk_dir: Path) -> Path:
    """Return the ``queue.json`` path under ``desk_dir``."""
    return desk_dir / QUEUE_JSON_NAME


def empty_queue_file() -> QueueFile:
    """Default queue document when no file exists yet."""
    return QueueFile()


def load_queue(desk_dir: Path) -> QueueFile:
    """Load the desk queue; missing file yields an empty v1 document."""
    path = resolve_queue_path(desk_dir)
    if not path.is_file():
        return empty_queue_file()
    data = _read_json_file(path)
    return QueueFile.from_dict(data)


def save_queue(desk_dir: Path, queue: QueueFile) -> None:
    """Persist ``queue`` atomically under ``desk_dir``."""
    path = resolve_queue_path(desk_dir)
    payload = json.dumps(queue.to_dict(), indent=2, sort_keys=True) + "\n"
    write_atomic(path, payload)


def get_row(queue: QueueFile, row_id: str) -> Row | None:
    """Return the row with ``row_id``, or ``None`` when absent."""
    for row in queue.rows:
        if row.id == row_id:
            return row
    return None


def set_row_status(queue: QueueFile, row_id: str, status: RowStatus, last_event: str) -> None:
    """Update a row's ``status`` and ``last_event`` in place."""
    row = get_row(queue, row_id)
    if row is None:
        raise DeskQueueError(f"row {row_id!r} not found")
    row.status = status
    row.last_event = last_event


def set_row_run_id(queue: QueueFile, row_id: str, run_id: str | None) -> None:
    """Assign ``run_id`` on a queue row."""
    row = get_row(queue, row_id)
    if row is None:
        raise DeskQueueError(f"row {row_id!r} not found")
    row.run_id = run_id


def clear_pipeline(queue: QueueFile) -> None:
    """Remove every row id from the in-flight pipeline list."""
    queue.pipeline.clear()


def is_in_pipeline(queue: QueueFile, row_id: str) -> bool:
    """Return whether ``row_id`` is currently listed in ``pipeline``."""
    return row_id in queue.pipeline


def _read_json_file(path: Path) -> dict[str, Any]:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise DeskQueueCorruptError(f"unable to read queue file: {path}") from exc
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise DeskQueueCorruptError(f"invalid JSON in queue file: {path}") from exc
    if not isinstance(data, dict):
        raise DeskQueueCorruptError(f"queue file must be a JSON object: {path}")
    return data


def _parse_cycles(value: Any, *, label: str) -> CyclesValue:
    if value == "all":
        return "all"
    if isinstance(value, int) and not isinstance(value, bool) and value > 0:
        return value
    raise DeskQueueCorruptError(f"{label} must be a positive integer or 'all'")


def _require_object(value: Any, label: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise DeskQueueCorruptError(f"{label} must be an object")
    return value


def _require_str(value: Any, label: str) -> str:
    if not isinstance(value, str):
        raise DeskQueueCorruptError(f"{label} must be a string")
    return value


def _optional_str(value: Any) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise DeskQueueCorruptError("expected a string or null")
    return value


def _require_bool(value: Any, label: str) -> bool:
    if not isinstance(value, bool):
        raise DeskQueueCorruptError(f"{label} must be a boolean")
    return value


def _require_int(value: Any, label: str) -> int:
    if not isinstance(value, int) or isinstance(value, bool):
        raise DeskQueueCorruptError(f"{label} must be an integer")
    return value


def _optional_int(value: Any, label: str) -> int | None:
    if value is None:
        return None
    return _require_int(value, label)


def _parse_str_list(value: Any, *, label: str) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, list):
        raise DeskQueueCorruptError(f"{label} must be a list")
    result: list[str] = []
    for index, item in enumerate(value):
        if not isinstance(item, str):
            raise DeskQueueCorruptError(f"{label}[{index}] must be a string")
        result.append(item)
    return result


__all__ = [
    "CyclesValue",
    "DeskQueueCorruptError",
    "DeskQueueError",
    "ManualRun",
    "QUEUE_JSON_NAME",
    "QueueFile",
    "Row",
    "RowStatus",
    "clear_pipeline",
    "empty_queue_file",
    "get_row",
    "is_in_pipeline",
    "load_queue",
    "resolve_queue_path",
    "save_queue",
    "set_row_run_id",
    "set_row_status",
]