"""Per-tag iteration objective store (``.cyclopsctl/tasks/objectives.json``)."""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

from cyclopsctl.state import write_atomic
from cyclopsctl.tasks.lock import task_store_lock

OBJECTIVES_REL = Path(".cyclopsctl/tasks/objectives.json")
OBJECTIVES_VERSION = 1

ObjectiveDirection = Literal["max", "min"]
ObjectiveStatus = Literal["pending", "running", "done", "stopped"]
ObjectiveReason = Literal[
    "attempts",
    "failures",
    "target",
    "plateau",
    "deadline",
    "planner",
    "operator",
]

_DIRECTIONS = frozenset({"max", "min"})
_STATUSES = frozenset({"pending", "running", "done", "stopped"})
_TERMINAL_STATUSES = frozenset({"done", "stopped"})
_REASONS = frozenset(
    {"attempts", "failures", "target", "plateau", "deadline", "planner", "operator"}
)
_DOCUMENT_KEYS = frozenset({"version", "tags"})
_OBJECTIVE_KEYS = frozenset(
    {
        "measure",
        "check",
        "direction",
        "target",
        "maxAttempts",
        "plateau",
        "maxFailures",
        "deadline",
        "status",
        "reason",
        "barrenPlans",
        "measurements",
        "best",
    }
)
_MEASUREMENT_OK_KEYS = frozenset({"n", "ok", "score", "parts", "log", "at", "tree"})
_MEASUREMENT_FAIL_KEYS = frozenset({"n", "ok", "error", "parts", "log", "at", "tree"})
_BEST_KEYS = frozenset({"n", "score", "tree", "at"})
_MAX_COMMAND_LEN = 400
_MAX_PARTS = 20


class ObjectivesError(Exception):
    """Base error for the iteration objectives store."""


class ObjectivesCorruptError(ObjectivesError):
    """Raised when objectives JSON is invalid or fails schema validation."""


@dataclass
class Measurement:
    """One recorded measure attempt."""

    n: int
    ok: bool
    at: str
    parts: dict[str, int | float | str] = field(default_factory=dict)
    log: str | None = None
    tree: str | None = None
    score: int | float | None = None
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "n": self.n,
            "ok": self.ok,
            "parts": dict(self.parts),
            "log": self.log,
            "at": self.at,
            "tree": self.tree,
        }
        if self.ok:
            payload["score"] = self.score
        else:
            payload["error"] = self.error
        return payload


@dataclass
class BestRecord:
    """Winning measurement pointer."""

    n: int
    score: int | float
    tree: str
    at: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "n": self.n,
            "score": self.score,
            "tree": self.tree,
            "at": self.at,
        }


@dataclass
class IterationObjective:
    """Stored objective for a single tag."""

    measure: str
    direction: ObjectiveDirection
    max_attempts: int
    plateau: int
    max_failures: int
    deadline: str | None
    status: ObjectiveStatus
    reason: ObjectiveReason | None
    barren_plans: int
    measurements: list[Measurement] = field(default_factory=list)
    best: BestRecord | None = None
    check: str | None = None
    target: int | float | None = None

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "measure": self.measure,
            "direction": self.direction,
            "maxAttempts": self.max_attempts,
            "plateau": self.plateau,
            "maxFailures": self.max_failures,
            "deadline": self.deadline,
            "status": self.status,
            "reason": self.reason,
            "barrenPlans": self.barren_plans,
            "measurements": [item.to_dict() for item in self.measurements],
            "best": None if self.best is None else self.best.to_dict(),
        }
        if self.check is not None:
            payload["check"] = self.check
        if self.target is not None:
            payload["target"] = self.target
        return payload

    @classmethod
    def from_dict(cls, data: dict[str, Any], *, tag: str) -> IterationObjective:
        return _objective_from_dict(data, tag=tag)


def resolve_objectives_path(project_root: Path) -> Path:
    """Return ``objectives.json`` under the project root."""
    return (project_root / OBJECTIVES_REL).resolve()


