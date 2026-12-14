"""Per-tag iteration objective store (``.cyclopsctl/tasks/objectives.json``)."""

from __future__ import annotations

import json
import math
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from cyclopsctl.state import write_atomic
from cyclopsctl.tasks.lock import task_store_lock

OBJECTIVES_REL = Path(".cyclopsctl/tasks/objectives.json")
OBJECTIVES_VERSION = 1

ObjectiveDirection = Literal["max", "min"]
ObjectiveDomain = Literal["default", "research", "lean"]
MeasurementStrategy = Literal["exploit", "explore", "falsify", "formalize"]
MeasurementFailureKind = Literal[
    "check_timeout",
    "check_nonzero",
    "check_launch_error",
    "screen_timeout",
    "screen_nonzero",
    "screen_launch_error",
    "measure_timeout",
    "measure_nonzero",
    "measure_launch_error",
    "no_score",
    "protected_path",
    "confirm_failed",
]
ObjectiveStatus = Literal["pending", "running", "done", "stopped"]
ObjectiveReason = Literal[
    "attempts",
    "failures",
    "target",
    "budget",
    "plateau",
    "deadline",
    "planner",
    "operator",
    "baseline_timeout",
]

_DIRECTIONS = frozenset({"max", "min"})
_DOMAINS = frozenset({"default", "research", "lean"})
_STRATEGIES = frozenset({"exploit", "explore", "falsify", "formalize"})
_FAILURE_KINDS = frozenset(
    {
        "check_timeout",
        "check_nonzero",
        "check_launch_error",
        "screen_timeout",
        "screen_nonzero",
        "screen_launch_error",
        "measure_timeout",
        "measure_nonzero",
        "measure_launch_error",
        "no_score",
        "protected_path",
        "confirm_failed",
    }
)
_STATUSES = frozenset({"pending", "running", "done", "stopped"})
_TERMINAL_STATUSES = frozenset({"done", "stopped"})
_REASONS = frozenset(
    {
        "attempts",
        "failures",
        "target",
        "budget",
        "plateau",
        "deadline",
        "planner",
        "operator",
        "baseline_timeout",
    }
)
_DOCUMENT_KEYS = frozenset({"version", "tags"})
_OBJECTIVE_KEYS = frozenset(
    {
        "measure",
        "check",
        "screen",
        "direction",
        "target",
        "confirmRuns",
        "minDelta",
        "maxCost",
        "maxAttempts",
        "plateau",
        "maxFailures",
        "deadline",
        "status",
        "reason",
        "barrenPlans",
        "measurements",
        "best",
        "protectedPaths",
        "preservePaths",
        "checkTimeoutSeconds",
        "screenTimeoutSeconds",
        "pivotAfter",
        "domain",
        "baselineTree",
    }
)
_OPTIONAL_OBJECTIVE_KEYS = frozenset(
    {
        "check",
        "target",
        "screen",
        "confirmRuns",
        "minDelta",
        "maxCost",
        "protectedPaths",
        "preservePaths",
        "checkTimeoutSeconds",
        "screenTimeoutSeconds",
        "pivotAfter",
        "domain",
        "baselineTree",
    }
)
_MEASUREMENT_RESEARCH_KEYS = frozenset({"valid", "constraints", "hypothesis", "strategy"})
_MEASUREMENT_TELEMETRY_KEYS = frozenset({"stageDurations"})
_MEASUREMENT_FAIL_DIAGNOSTIC_KEYS = frozenset({"failureKind", "exitCode", "timeoutSeconds"})
_MEASUREMENT_OK_REQUIRED_KEYS = frozenset({"n", "ok", "score", "parts", "log", "at", "tree"})
_MEASUREMENT_OK_KEYS = (
    _MEASUREMENT_OK_REQUIRED_KEYS
    | frozenset({"samples", "cost"})
    | _MEASUREMENT_RESEARCH_KEYS
    | _MEASUREMENT_TELEMETRY_KEYS
)
_MEASUREMENT_FAIL_REQUIRED_KEYS = frozenset({"n", "ok", "error", "parts", "log", "at", "tree"})
_MEASUREMENT_FAIL_KEYS = (
    _MEASUREMENT_FAIL_REQUIRED_KEYS
    | frozenset({"cost"})
    | _MEASUREMENT_RESEARCH_KEYS
    | _MEASUREMENT_TELEMETRY_KEYS
    | _MEASUREMENT_FAIL_DIAGNOSTIC_KEYS
)
_BEST_KEYS = frozenset({"n", "score", "tree", "at"})
_MAX_COMMAND_LEN = 400
_MAX_PARTS = 100
_MAX_STAGE_DURATIONS = 20
_MAX_PATH_GLOBS = 50
_MAX_CONSTRAINTS = 50
_MAX_HYPOTHESIS_LEN = 500
_DRIVE_LETTER_RE = re.compile(r"^[A-Za-z]:")
_FORBIDDEN_PRESERVE_ROOTS = frozenset({".git", ".cyclopsctl"})
_STOP_REASONS: tuple[ObjectiveReason, ...] = (
    "attempts",
    "failures",
    "target",
    "budget",
    "plateau",
    "deadline",
)

