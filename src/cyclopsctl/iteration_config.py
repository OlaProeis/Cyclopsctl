"""``[iteration]`` settings for measure / plan caps and timeouts."""

from __future__ import annotations

import logging
import math
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Literal

logger = logging.getLogger(__name__)

_DRIVE_LETTER_RE = re.compile(r"^[A-Za-z]:")
_MAX_PATH_GLOBS = 50
_FORBIDDEN_PRESERVE_ROOTS = frozenset({".git", ".cyclopsctl"})
_VALID_DOMAINS = frozenset({"default", "research", "lean"})

DEFAULT_ITERATION_MODEL = "auto"

_ITERATION_KEYS: frozenset[str] = frozenset(
    {
        "max_attempts",
        "plateau",
        "max_failures",
        "max_new_tasks",
        "measure_timeout_seconds",
        "plan_timeout_seconds",
        "model",
        "confirm_runs",
        "min_delta",
        "max_cost",
        "protected_paths",
        "preserve_paths",
        "check_timeout_seconds",
        "screen_timeout_seconds",
        "pivot_after",
        "domain",
    }
)


class IterationConfigError(ValueError):
    """Invalid ``[iteration]`` setting."""


@dataclass(frozen=True)
class IterationConfig:
    """Caps and timeouts for the iteration measure / plan loop."""

    max_attempts: int = 3
    plateau: int = 2
    max_failures: int = 2
    max_new_tasks: int = 3
    measure_timeout_seconds: int = 600
    plan_timeout_seconds: int = 900
    model: str = DEFAULT_ITERATION_MODEL
    confirm_runs: int = 1
    min_delta: float = 0.0
    max_cost: float | None = None
    protected_paths: tuple[str, ...] = ()
    preserve_paths: tuple[str, ...] = ()
    check_timeout_seconds: int | None = None
    screen_timeout_seconds: int | None = None
    pivot_after: int | None = None
    domain: Literal["default", "research", "lean"] = "default"


def _parse_positive_int(key: str, raw: Any) -> int:
    if isinstance(raw, bool):
        raise IterationConfigError(f"iteration.{key} must be an integer")
    try:
        value = int(raw)
    except (TypeError, ValueError) as exc:
        raise IterationConfigError(
            f"iteration.{key} must be an integer (got: {raw!r})"
        ) from exc
    if value < 1:
        raise IterationConfigError(f"iteration.{key} must be >= 1 (got: {value})")
    return value


def _parse_non_negative_float(key: str, raw: Any) -> float:
    if isinstance(raw, bool):
        raise IterationConfigError(f"iteration.{key} must be a float")
    try:
        value = float(raw)
    except (TypeError, ValueError) as exc:
        raise IterationConfigError(
            f"iteration.{key} must be a float >= 0.0 (got: {raw!r})"
        ) from exc
    if not math.isfinite(value):
        raise IterationConfigError(f"iteration.{key} must be a finite float")
    if value < 0.0:
        raise IterationConfigError(f"iteration.{key} must be >= 0.0 (got: {value})")
    return value


def _parse_optional_positive_float(key: str, raw: Any) -> float:
    if isinstance(raw, bool):
        raise IterationConfigError(f"iteration.{key} must be a float")
    try:
        value = float(raw)
    except (TypeError, ValueError) as exc:
        raise IterationConfigError(
            f"iteration.{key} must be a float > 0.0 (got: {raw!r})"
        ) from exc
    if not math.isfinite(value):
        raise IterationConfigError(f"iteration.{key} must be a finite float")
    if value <= 0.0:
        raise IterationConfigError(f"iteration.{key} must be > 0.0 (got: {value})")
    return value


def _parse_optional_positive_int(key: str, raw: Any) -> int | None:
    if raw is None:
        return None
    return _parse_positive_int(key, raw)


def _parse_iteration_glob_entry(key: str, index: int, raw: Any) -> str:
    label = f"iteration.{key}[{index}]"
    if not isinstance(raw, str):
        raise IterationConfigError(f"{label} must be a non-empty relative POSIX glob string")
    value = raw.strip()
    if not value:
        raise IterationConfigError(f"{label} must be a non-empty relative POSIX glob string")
    if "\\" in value:
        raise IterationConfigError(f"{label} must use forward slashes, not backslashes")
    if value.startswith("/"):
        raise IterationConfigError(f"{label} must be a relative path (no leading /)")
    if _DRIVE_LETTER_RE.match(value):
        raise IterationConfigError(f"{label} must not include a drive letter")
    posix = value.replace("\\", "/")
    if any(part == ".." for part in posix.split("/")):
        raise IterationConfigError(f"{label} must not contain '..' segments")
    return posix


def _preserve_glob_overlaps_forbidden_root(pattern: str) -> bool:
    lowered = pattern.replace("\\", "/").lower()
    for root in _FORBIDDEN_PRESERVE_ROOTS:
        if lowered == root or lowered.startswith(f"{root}/"):
            return True
        if f"/{root}/" in f"/{lowered}/":
            return True
    return False


def _parse_path_glob_list(key: str, raw: Any) -> tuple[str, ...]:
    if raw is None:
        return ()
    if not isinstance(raw, list):
        raise IterationConfigError(f"iteration.{key} must be a list")
    if len(raw) > _MAX_PATH_GLOBS:
        raise IterationConfigError(
            f"iteration.{key} must have at most {_MAX_PATH_GLOBS} entries (got: {len(raw)})"
        )
    return tuple(
        _parse_iteration_glob_entry(key, index, entry) for index, entry in enumerate(raw)
    )