def load_objective(path: Path, tag: str) -> IterationObjective | None:
    """Load the objective for ``tag``.

    A missing file, or a tag with no entry, means there is no objective.
    """
    normalized = _require_tag(tag)
    document = _load_document(path)
    if document is None:
        return None
    return document.get(normalized)


def save_objective(path: Path, tag: str, objective: IterationObjective) -> None:
    """Persist ``objective`` for ``tag`` under the task-store lock.

    Other tags already in the file are kept. The write is atomic.
    """
    normalized = _require_tag(tag)
    validated = IterationObjective.from_dict(objective.to_dict(), tag=normalized)
    with task_store_lock(path):
        document = _load_document(path)
        if document is None:
            document = {}
        document[normalized] = validated
        write_atomic(path, _serialize_document(document))


def _load_document(path: Path) -> dict[str, IterationObjective] | None:
    if not path.is_file():
        return None
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ObjectivesCorruptError(f"unable to read objectives file: {path}") from exc
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ObjectivesCorruptError(
            f"objectives file contains invalid JSON: {path}: {exc}"
        ) from exc
    return _validate_document(data)


def _validate_document(data: Any) -> dict[str, IterationObjective]:
    if not isinstance(data, dict):
        raise ObjectivesCorruptError("objectives document must be a JSON object")
    unknown = set(data) - _DOCUMENT_KEYS
    if unknown:
        names = ", ".join(sorted(unknown))
        raise ObjectivesCorruptError(f"objectives document has unknown keys: {names}")
    version = data.get("version")
    if version != OBJECTIVES_VERSION:
        raise ObjectivesCorruptError(
            f"objectives version must be {OBJECTIVES_VERSION} (got: {version!r})"
        )
    tags = data.get("tags")
    if not isinstance(tags, dict):
        raise ObjectivesCorruptError("objectives tags must be an object")
    by_tag: dict[str, IterationObjective] = {}
    for tag_name, raw_objective in tags.items():
        tag = _require_tag_key(tag_name)
        if not isinstance(raw_objective, dict):
            raise ObjectivesCorruptError(f"tag {tag!r}: objective must be an object")
        by_tag[tag] = IterationObjective.from_dict(raw_objective, tag=tag)
    return by_tag


def _serialize_document(by_tag: dict[str, IterationObjective]) -> str:
    payload = {
        "version": OBJECTIVES_VERSION,
        "tags": {tag: by_tag[tag].to_dict() for tag in sorted(by_tag)},
    }
    return json.dumps(payload, indent=2, sort_keys=True) + "\n"


def _require_tag(tag: str) -> str:
    if not isinstance(tag, str) or not tag.strip():
        raise ObjectivesError("tag name must be a non-empty string")
    return tag.strip()


def _require_tag_key(value: Any) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ObjectivesCorruptError("objectives tag key must be a non-empty string")
    return value.strip()