Clock = Callable[[], datetime]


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
    samples: list[int | float] | None = None
    cost: float | None = None
    valid: bool = True
    constraints: dict[str, bool] | None = None
    hypothesis: str | None = None
    strategy: MeasurementStrategy | None = None
    failure_kind: MeasurementFailureKind | None = None
    stage_durations: dict[str, float] | None = None
    exit_code: int | None = None
    timeout_seconds: float | None = None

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
            if self.failure_kind is not None:
                payload["failureKind"] = self.failure_kind
            if self.exit_code is not None:
                payload["exitCode"] = self.exit_code
            if self.timeout_seconds is not None:
                payload["timeoutSeconds"] = self.timeout_seconds
        if self.samples is not None:
            payload["samples"] = list(self.samples)
        if self.cost is not None:
            payload["cost"] = self.cost
        if not self.valid:
            payload["valid"] = False
        if self.constraints is not None:
            payload["constraints"] = dict(self.constraints)
        if self.hypothesis is not None:
            payload["hypothesis"] = self.hypothesis
        if self.strategy is not None:
            payload["strategy"] = self.strategy
        if self.stage_durations:
            payload["stageDurations"] = {
                str(k): round(float(v), 2) for k, v in self.stage_durations.items()
            }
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
    screen: str | None = None
    confirm_runs: int = 1
    min_delta: float = 0.0
    max_cost: float | None = None
    protected_paths: list[str] = field(default_factory=list)
    preserve_paths: list[str] = field(default_factory=list)
    check_timeout_seconds: int | None = None
    screen_timeout_seconds: int | None = None
    pivot_after: int | None = None
    domain: ObjectiveDomain = "default"
    baseline_tree: str | None = None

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
        if self.screen is not None:
            payload["screen"] = self.screen
        if self.confirm_runs != 1:
            payload["confirmRuns"] = self.confirm_runs
        if self.min_delta != 0.0:
            payload["minDelta"] = self.min_delta
        if self.max_cost is not None:
            payload["maxCost"] = self.max_cost
        if self.protected_paths:
            payload["protectedPaths"] = list(self.protected_paths)
        if self.preserve_paths:
            payload["preservePaths"] = list(self.preserve_paths)
        if self.check_timeout_seconds is not None:
            payload["checkTimeoutSeconds"] = self.check_timeout_seconds
        if self.screen_timeout_seconds is not None:
            payload["screenTimeoutSeconds"] = self.screen_timeout_seconds
        if self.pivot_after is not None:
            payload["pivotAfter"] = self.pivot_after
        if self.domain != "default":
            payload["domain"] = self.domain
        if self.baseline_tree is not None:
            payload["baselineTree"] = self.baseline_tree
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
        _save_objective_unlocked(path, normalized, validated)


def begin_iteration_measurement(objective: IterationObjective) -> None:
    """Mark the objective running when the first measurement starts."""
    if objective.status == "pending":
        objective.status = "running"


def is_strict_improvement(
    direction: ObjectiveDirection,
    score: int | float,
    best: BestRecord | None,
    *,
    min_delta: float = 0.0,
    valid: bool = True,
) -> bool:
    """True when ``valid`` is True and ``score`` strictly beats ``best`` by more than ``min_delta``."""
    if not valid:
        return False
    if best is None:
        return True
    if direction == "max":
        return score > best.score + min_delta
    return score < best.score - min_delta


def total_cost(measurements: list[Measurement]) -> float:
    """Sum recorded ``cost`` values across all measurements."""
    return float(sum(item.cost for item in measurements if item.cost is not None))