def _parse_domain(key: str, raw: Any, *, default: str) -> str:
    if raw is None:
        return default
    if not isinstance(raw, str):
        raise IterationConfigError(
            f"iteration.{key} must be one of: default, research, lean (got: {raw!r})"
        )
    value = raw.strip()
    if value not in _VALID_DOMAINS:
        raise IterationConfigError(
            f"iteration.{key} must be one of: default, research, lean (got: {value!r})"
        )
    return value


def _parse_model(key: str, raw: Any) -> str:
    if not isinstance(raw, str):
        raise IterationConfigError(
            f"iteration.{key} must be a non-empty string (got: {raw!r})"
        )
    value = raw.strip()
    if not value:
        raise IterationConfigError(f"iteration.{key} must be a non-empty string")
    return value


def parse_iteration_config(
    _cli: Mapping[str, Any],
    file_cfg: Mapping[str, Any],
) -> IterationConfig:
    """Parse ``[iteration]``. Missing keys keep the defaults.

    ``_cli`` is reserved for future CLI overrides; only the TOML section is read today.
    """
    section_raw = file_cfg.get("iteration")
    if section_raw is not None and not isinstance(section_raw, dict):
        raise IterationConfigError("iteration section must be a TOML table")
    section: Mapping[str, Any] = section_raw or {}
    unknown = sorted(set(section) - _ITERATION_KEYS)
    if unknown:
        raise IterationConfigError(
            "unknown iteration key(s): " + ", ".join(unknown)
            + "; expected " + ", ".join(sorted(_ITERATION_KEYS))
        )

    defaults = IterationConfig()

    def _pick(key: str) -> Any:
        return section.get(key)

    max_attempts_raw = _pick("max_attempts")
    max_attempts = (
        defaults.max_attempts
        if max_attempts_raw is None
        else _parse_positive_int("max_attempts", max_attempts_raw)
    )

    plateau_raw = _pick("plateau")
    plateau = (
        defaults.plateau if plateau_raw is None else _parse_positive_int("plateau", plateau_raw)
    )

    max_failures_raw = _pick("max_failures")
    max_failures = (
        defaults.max_failures
        if max_failures_raw is None
        else _parse_positive_int("max_failures", max_failures_raw)
    )

    max_new_tasks_raw = _pick("max_new_tasks")
    max_new_tasks = (
        defaults.max_new_tasks
        if max_new_tasks_raw is None
        else _parse_positive_int("max_new_tasks", max_new_tasks_raw)
    )

    measure_timeout_raw = _pick("measure_timeout_seconds")
    measure_timeout_seconds = (
        defaults.measure_timeout_seconds
        if measure_timeout_raw is None
        else _parse_positive_int("measure_timeout_seconds", measure_timeout_raw)
    )

    plan_timeout_raw = _pick("plan_timeout_seconds")
    plan_timeout_seconds = (
        defaults.plan_timeout_seconds
        if plan_timeout_raw is None
        else _parse_positive_int("plan_timeout_seconds", plan_timeout_raw)
    )

    model_raw = _pick("model")
    model = (
        defaults.model if model_raw is None else _parse_model("model", model_raw)
    )

    confirm_runs_raw = _pick("confirm_runs")
    confirm_runs = (
        defaults.confirm_runs
        if confirm_runs_raw is None
        else _parse_positive_int("confirm_runs", confirm_runs_raw)
    )

    min_delta_raw = _pick("min_delta")
    min_delta = (
        defaults.min_delta
        if min_delta_raw is None
        else _parse_non_negative_float("min_delta", min_delta_raw)
    )

    max_cost_raw = _pick("max_cost")
    max_cost = (
        None
        if max_cost_raw is None
        else _parse_optional_positive_float("max_cost", max_cost_raw)
    )

    protected_paths = _parse_path_glob_list("protected_paths", _pick("protected_paths"))
    preserve_paths = _parse_path_glob_list("preserve_paths", _pick("preserve_paths"))
    for index, pattern in enumerate(preserve_paths):
        if _preserve_glob_overlaps_forbidden_root(pattern):
            raise IterationConfigError(
                f"iteration.preserve_paths[{index}] must not overlap .git or .cyclopsctl"
            )
    overlap = set(protected_paths) & set(preserve_paths)
    if overlap:
        joined = ", ".join(sorted(overlap))
        raise IterationConfigError(
            "iteration.protected_paths and iteration.preserve_paths share identical "
            f"pattern(s): {joined}"
        )

    check_timeout_seconds = _parse_optional_positive_int(
        "check_timeout_seconds", _pick("check_timeout_seconds")
    )
    screen_timeout_seconds = _parse_optional_positive_int(
        "screen_timeout_seconds", _pick("screen_timeout_seconds")
    )
    pivot_after = _parse_optional_positive_int("pivot_after", _pick("pivot_after"))
    if pivot_after is not None and pivot_after >= plateau:
        logger.warning(
            "iteration.pivot_after (%s) >= iteration.plateau (%s); "
            "stagnation pivot may not trigger before the plateau stop",
            pivot_after,
            plateau,
        )

    domain = _parse_domain("domain", _pick("domain"), default=defaults.domain)

    return IterationConfig(
        max_attempts=max_attempts,
        plateau=plateau,
        max_failures=max_failures,
        max_new_tasks=max_new_tasks,
        measure_timeout_seconds=measure_timeout_seconds,
        plan_timeout_seconds=plan_timeout_seconds,
        model=model,
        confirm_runs=confirm_runs,
        min_delta=min_delta,
        max_cost=max_cost,
        protected_paths=protected_paths,
        preserve_paths=preserve_paths,
        check_timeout_seconds=check_timeout_seconds,
        screen_timeout_seconds=screen_timeout_seconds,
        pivot_after=pivot_after,
        domain=domain,  # type: ignore[arg-type]
    )