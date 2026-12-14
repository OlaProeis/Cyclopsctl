"""``[iteration]`` settings for measure / plan caps and timeouts."""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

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
    )