def plateau_streak(measurements: list[Measurement], best: BestRecord | None) -> int:
    """Count ``ok: true`` records after ``best.n``.

    With no ``best``, every successful measurement counts. Failures are skipped
    and do not reset the count.
    """
    if best is None:
        return sum(1 for item in measurements if item.ok)
    return sum(1 for item in measurements if item.ok and item.n > best.n)


def failure_streak(measurements: list[Measurement]) -> int:
    """Count trailing ``ok: false`` records."""
    count = 0
    for item in reversed(measurements):
        if item.ok:
            break
        count += 1
    return count


def target_met(objective: IterationObjective) -> bool:
    """True when ``best`` meets ``target`` after a strict improvement."""
    if objective.target is None or objective.best is None:
        return False
    if objective.direction == "max":
        return objective.best.score >= objective.target
    return objective.best.score <= objective.target


def deadline_reached(deadline: str | None, now: datetime) -> bool:
    """True when ``now`` is at or past an aware ISO-8601 ``deadline``."""
    if deadline is None:
        return False
    instant = datetime.fromisoformat(deadline)
    if instant.tzinfo is None or now.tzinfo is None:
        raise ObjectivesError("deadline comparison requires timezone-aware instants")
    return now >= instant


def matching_stop_reason(
    objective: IterationObjective,
    *,
    now: datetime | None = None,
    clock: Clock | None = None,
    best_improved: bool | None = None,
) -> ObjectiveReason | None:
    """First matching stop reason, or ``None`` when the loop should continue.

    Order is attempts, failures, target, budget, plateau, deadline. The attempt cap
    wins when the same measurement also matches a later rule. ``target`` uses
    ``best`` as already updated. ``clock`` supplies ``now`` for deadline tests.
    """
    if len(objective.measurements) >= objective.max_attempts:
        return "attempts"
    if failure_streak(objective.measurements) >= objective.max_failures:
        return "failures"
    if best_improved and target_met(objective):
        return "target"
    if objective.max_cost is not None and total_cost(objective.measurements) >= objective.max_cost:
        return "budget"
    if plateau_streak(objective.measurements, objective.best) >= objective.plateau:
        return "plateau"
    if objective.deadline is None:
        return None
    moment = now if now is not None else (clock or _utc_now)()
    if deadline_reached(objective.deadline, moment):
        return "deadline"
    return None


def apply_iteration_stop(
    objective: IterationObjective,
    *,
    now: datetime | None = None,
    clock: Clock | None = None,
    best_improved: bool | None = None,
) -> ObjectiveReason | None:
    """Set ``status=done`` and ``reason`` when a stop rule matches.

    Does not call the planner or restore a worktree. A terminal objective is
    left unchanged.
    """
    if objective.status in _TERMINAL_STATUSES:
        return objective.reason
    reason = matching_stop_reason(
        objective,
        now=now,
        clock=clock,
        best_improved=best_improved,
    )
    if reason is None:
        return None
    if reason not in _STOP_REASONS:
        raise ObjectivesError(f"unsupported stop reason: {reason}")
    objective.status = "done"
    objective.reason = reason
    return reason


def apply_iteration_measurement(
    objective: IterationObjective,
    measurement: Measurement,
    *,
    tree: str | None = None,
    now: datetime | None = None,
    clock: Clock | None = None,
) -> bool:
    """Append ``measurement``, update ``best`` on a strict improvement, then stop.

    Returns whether ``best`` was updated. Ties and regressions leave ``best``
    unchanged. For ``ok: true`` improvements, ``tree`` (when given) is stored on
    the measurement and on ``best``; otherwise an existing ``measurement.tree`` or
    prior ``best.tree`` is reused. An improvement with no tree keeps the
    measurement and leaves ``best`` unchanged. Git ref updates and the planner
    are the caller's job. Stop rules run after the record is saved.
    """
    objective.measurements.append(measurement)
    improved = False
    if (
        measurement.ok
        and measurement.valid
        and measurement.score is not None
        and is_strict_improvement(
            objective.direction,
            measurement.score,
            objective.best,
            min_delta=objective.min_delta,
            valid=measurement.valid,
        )
    ):
        if tree is not None:
            measurement.tree = tree
        commit_tree = tree
        if commit_tree is None:
            commit_tree = measurement.tree
        if commit_tree is None and objective.best is not None:
            commit_tree = objective.best.tree
        if commit_tree is None:
            apply_iteration_stop(objective, now=now, clock=clock, best_improved=False)
            return False
        objective.best = BestRecord(
            n=measurement.n,
            score=measurement.score,
            tree=commit_tree,
            at=measurement.at,
        )
        improved = True
    apply_iteration_stop(objective, now=now, clock=clock, best_improved=improved)
    return improved


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def delete_objective(path: Path, tag: str) -> None:
    """Remove ``tag`` from the objectives file under the task-store lock.

    A missing file, or a tag with no entry, is left unchanged. When the tag
    was the only entry, the file is removed.
    """
    normalized = _require_tag(tag)
    with task_store_lock(path):
        _delete_objective_unlocked(path, normalized)