def _positive_int(value: Any, *, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ObjectivesCorruptError(f"{label} must be an integer >= 1")
    return value


def _non_negative_int(value: Any, *, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ObjectivesCorruptError(f"{label} must be an integer >= 0")
    return value


def _finite_number(value: Any, *, label: str) -> int | float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ObjectivesCorruptError(f"{label} must be a finite number")
    if not math.isfinite(value):
        raise ObjectivesCorruptError(f"{label} must be a finite number")
    return value


def _command(value: Any, *, label: str, required: bool) -> str | None:
    if value is None:
        if required:
            raise ObjectivesCorruptError(f"{label} must be a non-empty string")
        raise ObjectivesCorruptError(f"{label} must be a non-empty string")
    if not isinstance(value, str):
        raise ObjectivesCorruptError(f"{label} must be a non-empty string")
    if not value.strip() or len(value) > _MAX_COMMAND_LEN or "\n" in value or "\r" in value:
        raise ObjectivesCorruptError(
            f"{label} must be a non-empty string of at most {_MAX_COMMAND_LEN} characters with no newline"
        )
    return value


def _aware_instant(value: Any, *, label: str, allow_null: bool) -> str | None:
    if value is None:
        if allow_null:
            return None
        raise ObjectivesCorruptError(f"{label} must be an ISO-8601 instant with a timezone")
    if not isinstance(value, str) or "T" not in value:
        raise ObjectivesCorruptError(f"{label} must be an ISO-8601 instant with a timezone")
    text = value[:-1] + "+00:00" if value.endswith("Z") else value
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError as exc:
        raise ObjectivesCorruptError(
            f"{label} must be an ISO-8601 instant with a timezone"
        ) from exc
    if parsed.tzinfo is None or parsed.tzinfo.utcoffset(parsed) is None:
        raise ObjectivesCorruptError(f"{label} must be an ISO-8601 instant with a timezone")
    return value


def _optional_relative_path(value: Any, *, label: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip() or "\n" in value or "\r" in value:
        raise ObjectivesCorruptError(f"{label} must be a project-relative path or null")
    path = Path(value)
    if path.is_absolute() or ".." in path.parts:
        raise ObjectivesCorruptError(f"{label} must be a project-relative path or null")
    return value


def _parts(value: Any, *, label: str) -> dict[str, int | float | str]:
    if not isinstance(value, dict):
        raise ObjectivesCorruptError(f"{label} must be an object")
    if len(value) > _MAX_PARTS:
        raise ObjectivesCorruptError(f"{label} has more than {_MAX_PARTS} keys")
    out: dict[str, int | float | str] = {}
    for key, raw in value.items():
        if not isinstance(key, str) or not key.strip():
            raise ObjectivesCorruptError(f"{label} keys must be non-empty strings")
        if isinstance(raw, bool) or not isinstance(raw, (int, float, str)):
            raise ObjectivesCorruptError(f"{label}[{key!r}] must be a number or a string")
        if isinstance(raw, float) and not math.isfinite(raw):
            raise ObjectivesCorruptError(f"{label}[{key!r}] must be a finite number or a string")
        out[key] = raw
    return out


def _parse_measurement(data: Any, *, index: int, tag: str) -> Measurement:
    label = f"tag {tag!r} measurements[{index}]"
    if not isinstance(data, dict):
        raise ObjectivesCorruptError(f"{label} must be an object")
    ok = data.get("ok")
    if not isinstance(ok, bool):
        raise ObjectivesCorruptError(f"{label}.ok must be a boolean")
    allowed = _MEASUREMENT_OK_KEYS if ok else _MEASUREMENT_FAIL_KEYS
    unknown = set(data) - allowed
    if unknown:
        names = ", ".join(sorted(unknown))
        raise ObjectivesCorruptError(f"{label} has unknown keys: {names}")
    missing = allowed - set(data)
    if missing:
        names = ", ".join(sorted(missing))
        raise ObjectivesCorruptError(f"{label} is missing keys: {names}")
    n = data.get("n")
    if isinstance(n, bool) or not isinstance(n, int) or n != index:
        raise ObjectivesCorruptError(f"{label}.n must be {index}")
    score: int | float | None = None
    error: str | None = None
    if ok:
        score = _finite_number(data.get("score"), label=f"{label}.score")
    else:
        error_raw = data.get("error")
        if not isinstance(error_raw, str) or not error_raw.strip() or "\n" in error_raw:
            raise ObjectivesCorruptError(f"{label}.error must be a non-empty string")
        error = error_raw
    return Measurement(
        n=n,
        ok=ok,
        score=score,
        error=error,
        parts=_parts(data.get("parts"), label=f"{label}.parts"),
        log=_optional_relative_path(data.get("log"), label=f"{label}.log"),
        at=_aware_instant(data.get("at"), label=f"{label}.at", allow_null=False) or "",
        tree=_optional_commit(data.get("tree"), label=f"{label}.tree", allow_null=True),
    )


def _optional_commit(value: Any, *, label: str, allow_null: bool) -> str | None:
    if value is None:
        if allow_null:
            return None
        raise ObjectivesCorruptError(f"{label} must be a commit sha")
    if not isinstance(value, str) or not value.strip() or any(ch.isspace() for ch in value):
        raise ObjectivesCorruptError(f"{label} must be a commit sha")
    return value


def _parse_best(data: Any, *, tag: str) -> BestRecord | None:
    label = f"tag {tag!r} best"
    if data is None:
        return None
    if not isinstance(data, dict):
        raise ObjectivesCorruptError(f"{label} must be an object or null")
    unknown = set(data) - _BEST_KEYS
    if unknown or set(data) != _BEST_KEYS:
        raise ObjectivesCorruptError(f"{label} must contain n, score, tree, and at")
    n = data.get("n")
    if isinstance(n, bool) or not isinstance(n, int) or n < 0:
        raise ObjectivesCorruptError(f"{label}.n must be an integer >= 0")
    return BestRecord(
        n=n,
        score=_finite_number(data.get("score"), label=f"{label}.score"),
        tree=_optional_commit(data.get("tree"), label=f"{label}.tree", allow_null=False) or "",
        at=_aware_instant(data.get("at"), label=f"{label}.at", allow_null=False) or "",
    )


def _objective_from_dict(data: dict[str, Any], *, tag: str) -> IterationObjective:
    unknown = set(data) - _OBJECTIVE_KEYS
    if unknown:
        names = ", ".join(sorted(unknown))
        raise ObjectivesCorruptError(f"tag {tag!r}: unknown keys: {names}")
    required = _OBJECTIVE_KEYS - {"check", "target"}
    missing = required - set(data)
    if missing:
        names = ", ".join(sorted(missing))
        raise ObjectivesCorruptError(f"tag {tag!r}: missing keys: {names}")
    if "maxFailures" not in data:
        raise ObjectivesCorruptError(f"tag {tag!r}: maxFailures must be an integer >= 1")
    direction = data.get("direction")
    if direction not in _DIRECTIONS:
        raise ObjectivesCorruptError(f"tag {tag!r}: direction must be max or min")
    status = data.get("status")
    if status not in _STATUSES:
        raise ObjectivesCorruptError(
            f"tag {tag!r}: status must be pending, running, done, or stopped"
        )
    reason = data.get("reason")
    if status in _TERMINAL_STATUSES:
        if reason not in _REASONS:
            raise ObjectivesCorruptError(
                f"tag {tag!r}: reason must be a terminal reason when status is {status}"
            )
    elif reason is not None:
        raise ObjectivesCorruptError(f"tag {tag!r}: reason must be null until a terminal status")
    check: str | None = None
    if "check" in data:
        parsed_check = _command(data.get("check"), label=f"tag {tag!r} check", required=False)
        check = parsed_check
    target: int | float | None = None
    if "target" in data:
        target = _finite_number(data.get("target"), label=f"tag {tag!r} target")
    raw_measurements = data.get("measurements")
    if not isinstance(raw_measurements, list):
        raise ObjectivesCorruptError(f"tag {tag!r}: measurements must be a list")
    measurements = [
        _parse_measurement(item, index=index, tag=tag)
        for index, item in enumerate(raw_measurements)
    ]
    return IterationObjective(
        measure=_command(data.get("measure"), label=f"tag {tag!r} measure", required=True) or "",
        direction=direction,
        max_attempts=_positive_int(data.get("maxAttempts"), label=f"tag {tag!r} maxAttempts"),
        plateau=_positive_int(data.get("plateau"), label=f"tag {tag!r} plateau"),
        max_failures=_positive_int(data.get("maxFailures"), label=f"tag {tag!r} maxFailures"),
        deadline=_aware_instant(data.get("deadline"), label=f"tag {tag!r} deadline", allow_null=True),
        status=status,
        reason=reason,
        barren_plans=_non_negative_int(data.get("barrenPlans"), label=f"tag {tag!r} barrenPlans"),
        measurements=measurements,
        best=_parse_best(data.get("best"), tag=tag),
        check=check,
        target=target,
    )