def _save_objective_unlocked(
    path: Path,
    tag: str,
    objective: IterationObjective,
) -> None:
    document = _load_document(path)
    if document is None:
        document = {}
    document[tag] = objective
    write_atomic(path, _serialize_document(document))


def _delete_objective_unlocked(path: Path, tag: str) -> None:
    document = _load_document(path)
    if not document or tag not in document:
        return
    del document[tag]
    if not document:
        path.unlink(missing_ok=True)
        return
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


def _non_negative_finite_number(value: Any, *, label: str) -> float:
    number = _finite_number(value, label=label)
    if number < 0:
        raise ObjectivesCorruptError(f"{label} must be a finite number >= 0")
    return float(number)


def _positive_finite_number(value: Any, *, label: str) -> float:
    number = _finite_number(value, label=label)
    if number <= 0:
        raise ObjectivesCorruptError(f"{label} must be a finite number > 0")
    return float(number)


def _samples(value: Any, *, label: str) -> list[int | float]:
    if not isinstance(value, list) or not value:
        raise ObjectivesCorruptError(f"{label} must be a non-empty list of finite numbers")
    return [_finite_number(item, label=f"{label}[{idx}]") for idx, item in enumerate(value)]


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


def _glob_entry(value: Any, *, label: str) -> str:
    if not isinstance(value, str):
        raise ObjectivesCorruptError(f"{label} must be a non-empty relative POSIX glob string")
    stripped = value.strip()
    if not stripped:
        raise ObjectivesCorruptError(f"{label} must be a non-empty relative POSIX glob string")
    if "\\" in stripped:
        raise ObjectivesCorruptError(f"{label} must use forward slashes, not backslashes")
    if stripped.startswith("/"):
        raise ObjectivesCorruptError(f"{label} must be a relative path (no leading /)")
    if _DRIVE_LETTER_RE.match(stripped):
        raise ObjectivesCorruptError(f"{label} must not include a drive letter")
    if any(part == ".." for part in stripped.split("/")):
        raise ObjectivesCorruptError(f"{label} must not contain '..' segments")
    return stripped


def _preserve_glob_overlaps_forbidden_root(pattern: str) -> bool:
    lowered = pattern.lower()
    for root in _FORBIDDEN_PRESERVE_ROOTS:
        if lowered == root or lowered.startswith(f"{root}/"):
            return True
        if f"/{root}/" in f"/{lowered}/":
            return True
    return False


def _path_glob_list(value: Any, *, label: str, forbid_internal_roots: bool = False) -> list[str]:
    if not isinstance(value, list):
        raise ObjectivesCorruptError(f"{label} must be a list of relative POSIX glob strings")
    if len(value) > _MAX_PATH_GLOBS:
        raise ObjectivesCorruptError(f"{label} has more than {_MAX_PATH_GLOBS} entries")
    result: list[str] = []
    for index, entry in enumerate(value):
        parsed = _glob_entry(entry, label=f"{label}[{index}]")
        if forbid_internal_roots and _preserve_glob_overlaps_forbidden_root(parsed):
            raise ObjectivesCorruptError(
                f"{label}[{index}] must not overlap .git or .cyclopsctl"
            )
        result.append(parsed)
    return result


def _constraints(value: Any, *, label: str) -> dict[str, bool]:
    if not isinstance(value, dict) or not value:
        raise ObjectivesCorruptError(f"{label} must be a non-empty object of boolean values")
    if len(value) > _MAX_CONSTRAINTS:
        raise ObjectivesCorruptError(f"{label} has more than {_MAX_CONSTRAINTS} keys")
    out: dict[str, bool] = {}
    for key, raw in value.items():
        if not isinstance(key, str) or not key.strip():
            raise ObjectivesCorruptError(f"{label} keys must be non-empty strings")
        if not isinstance(raw, bool):
            raise ObjectivesCorruptError(f"{label}[{key!r}] must be a boolean")
        out[key] = raw
    return out


def _hypothesis(value: Any, *, label: str) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > _MAX_HYPOTHESIS_LEN:
        raise ObjectivesCorruptError(
            f"{label} must be a non-empty string of at most {_MAX_HYPOTHESIS_LEN} characters"
        )
    return value


def _domain(value: Any, *, label: str) -> ObjectiveDomain:
    if not isinstance(value, str) or value not in _DOMAINS:
        raise ObjectivesCorruptError(f"{label} must be one of: default, research, lean")
    return value  # type: ignore[return-value]


def _strategy(value: Any, *, label: str) -> MeasurementStrategy:
    if not isinstance(value, str) or value not in _STRATEGIES:
        raise ObjectivesCorruptError(
            f"{label} must be one of: exploit, explore, falsify, formalize"
        )
    return value  # type: ignore[return-value]


def _failure_kind(value: Any, *, label: str) -> MeasurementFailureKind:
    if not isinstance(value, str) or value not in _FAILURE_KINDS:
        allowed = ", ".join(sorted(_FAILURE_KINDS))
        raise ObjectivesCorruptError(f"{label} must be one of: {allowed}")
    return value  # type: ignore[return-value]


def _stage_durations(value: Any, *, label: str) -> dict[str, float]:
    if not isinstance(value, dict) or not value:
        raise ObjectivesCorruptError(f"{label} must be a non-empty object of finite numbers >= 0")
    if len(value) > _MAX_STAGE_DURATIONS:
        raise ObjectivesCorruptError(f"{label} has more than {_MAX_STAGE_DURATIONS} keys")
    out: dict[str, float] = {}
    for key, raw in value.items():
        if not isinstance(key, str) or not key.strip():
            raise ObjectivesCorruptError(f"{label} keys must be non-empty strings")
        out[key] = _non_negative_finite_number(raw, label=f"{label}[{key!r}]")
    return out


def _exit_code(value: Any, *, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ObjectivesCorruptError(f"{label} must be an integer")
    return value


def _parse_measurement(data: Any, *, index: int, tag: str) -> Measurement:
    label = f"tag {tag!r} measurements[{index}]"
    if not isinstance(data, dict):
        raise ObjectivesCorruptError(f"{label} must be an object")
    ok = data.get("ok")
    if not isinstance(ok, bool):
        raise ObjectivesCorruptError(f"{label}.ok must be a boolean")
    allowed = _MEASUREMENT_OK_KEYS if ok else _MEASUREMENT_FAIL_KEYS
    required = _MEASUREMENT_OK_REQUIRED_KEYS if ok else _MEASUREMENT_FAIL_REQUIRED_KEYS
    unknown = set(data) - allowed
    if unknown:
        names = ", ".join(sorted(unknown))
        raise ObjectivesCorruptError(f"{label} has unknown keys: {names}")
    missing = required - set(data)
    if missing:
        names = ", ".join(sorted(missing))
        raise ObjectivesCorruptError(f"{label} is missing keys: {names}")
    n = data.get("n")
    if isinstance(n, bool) or not isinstance(n, int) or n != index:
        raise ObjectivesCorruptError(f"{label}.n must be {index}")
    score: int | float | None = None
    error: str | None = None
    samples: list[int | float] | None = None
    cost: float | None = None
    valid = True
    constraints: dict[str, bool] | None = None
    hypothesis: str | None = None
    strategy: MeasurementStrategy | None = None
    failure_kind: MeasurementFailureKind | None = None
    stage_durations: dict[str, float] | None = None
    exit_code: int | None = None
    timeout_seconds: float | None = None
    if ok:
        score = _finite_number(data.get("score"), label=f"{label}.score")
        if "samples" in data:
            samples = _samples(data.get("samples"), label=f"{label}.samples")
    else:
        error_raw = data.get("error")
        if not isinstance(error_raw, str) or not error_raw.strip() or "\n" in error_raw:
            raise ObjectivesCorruptError(f"{label}.error must be a non-empty string")
        error = error_raw
        if "failureKind" in data:
            failure_kind = _failure_kind(data.get("failureKind"), label=f"{label}.failureKind")
        if "exitCode" in data:
            exit_code = _exit_code(data.get("exitCode"), label=f"{label}.exitCode")
        if "timeoutSeconds" in data:
            timeout_seconds = _positive_finite_number(
                data.get("timeoutSeconds"), label=f"{label}.timeoutSeconds"
            )
    if "cost" in data:
        cost = _non_negative_finite_number(data.get("cost"), label=f"{label}.cost")
    if "valid" in data:
        raw_valid = data.get("valid")
        if not isinstance(raw_valid, bool):
            raise ObjectivesCorruptError(f"{label}.valid must be a boolean")
        valid = raw_valid
    if "constraints" in data:
        constraints = _constraints(data.get("constraints"), label=f"{label}.constraints")
    if "hypothesis" in data:
        hypothesis = _hypothesis(data.get("hypothesis"), label=f"{label}.hypothesis")
    if "strategy" in data:
        strategy = _strategy(data.get("strategy"), label=f"{label}.strategy")
    if "stageDurations" in data:
        stage_durations = _stage_durations(
            data.get("stageDurations"), label=f"{label}.stageDurations"
        )
    return Measurement(
        n=n,
        ok=ok,
        score=score,
        error=error,
        parts=_parts(data.get("parts"), label=f"{label}.parts"),
        log=_optional_relative_path(data.get("log"), label=f"{label}.log"),
        at=_aware_instant(data.get("at"), label=f"{label}.at", allow_null=False) or "",
        tree=_optional_commit(data.get("tree"), label=f"{label}.tree", allow_null=True),
        samples=samples,
        cost=cost,
        valid=valid,
        constraints=constraints,
        hypothesis=hypothesis,
        strategy=strategy,
        failure_kind=failure_kind,
        stage_durations=stage_durations,
        exit_code=exit_code,
        timeout_seconds=timeout_seconds,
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
    required = _OBJECTIVE_KEYS - _OPTIONAL_OBJECTIVE_KEYS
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
    screen: str | None = None
    if "screen" in data:
        screen = _command(data.get("screen"), label=f"tag {tag!r} screen", required=False)
    confirm_runs = 1
    if "confirmRuns" in data:
        confirm_runs = _positive_int(data.get("confirmRuns"), label=f"tag {tag!r} confirmRuns")
    min_delta = 0.0
    if "minDelta" in data:
        min_delta = _non_negative_finite_number(
            data.get("minDelta"), label=f"tag {tag!r} minDelta"
        )
    max_cost: float | None = None
    if "maxCost" in data:
        max_cost = _positive_finite_number(data.get("maxCost"), label=f"tag {tag!r} maxCost")
    protected_paths: list[str] = []
    if "protectedPaths" in data:
        protected_paths = _path_glob_list(
            data.get("protectedPaths"), label=f"tag {tag!r} protectedPaths"
        )
    preserve_paths: list[str] = []
    if "preservePaths" in data:
        preserve_paths = _path_glob_list(
            data.get("preservePaths"),
            label=f"tag {tag!r} preservePaths",
            forbid_internal_roots=True,
        )
    overlap = set(protected_paths) & set(preserve_paths)
    if overlap:
        joined = ", ".join(sorted(overlap))
        raise ObjectivesCorruptError(
            f"tag {tag!r}: protectedPaths and preservePaths share identical pattern(s): {joined}"
        )
    check_timeout_seconds: int | None = None
    if "checkTimeoutSeconds" in data:
        check_timeout_seconds = _positive_int(
            data.get("checkTimeoutSeconds"), label=f"tag {tag!r} checkTimeoutSeconds"
        )
    screen_timeout_seconds: int | None = None
    if "screenTimeoutSeconds" in data:
        screen_timeout_seconds = _positive_int(
            data.get("screenTimeoutSeconds"), label=f"tag {tag!r} screenTimeoutSeconds"
        )
    pivot_after: int | None = None
    if "pivotAfter" in data:
        pivot_after = _positive_int(data.get("pivotAfter"), label=f"tag {tag!r} pivotAfter")
    domain: ObjectiveDomain = "default"
    if "domain" in data:
        domain = _domain(data.get("domain"), label=f"tag {tag!r} domain")
    baseline_tree: str | None = None
    if "baselineTree" in data:
        baseline_tree = _optional_commit(
            data.get("baselineTree"), label=f"tag {tag!r} baselineTree", allow_null=False
        )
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
        screen=screen,
        confirm_runs=confirm_runs,
        min_delta=min_delta,
        max_cost=max_cost,
        protected_paths=protected_paths,
        preserve_paths=preserve_paths,
        check_timeout_seconds=check_timeout_seconds,
        screen_timeout_seconds=screen_timeout_seconds,
        pivot_after=pivot_after,
        domain=domain,
        baseline_tree=baseline_tree,
    )

