"""CLI flags, TOML config, path normalization, and validation."""

from __future__ import annotations

import dataclasses
import math
import os
import re
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, Mapping

from cyclopsctl.budget import BudgetConfig, BudgetConfigError, parse_budget_config
from cyclopsctl.resources import (
    ResourcesConfig,
    ResourcesConfigError,
    parse_resources_config,
)
from cyclopsctl.iteration_config import (
    IterationConfig,
    IterationConfigError,
    parse_iteration_config,
)
from cyclopsctl.verification import (
    VerificationConfig,
    VerificationConfigError,
    parse_verification_config,
)

if TYPE_CHECKING:
    from cyclopsctl.routing import RoutingConfig
    from cyclopsctl.tasks.backend import TaskBackendKind

TaskSource = Literal["handover", "sequential"]
RetryOn = Literal["off", "transient"]

VALID_TASK_SOURCES: frozenset[str] = frozenset({"handover", "sequential"})
DEFAULT_TASK_SOURCE: TaskSource = "handover"


def normalize_task_source(value: str) -> TaskSource:
    """Validate and normalize a task-source setting."""
    normalized = str(value).strip().lower()
    if normalized not in VALID_TASK_SOURCES:
        allowed = ", ".join(sorted(VALID_TASK_SOURCES))
        raise ValueError(
            f"task-source must be one of: {allowed} (got: {value!r})"
        )
    return normalized  # type: ignore[return-value]

if sys.version_info >= (3, 11):
    import tomllib
else:
    import tomli as tomllib  # type: ignore[no-redef]

DEFAULT_COMPLEXITY_REPORT = Path(".cyclopsctl/reports/complexity-report.json")
DEFAULT_CURRENT_HANDOVER = Path("current-handover-prompt.md")
DEFAULT_FIRST_PROMPT = Path("prompts/setup-ai-workflow.md")
DEFAULT_UPDATE_HANDOVER = Path("update-handover-prompt.md")
DEFAULT_AI_CONTEXT = Path("ai-context.md")
DEFAULT_AI_CONTEXT_MAX_CHARS = 100_000
DEFAULT_MODEL = "composer-2.5"
DEFAULT_RETRY_ON: RetryOn = "transient"
DEFAULT_RETRY_MAX_ATTEMPTS = 3
DEFAULT_RETRY_BACKOFF_SECONDS: tuple[int, ...] = (5, 15)
DEFAULT_STATE_FILE = Path(".cyclopsctl/state.json")
DEFAULT_HISTORY_FILE = Path(".cyclopsctl/run-history.json")

class ConfigError(ValueError):
    """Invalid or incomplete cyclopsctl configuration."""


DEFAULT_MEMORY_NUDGE_MIN_COMPLEXITY = 5


@dataclass(frozen=True)
class MemoryConfig:
    """``[memory]`` settings: orchestrator-side memory automation."""

    # After the update phase, if no fact was appended and the task complexity
    # is at least ``nudge_min_complexity``, send one short same-agent
    # follow-up asking for 1-3 durable facts (or NONE).
    nudge: bool = True
    nudge_min_complexity: int = DEFAULT_MEMORY_NUDGE_MIN_COMPLEXITY
    nudge_min_tier: str = "medium"
    # Record runtime observations (budget breaches, drops, fallbacks) as facts.
    auto_runtime_facts: bool = True
    # Allowlisted ai-context.md body size; doctor warns above this (text still sent).
    policy_max_chars: int = 8000
    # One topic file cap (frontmatter included); over this the file is not inlined.
    topic_max_chars: int = 4000
    # How many matching topics a task receives.
    topics_per_task: int = 2
    # Sum of inlined topic bodies attached to a task.
    topics_max_chars: int = 8000
    # End-of-run context review: auto | always | off (always behaves as auto).
    review: str = "auto"
    review_timeout_seconds: int = 600


def _parse_strict_bool(key: str, raw: Any) -> bool:
    """Accept TOML booleans and common string spellings; reject anything else."""
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, str):
        lowered = raw.strip().lower()
        if lowered in {"true", "yes", "on", "1"}:
            return True
        if lowered in {"false", "no", "off", "0", ""}:
            return False
    if isinstance(raw, int) and raw in (0, 1):
        return bool(raw)
    raise ConfigError(f"{key} must be a boolean (got: {raw!r})")


def parse_memory_config(
    cli: Mapping[str, Any],
    file_cfg: Mapping[str, Any],
) -> MemoryConfig:
    """Parse ``[memory]`` with CLI overrides."""
    section_raw = file_cfg.get("memory")
    if section_raw is not None and not isinstance(section_raw, dict):
        raise ConfigError("memory section must be a TOML table")
    section: Mapping[str, Any] = section_raw or {}
    allowed = {
        "nudge",
        "nudge_min_complexity",
        "nudge_min_tier",
        "auto_runtime_facts",
        "policy_max_chars",
        "topic_max_chars",
        "topics_per_task",
        "topics_max_chars",
        "review",
        "review_timeout_seconds",
    }
    unknown = sorted(set(section) - allowed)
    if unknown:
        raise ConfigError(
            "unknown memory key(s): " + ", ".join(unknown)
            + "; expected " + ", ".join(sorted(allowed))
        )

    def _pick_key(key: str) -> Any:
        if cli.get(key) is not None:
            return cli[key]
        return section.get(key)

    defaults = MemoryConfig()
    nudge_raw = _pick_key("nudge")
    nudge = defaults.nudge if nudge_raw is None else _parse_strict_bool("memory.nudge", nudge_raw)
    auto_raw = _pick_key("auto_runtime_facts")
    auto_runtime_facts = (
        defaults.auto_runtime_facts
        if auto_raw is None
        else _parse_strict_bool("memory.auto_runtime_facts", auto_raw)
    )
    min_raw = _pick_key("nudge_min_complexity")
    if min_raw is None:
        nudge_min_complexity = defaults.nudge_min_complexity
    else:
        try:
            nudge_min_complexity = int(min_raw)
        except (TypeError, ValueError) as exc:
            raise ConfigError(
                f"memory.nudge_min_complexity must be an integer 1-10 (got: {min_raw!r})"
            ) from exc
        if not 1 <= nudge_min_complexity <= 10:
            raise ConfigError(
                f"memory.nudge_min_complexity must be between 1 and 10 (got: {nudge_min_complexity})"
            )

    nudge_min_tier_raw = _pick_key("nudge_min_tier")
    if nudge_min_tier_raw is None:
        nudge_min_tier = defaults.nudge_min_tier
    else:
        if not isinstance(nudge_min_tier_raw, str):
            raise ConfigError(
                f"memory.nudge_min_tier must be low, medium, or high (got: {nudge_min_tier_raw!r})"
            )
        nudge_min_tier = nudge_min_tier_raw.strip().lower()
        if nudge_min_tier not in {"low", "medium", "high"}:
            raise ConfigError(
                f"memory.nudge_min_tier must be low, medium, or high (got: {nudge_min_tier_raw!r})"
            )

    def _parse_memory_int_at_least_one(field: str, raw: Any, default: int) -> int:
        if raw is None:
            return default
        key = f"memory.{field}"
        try:
            value = int(raw)
        except (TypeError, ValueError) as exc:
            raise ConfigError(f"{key} must be an integer >= 1 (got: {raw!r})") from exc
        if value < 1:
            raise ConfigError(f"{key} must be at least 1 (got: {value})")
        return value

    policy_max_chars = _parse_memory_int_at_least_one(
        "policy_max_chars", _pick_key("policy_max_chars"), defaults.policy_max_chars
    )
    topic_max_chars = _parse_memory_int_at_least_one(
        "topic_max_chars", _pick_key("topic_max_chars"), defaults.topic_max_chars
    )
    topics_max_chars = _parse_memory_int_at_least_one(
        "topics_max_chars", _pick_key("topics_max_chars"), defaults.topics_max_chars
    )
    review_timeout_seconds = _parse_memory_int_at_least_one(
        "review_timeout_seconds",
        _pick_key("review_timeout_seconds"),
        defaults.review_timeout_seconds,
    )
    topics_raw = _pick_key("topics_per_task")
    if topics_raw is None:
        topics_per_task = defaults.topics_per_task
    else:
        try:
            topics_per_task = int(topics_raw)
        except (TypeError, ValueError) as exc:
            raise ConfigError(
                f"memory.topics_per_task must be an integer 1-5 (got: {topics_raw!r})"
            ) from exc
        if not 1 <= topics_per_task <= 5:
            raise ConfigError(
                f"memory.topics_per_task must be between 1 and 5 (got: {topics_per_task})"
            )
    review_raw = _pick_key("review")
    if review_raw is None:
        review = defaults.review
    else:
        if not isinstance(review_raw, str):
            raise ConfigError(f"memory.review must be auto, always, or off (got: {review_raw!r})")
        review = review_raw.strip().lower()
        if review not in {"auto", "always", "off"}:
            raise ConfigError(f"memory.review must be auto, always, or off (got: {review_raw!r})")

    return MemoryConfig(
        nudge=nudge,
        nudge_min_complexity=nudge_min_complexity,
        nudge_min_tier=nudge_min_tier,
        auto_runtime_facts=auto_runtime_facts,
        policy_max_chars=policy_max_chars,
        topic_max_chars=topic_max_chars,
        topics_per_task=topics_per_task,
        topics_max_chars=topics_max_chars,
        review=review,
        review_timeout_seconds=review_timeout_seconds,
    )


_RECOVERY_KEYS: frozenset[str] = frozenset(
    {
        "enabled",
        "loop_threshold",
        "max_attempts_per_incident",
        "max_attempts_per_run",
        "max_total_attempts_factor",
        "model",
        "timeout_seconds",
    }
)


@dataclass(frozen=True)
class RecoveryConfig:
    """Bounded diagnostic/repair agent settings from ``[recovery]`` in cyclopsctl.toml."""

    enabled: bool = True
    loop_threshold: int = 3
    max_attempts_per_incident: int = 2
    max_attempts_per_run: int = 6
    max_total_attempts_factor: int = 4
    model: str = ""
    timeout_seconds: int = 900


def _parse_recovery_strict_bool(key: str, raw: Any) -> bool:
    if isinstance(raw, bool):
        return raw
    raise ConfigError(f"recovery.{key} must be a boolean (got: {raw!r})")


def _parse_recovery_model(raw: Any) -> str:
    if raw is None:
        return ""
    if not isinstance(raw, str):
        raise ConfigError(f"recovery.model must be a string (got: {raw!r})")
    return raw.strip()


def _parse_recovery_int_in_range(
    key: str,
    raw: Any,
    *,
    default: int,
    minimum: int,
    maximum: int,
) -> int:
    if raw is None:
        return default
    if isinstance(raw, bool):
        raise ConfigError(f"recovery.{key} must be an integer")
    try:
        value = int(raw)
    except (TypeError, ValueError) as exc:
        raise ConfigError(
            f"recovery.{key} must be an integer between {minimum} and {maximum} (got: {raw!r})"
        ) from exc
    if not minimum <= value <= maximum:
        raise ConfigError(
            f"recovery.{key} must be between {minimum} and {maximum} (got: {value})"
        )
    return value


def _parse_recovery_timeout(raw: Any, *, default: int) -> int:
    if raw is None:
        return default
    if isinstance(raw, bool):
        raise ConfigError("recovery.timeout_seconds must be an integer")
    try:
        value = int(raw)
    except (TypeError, ValueError) as exc:
        raise ConfigError(
            f"recovery.timeout_seconds must be an integer >= 30 (got: {raw!r})"
        ) from exc
    if value < 30:
        raise ConfigError(
            f"recovery.timeout_seconds must be at least 30 (got: {value})"
        )
    return value


def parse_recovery_config(
    cli: Mapping[str, Any],
    file_cfg: Mapping[str, Any],
) -> RecoveryConfig:
    """Parse ``[recovery]`` from TOML. CLI overrides are reserved for a later task."""
    del cli
    section_raw = file_cfg.get("recovery")
    if section_raw is not None and not isinstance(section_raw, dict):
        raise ConfigError("recovery section must be a TOML table")
    section: Mapping[str, Any] = section_raw or {}
    unknown = sorted(set(section) - _RECOVERY_KEYS)
    if unknown:
        raise ConfigError(
            "unknown recovery key(s): " + ", ".join(unknown)
            + "; expected " + ", ".join(sorted(_RECOVERY_KEYS))
        )

    defaults = RecoveryConfig()
    enabled_raw = section.get("enabled")
    enabled = (
        defaults.enabled
        if enabled_raw is None
        else _parse_recovery_strict_bool("enabled", enabled_raw)
    )
    loop_threshold = _parse_recovery_int_in_range(
        "loop_threshold",
        section.get("loop_threshold"),
        default=defaults.loop_threshold,
        minimum=1,
        maximum=10,
    )
    max_attempts_per_incident = _parse_recovery_int_in_range(
        "max_attempts_per_incident",
        section.get("max_attempts_per_incident"),
        default=defaults.max_attempts_per_incident,
        minimum=1,
        maximum=5,
    )
    max_attempts_per_run = _parse_recovery_int_in_range(
        "max_attempts_per_run",
        section.get("max_attempts_per_run"),
        default=defaults.max_attempts_per_run,
        minimum=1,
        maximum=20,
    )
    max_total_attempts_factor = _parse_recovery_int_in_range(
        "max_total_attempts_factor",
        section.get("max_total_attempts_factor"),
        default=defaults.max_total_attempts_factor,
        minimum=2,
        maximum=20,
    )
    model_raw = section.get("model")
    model = defaults.model if model_raw is None else _parse_recovery_model(model_raw)
    timeout_seconds = _parse_recovery_timeout(
        section.get("timeout_seconds"),
        default=defaults.timeout_seconds,
    )

    return RecoveryConfig(
        enabled=enabled,
        loop_threshold=loop_threshold,
        max_attempts_per_incident=max_attempts_per_incident,
        max_attempts_per_run=max_attempts_per_run,
        max_total_attempts_factor=max_total_attempts_factor,
        model=model,
        timeout_seconds=timeout_seconds,
    )


_MAINTENANCE_KEYS = frozenset(
    {
        "enabled",
        "max_runs_per_invocation",
        "cooldown_tasks",
        "persistent_red_threshold",
        "slowdown_ratio",
        "slowdown_min_delta_seconds",
        "slowdown_consecutive",
        "chronic_flake_count",
        "model",
        "timeout_seconds",
    }
)


@dataclass(frozen=True)
class MaintenanceConfig:
    """Bounded run-health maintenance settings from ``[maintenance]`` in cyclopsctl.toml."""

    enabled: bool = True
    max_runs_per_invocation: int = 2
    cooldown_tasks: int = 5
    persistent_red_threshold: int = 2
    slowdown_ratio: float = 2.0
    slowdown_min_delta_seconds: int = 120
    slowdown_consecutive: int = 2
    chronic_flake_count: int = 3
    model: str = ""
    timeout_seconds: int = 900


def _parse_maintenance_strict_bool(key: str, raw: Any) -> bool:
    if isinstance(raw, bool):
        return raw
    raise ConfigError(f"maintenance.{key} must be a boolean (got: {raw!r})")


def _parse_maintenance_model(raw: Any) -> str:
    if raw is None:
        return ""
    if not isinstance(raw, str):
        raise ConfigError(f"maintenance.model must be a string (got: {raw!r})")
    return raw.strip()


def _parse_maintenance_int_in_range(
    key: str,
    raw: Any,
    *,
    default: int,
    minimum: int,
    maximum: int,
) -> int:
    if raw is None:
        return default
    if isinstance(raw, bool):
        raise ConfigError(f"maintenance.{key} must be an integer")
    try:
        value = int(raw)
    except (TypeError, ValueError) as exc:
        raise ConfigError(
            f"maintenance.{key} must be an integer between {minimum} and {maximum} (got: {raw!r})"
        ) from exc
    if not minimum <= value <= maximum:
        raise ConfigError(
            f"maintenance.{key} must be between {minimum} and {maximum} (got: {value})"
        )
    return value


def _parse_maintenance_int_at_least(
    key: str,
    raw: Any,
    *,
    default: int,
    minimum: int,
) -> int:
    if raw is None:
        return default
    if isinstance(raw, bool):
        raise ConfigError(f"maintenance.{key} must be an integer")
    try:
        value = int(raw)
    except (TypeError, ValueError) as exc:
        raise ConfigError(
            f"maintenance.{key} must be an integer >= {minimum} (got: {raw!r})"
        ) from exc
    if value < minimum:
        raise ConfigError(
            f"maintenance.{key} must be at least {minimum} (got: {value})"
        )
    return value


def _parse_maintenance_timeout(raw: Any, *, default: int) -> int:
    if raw is None:
        return default
    if isinstance(raw, bool):
        raise ConfigError("maintenance.timeout_seconds must be an integer")
    try:
        value = int(raw)
    except (TypeError, ValueError) as exc:
        raise ConfigError(
            f"maintenance.timeout_seconds must be an integer >= 30 (got: {raw!r})"
        ) from exc
    if value < 30:
        raise ConfigError(
            f"maintenance.timeout_seconds must be at least 30 (got: {value})"
        )
    return value


def _parse_maintenance_slowdown_ratio(raw: Any, *, default: float) -> float:
    if raw is None:
        return default
    if isinstance(raw, bool):
        raise ConfigError("maintenance.slowdown_ratio must be a float")
    try:
        value = float(raw)
    except (TypeError, ValueError) as exc:
        raise ConfigError(
            f"maintenance.slowdown_ratio must be a float between 1.25 and 10.0 (got: {raw!r})"
        ) from exc
    if not math.isfinite(value):
        raise ConfigError("maintenance.slowdown_ratio must be a finite float")
    if not 1.25 <= value <= 10.0:
        raise ConfigError(
            f"maintenance.slowdown_ratio must be between 1.25 and 10.0 (got: {value})"
        )
    return value


def parse_maintenance_config(
    cli: Mapping[str, Any],
    file_cfg: Mapping[str, Any],
) -> MaintenanceConfig:
    """Parse ``[maintenance]`` from TOML. CLI overrides are reserved for a later task."""
    del cli
    section_raw = file_cfg.get("maintenance")
    if section_raw is not None and not isinstance(section_raw, dict):
        raise ConfigError("maintenance section must be a TOML table")
    section: Mapping[str, Any] = section_raw or {}
    unknown = sorted(set(section) - _MAINTENANCE_KEYS)
    if unknown:
        raise ConfigError(
            "unknown maintenance key(s): " + ", ".join(unknown)
            + "; expected " + ", ".join(sorted(_MAINTENANCE_KEYS))
        )

    defaults = MaintenanceConfig()
    enabled_raw = section.get("enabled")
    enabled = (
        defaults.enabled
        if enabled_raw is None
        else _parse_maintenance_strict_bool("enabled", enabled_raw)
    )
    max_runs_per_invocation = _parse_maintenance_int_in_range(
        "max_runs_per_invocation",
        section.get("max_runs_per_invocation"),
        default=defaults.max_runs_per_invocation,
        minimum=1,
        maximum=10,
    )
    cooldown_tasks = _parse_maintenance_int_in_range(
        "cooldown_tasks",
        section.get("cooldown_tasks"),
        default=defaults.cooldown_tasks,
        minimum=0,
        maximum=50,
    )
    persistent_red_threshold = _parse_maintenance_int_in_range(
        "persistent_red_threshold",
        section.get("persistent_red_threshold"),
        default=defaults.persistent_red_threshold,
        minimum=2,
        maximum=10,
    )
    slowdown_ratio = _parse_maintenance_slowdown_ratio(
        section.get("slowdown_ratio"),
        default=defaults.slowdown_ratio,
    )
    slowdown_min_delta_seconds = _parse_maintenance_int_at_least(
        "slowdown_min_delta_seconds",
        section.get("slowdown_min_delta_seconds"),
        default=defaults.slowdown_min_delta_seconds,
        minimum=0,
    )
    slowdown_consecutive = _parse_maintenance_int_in_range(
        "slowdown_consecutive",
        section.get("slowdown_consecutive"),
        default=defaults.slowdown_consecutive,
        minimum=2,
        maximum=10,
    )
    chronic_flake_count = _parse_maintenance_int_in_range(
        "chronic_flake_count",
        section.get("chronic_flake_count"),
        default=defaults.chronic_flake_count,
        minimum=2,
        maximum=4,
    )
    model_raw = section.get("model")
    model = defaults.model if model_raw is None else _parse_maintenance_model(model_raw)
    timeout_seconds = _parse_maintenance_timeout(
        section.get("timeout_seconds"),
        default=defaults.timeout_seconds,
    )

    return MaintenanceConfig(
        enabled=enabled,
        max_runs_per_invocation=max_runs_per_invocation,
        cooldown_tasks=cooldown_tasks,
        persistent_red_threshold=persistent_red_threshold,
        slowdown_ratio=slowdown_ratio,
        slowdown_min_delta_seconds=slowdown_min_delta_seconds,
        slowdown_consecutive=slowdown_consecutive,
        chronic_flake_count=chronic_flake_count,
        model=model,
        timeout_seconds=timeout_seconds,
    )


@dataclass(frozen=True)
class TasksConfig:
    """Task backend and bootstrap model settings from ``[tasks]`` in cyclopsctl.toml."""

    backend: TaskBackendKind = "native"  # type: ignore[assignment]
    parse_model: str = "auto"
    analyze_model: str = "auto"
    max_tasks: int | None = None


def _resolve_task_backend_or_raise(
    cli: Mapping[str, Any],
    file_cfg: Mapping[str, Any],
    *,
    project_root: Path | None,
):
    """Resolve and validate the task backend, mapping errors to ``ConfigError``."""
    from cyclopsctl.tasks.backend import TaskBackendError, resolve_task_backend

    try:
        return resolve_task_backend(cli, file_cfg, project_root=project_root)
    except TaskBackendError as exc:
        raise ConfigError(str(exc)) from exc


def parse_tasks_config(
    cli: Mapping[str, Any],
    file_cfg: Mapping[str, Any],
    *,
    project_root: Path | None = None,
) -> TasksConfig:
    """Parse ``[tasks]`` settings with CLI overrides."""
    from cyclopsctl.tasks.models import (
        DEFAULT_ANALYZE_MODEL,
        DEFAULT_PARSE_MODEL,
    )

    backend = _resolve_task_backend_or_raise(cli, file_cfg, project_root=project_root)

    tasks_section = file_cfg.get("tasks")
    section: Mapping[str, Any] = (
        tasks_section if isinstance(tasks_section, dict) else {}
    )

    def _section_pick(key: str) -> Any:
        if key in cli and cli[key] is not None:
            return cli[key]
        if key in section and section[key] is not None:
            return section[key]
        if key in file_cfg and file_cfg[key] is not None:
            return file_cfg[key]
        return None

    parse_model_raw = _section_pick("parse_model")
    parse_model = (
        str(parse_model_raw).strip()
        if parse_model_raw is not None and str(parse_model_raw).strip()
        else DEFAULT_PARSE_MODEL
    )

    analyze_model_raw = _section_pick("analyze_model")
    analyze_model = (
        str(analyze_model_raw).strip()
        if analyze_model_raw is not None and str(analyze_model_raw).strip()
        else DEFAULT_ANALYZE_MODEL
    )

    max_tasks_raw = _section_pick("max_tasks")
    if max_tasks_raw is None:
        max_tasks_raw = _section_pick("default_num_tasks")
    max_tasks: int | None = None
    if max_tasks_raw is not None:
        try:
            parsed_max = int(max_tasks_raw)
        except (TypeError, ValueError) as exc:
            raise ConfigError(
                f"tasks.max-tasks must be a positive integer (got: {max_tasks_raw!r})"
            ) from exc
        if parsed_max < 1:
            raise ConfigError(
                f"tasks.max-tasks must be at least 1 (got: {parsed_max})"
            )
        max_tasks = parsed_max

    return TasksConfig(
        backend=backend,
        parse_model=parse_model,
        analyze_model=analyze_model,
        max_tasks=max_tasks,
    )


@dataclass(frozen=True)
class PhasesRunConfig:
    """Phase-gate replan settings from ``[phases]`` in cyclopsctl.toml.

  Applies only to tags that have an entry in ``phases.json`` (see ``docs/archive/prd-math.md``).
    """

    replan_on_stuck: bool = True
    max_stuck_replans: int = 3
    max_new_tasks: int = 10
    replan_model: str = "auto"


def parse_phases_run_config(
    cli: Mapping[str, Any],
    file_cfg: Mapping[str, Any],
) -> PhasesRunConfig:
    """Parse ``[phases]`` with CLI overrides."""
    from cyclopsctl.tasks.models import DEFAULT_REPLAN_MODEL

    section_raw = file_cfg.get("phases")
    if section_raw is not None and not isinstance(section_raw, dict):
        raise ConfigError("phases section must be a TOML table")
    section: Mapping[str, Any] = section_raw or {}
    allowed = {"replan_on_stuck", "max_stuck_replans", "max_new_tasks", "replan_model"}
    unknown = sorted(set(section) - allowed)
    if unknown:
        raise ConfigError(
            "unknown phases key(s): " + ", ".join(unknown)
            + "; expected " + ", ".join(sorted(allowed))
        )

    def _pick_key(key: str) -> Any:
        if cli.get(key) is not None:
            return cli[key]
        return section.get(key)

    defaults = PhasesRunConfig()
    replan_on_stuck_raw = _pick_key("replan_on_stuck")
    replan_on_stuck = (
        defaults.replan_on_stuck
        if replan_on_stuck_raw is None
        else _parse_strict_bool("phases.replan_on_stuck", replan_on_stuck_raw)
    )

    max_stuck_raw = _pick_key("max_stuck_replans")
    if max_stuck_raw is None:
        max_stuck_replans = defaults.max_stuck_replans
    else:
        try:
            max_stuck_replans = int(max_stuck_raw)
        except (TypeError, ValueError) as exc:
            raise ConfigError(
                f"phases.max_stuck_replans must be a non-negative integer "
                f"(got: {max_stuck_raw!r})"
            ) from exc
        if max_stuck_replans < 0:
            raise ConfigError(
                f"phases.max_stuck_replans must be non-negative (got: {max_stuck_replans})"
            )

    max_new_raw = _pick_key("max_new_tasks")
    if max_new_raw is None:
        max_new_tasks = defaults.max_new_tasks
    else:
        try:
            max_new_tasks = int(max_new_raw)
        except (TypeError, ValueError) as exc:
            raise ConfigError(
                f"phases.max_new_tasks must be a positive integer (got: {max_new_raw!r})"
            ) from exc
        if max_new_tasks < 1:
            raise ConfigError(
                f"phases.max_new_tasks must be at least 1 (got: {max_new_tasks})"
            )

    replan_model_raw = _pick_key("replan_model")
    replan_model = (
        str(replan_model_raw).strip()
        if replan_model_raw is not None and str(replan_model_raw).strip()
        else DEFAULT_REPLAN_MODEL
    )

    return PhasesRunConfig(
        replan_on_stuck=replan_on_stuck,
        max_stuck_replans=max_stuck_replans,
        max_new_tasks=max_new_tasks,
        replan_model=replan_model,
    )


DEFAULT_DESK_RESTART_BACKOFF_SECONDS: tuple[int, ...] = (5, 15, 30)

_DESK_KEYS: frozenset[str] = frozenset(
    {
        "auto_start",
        "max_restarts_without_progress",
        "restart_backoff_seconds",
        "plain_on_native_crash",
    }
)


@dataclass(frozen=True)
class DeskConfig:
    """Pipeline desk integration settings from ``[desk]`` in cyclopsctl.toml."""

    auto_start: bool = True
    max_restarts_without_progress: int = 3
    restart_backoff_seconds: tuple[int, ...] = DEFAULT_DESK_RESTART_BACKOFF_SECONDS
    plain_on_native_crash: bool = True


def _parse_desk_int_in_range(
    key: str,
    raw: Any,
    *,
    default: int,
    minimum: int,
    maximum: int,
) -> int:
    if raw is None:
        return default
    if isinstance(raw, bool):
        raise ConfigError(f"desk.{key} must be an integer")
    try:
        value = int(raw)
    except (TypeError, ValueError) as exc:
        raise ConfigError(
            f"desk.{key} must be an integer between {minimum} and {maximum} (got: {raw!r})"
        ) from exc
    if not minimum <= value <= maximum:
        raise ConfigError(
            f"desk.{key} must be between {minimum} and {maximum} (got: {value})"
        )
    return value


def _parse_desk_restart_backoff_seconds(
    raw: Any,
    *,
    default: tuple[int, ...],
) -> tuple[int, ...]:
    if raw is None:
        return default
    if isinstance(raw, bool):
        raise ConfigError("desk.restart_backoff_seconds must be a list of integers")
    if isinstance(raw, (list, tuple)):
        values = list(raw)
    else:
        raise ConfigError(
            "desk.restart_backoff_seconds must be a list of integers "
            f"(got: {raw!r})"
        )
    if not values:
        raise ConfigError("desk.restart_backoff_seconds must be non-empty")
    parsed: list[int] = []
    for item in values:
        if isinstance(item, bool):
            raise ConfigError("desk.restart_backoff_seconds must be a list of integers")
        try:
            seconds = int(item)
        except (TypeError, ValueError) as exc:
            raise ConfigError(
                "desk.restart_backoff_seconds values must be integers 0-600 "
                f"(got: {raw!r})"
            ) from exc
        if not 0 <= seconds <= 600:
            raise ConfigError(
                "desk.restart_backoff_seconds values must be between 0 and 600 "
                f"(got: {seconds})"
            )
        parsed.append(seconds)
    return tuple(parsed)


def parse_desk_config(
    cli: Mapping[str, Any],
    file_cfg: Mapping[str, Any],
) -> DeskConfig:
    """Parse ``[desk]`` with CLI overrides."""
    section_raw = file_cfg.get("desk")
    if section_raw is not None and not isinstance(section_raw, dict):
        raise ConfigError("desk section must be a TOML table")
    section: Mapping[str, Any] = section_raw or {}
    unknown = sorted(set(section) - _DESK_KEYS)
    if unknown:
        raise ConfigError(
            "unknown desk key(s): " + ", ".join(unknown)
            + "; expected " + ", ".join(sorted(_DESK_KEYS))
        )

    def _pick_key(key: str) -> Any:
        if cli.get(key) is not None:
            return cli[key]
        return section.get(key)

    defaults = DeskConfig()
    auto_start_raw = _pick_key("auto_start")
    auto_start = (
        defaults.auto_start
        if auto_start_raw is None
        else _parse_strict_bool("desk.auto_start", auto_start_raw)
    )
    max_restarts_raw = _pick_key("max_restarts_without_progress")
    max_restarts_without_progress = _parse_desk_int_in_range(
        "max_restarts_without_progress",
        max_restarts_raw,
        default=defaults.max_restarts_without_progress,
        minimum=1,
        maximum=10,
    )
    backoff_raw = _pick_key("restart_backoff_seconds")
    restart_backoff_seconds = _parse_desk_restart_backoff_seconds(
        backoff_raw,
        default=defaults.restart_backoff_seconds,
    )
    plain_raw = _pick_key("plain_on_native_crash")
    plain_on_native_crash = (
        defaults.plain_on_native_crash
        if plain_raw is None
        else _parse_strict_bool("desk.plain_on_native_crash", plain_raw)
    )
    return DeskConfig(
        auto_start=auto_start,
        max_restarts_without_progress=max_restarts_without_progress,
        restart_backoff_seconds=restart_backoff_seconds,
        plain_on_native_crash=plain_on_native_crash,
    )


_GIT_KEYS: frozenset[str] = frozenset({"commit_per_task", "require_clean_start"})


@dataclass(frozen=True)
class GitConfig:
    """Per-task git automation from ``[git]`` in cyclopsctl.toml."""

    commit_per_task: bool = True
    require_clean_start: bool = False


def parse_git_config(
    cli: Mapping[str, Any],
    file_cfg: Mapping[str, Any],
) -> GitConfig:
    """Parse ``[git]`` with CLI overrides."""
    section_raw = file_cfg.get("git")
    if section_raw is not None and not isinstance(section_raw, dict):
        raise ConfigError("git section must be a TOML table")
    section: Mapping[str, Any] = section_raw or {}
    unknown = sorted(set(section) - _GIT_KEYS)
    if unknown:
        raise ConfigError(
            "unknown git key(s): " + ", ".join(unknown)
            + "; expected " + ", ".join(sorted(_GIT_KEYS))
        )

    def _pick_key(key: str) -> Any:
        if cli.get(key) is not None:
            return cli[key]
        return section.get(key)

    defaults = GitConfig()
    commit_per_task_raw = _pick_key("commit_per_task")
    commit_per_task = (
        defaults.commit_per_task
        if commit_per_task_raw is None
        else _parse_strict_bool("git.commit_per_task", commit_per_task_raw)
    )
    require_clean_start_raw = _pick_key("require_clean_start")
    require_clean_start = (
        defaults.require_clean_start
        if require_clean_start_raw is None
        else _parse_strict_bool("git.require_clean_start", require_clean_start_raw)
    )
    return GitConfig(
        commit_per_task=commit_per_task,
        require_clean_start=require_clean_start,
    )


_PARALLEL_KEYS: frozenset[str] = frozenset({"max_agents"})


@dataclass(frozen=True)
class ParallelConfig:
    """Local parallel agent settings from ``[parallel]`` in cyclopsctl.toml."""

    max_agents: int = 1


def parse_parallel_config(
    cli: Mapping[str, Any],
    file_cfg: Mapping[str, Any],
) -> ParallelConfig:
    """Parse ``[parallel]`` with CLI overrides."""
    section_raw = file_cfg.get("parallel")
    if section_raw is not None and not isinstance(section_raw, dict):
        raise ConfigError("parallel section must be a TOML table")
    section: Mapping[str, Any] = section_raw or {}
    unknown = sorted(set(section) - _PARALLEL_KEYS)
    if unknown:
        raise ConfigError(
            "unknown parallel key(s): " + ", ".join(unknown)
            + "; expected " + ", ".join(sorted(_PARALLEL_KEYS))
        )

    def _pick_key(key: str) -> Any:
        if cli.get(key) is not None:
            return cli[key]
        return section.get(key)

    defaults = ParallelConfig()
    max_agents_raw = _pick_key("max_agents")
    if max_agents_raw is None:
        max_agents = defaults.max_agents
    else:
        try:
            max_agents = int(max_agents_raw)
        except (TypeError, ValueError) as exc:
            raise ConfigError(
                f"parallel.max_agents must be an integer (got: {max_agents_raw!r})"
            ) from exc
        if max_agents not in (1, 2, 3):
            raise ConfigError(
                "parallel.max_agents must be 1, 2, or 3 "
                f"(got: {max_agents})"
            )
    return ParallelConfig(max_agents=max_agents)


_AUDIT_KEYS: frozenset[str] = frozenset(
    {
        "max_slices",
        "files_per_slice",
        "max_file_bytes",
        "max_parallel",
        "worker_timeout_seconds",
        "merge_timeout_seconds",
        "scanner_timeout_seconds",
        "quote_max_lines",
        "worker_model",
        "merge_model",
    }
)

_AUDIT_INT_FIELDS: tuple[str, ...] = (
    "max_slices",
    "files_per_slice",
    "max_file_bytes",
    "max_parallel",
    "worker_timeout_seconds",
    "merge_timeout_seconds",
    "scanner_timeout_seconds",
    "quote_max_lines",
)


@dataclass(frozen=True)
class AuditConfig:
    """Read-only audit command settings from ``[audit]`` in cyclopsctl.toml."""

    max_slices: int = 6
    files_per_slice: int = 15
    max_file_bytes: int = 100_000
    max_parallel: int = 1
    worker_timeout_seconds: int = 900
    merge_timeout_seconds: int = 600
    scanner_timeout_seconds: int = 600
    quote_max_lines: int = 8
    worker_model: str = ""
    merge_model: str = ""

    def validate(self) -> None:
        """Raise :class:`ConfigError` when tuning values are out of range."""
        if self.max_parallel != 1:
            raise ConfigError("max_parallel must be 1")
        for name in _AUDIT_INT_FIELDS:
            if name == "max_parallel":
                continue
            value = getattr(self, name)
            if value <= 0:
                raise ConfigError(f"audit.{name} must be positive (got: {value})")


def parse_audit_config(
    cli: Mapping[str, Any],
    file_cfg: Mapping[str, Any],
) -> AuditConfig:
    """Parse ``[audit]`` from TOML. CLI ``--max-slices`` is applied outside this helper."""
    del cli  # reserved for future audit CLI flags; overrides happen in the CLI layer
    section_raw = file_cfg.get("audit")
    if section_raw is not None and not isinstance(section_raw, dict):
        raise ConfigError("audit section must be a TOML table")
    section: Mapping[str, Any] = section_raw or {}
    unknown = sorted(set(section) - _AUDIT_KEYS)
    if unknown:
        raise ConfigError(
            "unknown audit key(s): " + ", ".join(unknown)
            + "; expected " + ", ".join(sorted(_AUDIT_KEYS))
        )

    defaults = AuditConfig()

    def _parse_int_field(key: str, raw: Any) -> int:
        if raw is None:
            return getattr(defaults, key)
        try:
            value = int(raw)
        except (TypeError, ValueError) as exc:
            raise ConfigError(
                f"audit.{key} must be an integer (got: {raw!r})"
            ) from exc
        return value

    worker_model_raw = section.get("worker_model")
    worker_model = defaults.worker_model if worker_model_raw is None else str(worker_model_raw)
    merge_model_raw = section.get("merge_model")
    merge_model = defaults.merge_model if merge_model_raw is None else str(merge_model_raw)

    return AuditConfig(
        max_slices=_parse_int_field("max_slices", section.get("max_slices")),
        files_per_slice=_parse_int_field("files_per_slice", section.get("files_per_slice")),
        max_file_bytes=_parse_int_field("max_file_bytes", section.get("max_file_bytes")),
        max_parallel=_parse_int_field("max_parallel", section.get("max_parallel")),
        worker_timeout_seconds=_parse_int_field(
            "worker_timeout_seconds", section.get("worker_timeout_seconds")
        ),
        merge_timeout_seconds=_parse_int_field(
            "merge_timeout_seconds", section.get("merge_timeout_seconds")
        ),
        scanner_timeout_seconds=_parse_int_field(
            "scanner_timeout_seconds", section.get("scanner_timeout_seconds")
        ),
        quote_max_lines=_parse_int_field("quote_max_lines", section.get("quote_max_lines")),
        worker_model=worker_model,
        merge_model=merge_model,
    )


_CLOUD_KEYS: frozenset[str] = frozenset(
    {"enabled", "mark_tasks", "max_tasks", "model", "timeout_seconds", "poll_seconds"}
)


@dataclass(frozen=True)
class CloudConfig:
    """Cursor cloud agent executor settings from ``[cloud]`` in cyclopsctl.toml."""

    enabled: bool = False
    mark_tasks: bool = True
    max_tasks: int = 5
    model: str = ""
    timeout_seconds: int = 3600
    poll_seconds: int = 15
    # True when ``[cloud] enabled`` was present in the file or CLI. An omitted
    # key stays false until the operator agrees to cloud tasks.
    enabled_specified: bool = False

    def is_configured(self) -> bool:
        """True when the cloud executor is enabled (``CURSOR_API_KEY`` is separate)."""
        return self.enabled


def parse_cloud_config(
    cli: Mapping[str, Any],
    file_cfg: Mapping[str, Any],
) -> CloudConfig:
    """Parse ``[cloud]`` with CLI overrides."""
    section_raw = file_cfg.get("cloud")
    if section_raw is not None and not isinstance(section_raw, dict):
        raise ConfigError("cloud section must be a TOML table")
    section: Mapping[str, Any] = section_raw or {}
    unknown = sorted(set(section) - _CLOUD_KEYS)
    if unknown:
        raise ConfigError(
            "unknown cloud key(s): " + ", ".join(unknown)
            + "; expected " + ", ".join(sorted(_CLOUD_KEYS))
        )

    def _pick_key(key: str) -> Any:
        if cli.get(key) is not None:
            return cli[key]
        return section.get(key)

    def _parse_bool_key(key: str, raw: Any) -> bool:
        if isinstance(raw, bool):
            return raw
        raise ConfigError(f"cloud.{key} must be a boolean (got: {raw!r})")

    defaults = CloudConfig()

    enabled_raw = _pick_key("enabled")
    enabled = defaults.enabled if enabled_raw is None else _parse_bool_key("enabled", enabled_raw)

    mark_tasks_raw = _pick_key("mark_tasks")
    mark_tasks = (
        defaults.mark_tasks
        if mark_tasks_raw is None
        else _parse_bool_key("mark_tasks", mark_tasks_raw)
    )

    max_tasks_raw = _pick_key("max_tasks")
    if max_tasks_raw is None:
        max_tasks = defaults.max_tasks
    else:
        try:
            max_tasks = int(max_tasks_raw)
        except (TypeError, ValueError) as exc:
            raise ConfigError(
                f"cloud.max_tasks must be a non-negative integer (got: {max_tasks_raw!r})"
            ) from exc
        if max_tasks < 0:
            raise ConfigError(f"cloud.max_tasks must be non-negative (got: {max_tasks})")

    model_raw = _pick_key("model")
    model = defaults.model if model_raw is None else str(model_raw)

    timeout_raw = _pick_key("timeout_seconds")
    if timeout_raw is None:
        timeout_seconds = defaults.timeout_seconds
    else:
        try:
            timeout_seconds = int(timeout_raw)
        except (TypeError, ValueError) as exc:
            raise ConfigError(
                f"cloud.timeout_seconds must be a positive integer (got: {timeout_raw!r})"
            ) from exc
        if timeout_seconds <= 0:
            raise ConfigError(
                f"cloud.timeout_seconds must be positive (got: {timeout_seconds})"
            )

    poll_raw = _pick_key("poll_seconds")
    if poll_raw is None:
        poll_seconds = defaults.poll_seconds
    else:
        try:
            poll_seconds = int(poll_raw)
        except (TypeError, ValueError) as exc:
            raise ConfigError(
                f"cloud.poll_seconds must be a positive integer (got: {poll_raw!r})"
            ) from exc
        if poll_seconds <= 0:
            raise ConfigError(f"cloud.poll_seconds must be positive (got: {poll_seconds})")

    return CloudConfig(
        enabled=enabled,
        mark_tasks=mark_tasks,
        max_tasks=max_tasks,
        model=model,
        timeout_seconds=timeout_seconds,
        poll_seconds=poll_seconds,
        enabled_specified=enabled_raw is not None,
    )


_CLOUD_HEADER_RE = re.compile(r"(?m)^\[cloud\][ \t]*\r?$")
_CLOUD_ENABLED_RE = re.compile(
    r"(?m)^([ \t]*)enabled[ \t]*=[ \t]*(true|false)[ \t]*(?:#.*)?\r?$"
)


def cloud_enabled_in_toml(text: str) -> bool | None:
    """Return ``[cloud] enabled`` when the key is in that table, else ``None``."""
    match = _CLOUD_HEADER_RE.search(text)
    if match is None:
        return None
    rest = text[match.end() :]
    next_table = re.search(r"(?m)^\[", rest)
    body = rest[: next_table.start()] if next_table is not None else rest
    found = _CLOUD_ENABLED_RE.search(body)
    if found is None:
        return None
    return found.group(2) == "true"


def toml_with_cloud_enabled(text: str, *, enabled: bool = True) -> str:
    """Return ``text`` with ``[cloud] enabled`` set, adding the table when absent."""
    value = "true" if enabled else "false"
    match = _CLOUD_HEADER_RE.search(text)
    if match is None:
        suffix = "" if text.endswith("\n") or text == "" else "\n"
        spacer = "\n" if text.strip() else ""
        return f"{text}{suffix}{spacer}[cloud]\nenabled = {value}\n"
    rest = text[match.end() :]
    next_table = re.search(r"(?m)^\[", rest)
    body_end = match.end() + next_table.start() if next_table is not None else len(text)
    body = text[match.end() : body_end]
    if _CLOUD_ENABLED_RE.search(body):
        body = _CLOUD_ENABLED_RE.sub(rf"\1enabled = {value}", body, count=1)
    else:
        body = f"\nenabled = {value}" + (body if body.startswith("\n") else f"\n{body}")
    return text[: match.end()] + body + text[body_end:]


def persist_cloud_enabled(
    config_path: Path | None,
    *,
    enabled: bool = True,
    only_if_omitted: bool = False,
) -> bool:
    """Write ``[cloud] enabled`` into ``config_path``. Return whether the file changed.

    ``only_if_omitted`` leaves an explicit true or false value alone, so a
    pause (``enabled = false``) survives a later run.
    """
    if config_path is None or not config_path.is_file():
        return False
    text = config_path.read_text(encoding="utf-8")
    if only_if_omitted and cloud_enabled_in_toml(text) is not None:
        return False
    updated = toml_with_cloud_enabled(text, enabled=enabled)
    if updated == text:
        return False
    config_path.write_text(updated, encoding="utf-8")
    return True


@dataclass(frozen=True)
class DoctorConfig:
    """Validated runtime configuration for ``cyclopsctl doctor``."""

    project_root: Path
    current_handover: Path
    complexity_report: Path
    task_backend: TaskBackendKind = "native"  # type: ignore[assignment]
    tag: str | None = None
    plain: bool = False
    fix: bool = False
    state_file: Path | None = None
    resources_configured: bool = False
    cloud: CloudConfig = CloudConfig()


@dataclass(frozen=True)
class LaunchConfig:
    """Validated runtime configuration for ``cyclopsctl launch``."""

    project_root: Path
    first_prompt: Path
    current_handover: Path
    update_handover: Path
    complexity_report: Path
    ai_context: Path
    config_path: Path | None = None
    task_backend: TaskBackendKind = "native"  # type: ignore[assignment]
    tag: str | None = None
    plain: bool = False
    state_file: Path | None = None
    history_file: Path | None = None


@dataclass(frozen=True)
class StatusConfig:
    """Validated runtime configuration for ``cyclopsctl status``."""

    project_root: Path
    state_file: Path | None = None
    history_file: Path | None = None


@dataclass(frozen=True)
class CyclopsctlConfig:
    """Validated runtime configuration for ``cyclopsctl run``."""

    project_root: Path
    cycles: int
    first_prompt: Path
    current_handover: Path
    update_handover: Path
    complexity_report: Path
    ai_context: Path
    require_ai_context: bool = False
    ai_context_max_chars: int | None = DEFAULT_AI_CONTEXT_MAX_CHARS
    tag: str | None = None
    default_model: str = DEFAULT_MODEL
    strict_handover: bool = False
    task_source: TaskSource = DEFAULT_TASK_SOURCE
    pinned_task_id: int | None = None
    plain: bool = False
    retry_on: RetryOn = DEFAULT_RETRY_ON
    retry_max_attempts: int = DEFAULT_RETRY_MAX_ATTEMPTS
    retry_backoff_seconds: tuple[int, ...] = DEFAULT_RETRY_BACKOFF_SECONDS
    state_file: Path | None = None
    history_file: Path | None = None
    fresh: bool = False
    resume: bool = False
    dry_run: bool = False
    git_summary: bool = False
    export_transcript_dir: Path | None = None
    cycle_log: Path | None = None
    routing: RoutingConfig | None = None
    task_backend: TaskBackendKind = "native"  # type: ignore[assignment]
    budget: BudgetConfig = BudgetConfig()
    resources: ResourcesConfig = ResourcesConfig()
    memory: MemoryConfig = MemoryConfig()
    verification: VerificationConfig = VerificationConfig()
    iteration: IterationConfig = IterationConfig()
    phases: PhasesRunConfig = PhasesRunConfig()
    cloud: CloudConfig = CloudConfig()
    desk: DeskConfig = field(default_factory=DeskConfig)
    git: GitConfig = field(default_factory=GitConfig)
    parallel: ParallelConfig = field(default_factory=ParallelConfig)
    recovery: RecoveryConfig = field(default_factory=RecoveryConfig)
    maintenance: MaintenanceConfig = field(default_factory=MaintenanceConfig)
    # The TOML file the settings came from (explicit --config or discovered
    # ``<project-root>/cyclopsctl.toml``); ``None`` when defaults only.
    config_path: Path | None = None

    @property
    def retry_transient_enabled(self) -> bool:
        return self.retry_on == "transient"

    def first_prompt_text(self) -> str:
        return self.first_prompt.read_text(encoding="utf-8")

    def current_handover_text(self) -> str:
        return self.current_handover.read_text(encoding="utf-8")

    def update_handover_text(self) -> str:
        return self.update_handover.read_text(encoding="utf-8")


def _read_toml(path: Path) -> dict[str, Any]:
    if not path.is_file():
        raise ConfigError(f"Config file not found: {path}")
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"Invalid TOML in {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise ConfigError(f"Config file must be a TOML table: {path}")
    return data


def load_config_file(path: Path | None) -> dict[str, Any]:
    """Load ``cyclopsctl.toml`` (or path given by ``--config``)."""
    if path is None:
        return {}
    return _read_toml(path.resolve())


DEFAULT_CONFIG_FILENAME = "cyclopsctl.toml"


def discover_config_path(
    config_path: Path | None,
    project_root: Path | None,
) -> Path | None:
    """Explicit ``--config`` wins; otherwise ``<project-root>/cyclopsctl.toml`` if present.

    ``init`` writes that file into the project root, so reading it by default
    is what every operator expects; before this, every ``[resources]`` /
    ``[verification]`` / ``[routing]`` setting was silently ignored unless the
    exact path was passed on every command.
    """
    if config_path is not None:
        return config_path
    root = resolve_project_root(Path(project_root) if project_root is not None else None)
    candidate = root / DEFAULT_CONFIG_FILENAME
    return candidate if candidate.is_file() else None


def load_effective_config(
    path: Path | None,
    profile: str | None = None,
) -> dict[str, Any]:
    """Load TOML and merge base settings with an optional named profile."""
    from cyclopsctl.profiles import ProfileError, merge_effective_file_config

    if profile is not None and path is None:
        raise ConfigError(
            "Cannot use --profile without a config file "
            f"(pass --config or add {DEFAULT_CONFIG_FILENAME} to the project root)"
        )
    raw = load_config_file(path)
    try:
        return merge_effective_file_config(raw, profile)
    except ProfileError as exc:
        raise ConfigError(str(exc)) from exc


def _pick(
    key: str,
    cli: Mapping[str, Any],
    file_cfg: Mapping[str, Any],
) -> Any:
    if key in cli and cli[key] is not None:
        return cli[key]
    if key in file_cfg and file_cfg[key] is not None:
        return file_cfg[key]
    return None


def resolve_project_root(value: Path | None) -> Path:
    """Resolve project root from CLI/TOML; default to the current working directory."""
    if value is None:
        return Path.cwd().resolve()
    return Path(value).expanduser().resolve()


def _same_directory(left: Path, right: Path) -> bool:
    return os.path.normcase(str(left.resolve())) == os.path.normcase(str(right.resolve()))


_TOP_LEVEL_PROJECT_ROOT = re.compile(r"^project_root\s*=\s*\S")


def _relocated_project_root(
    config_path: Path | None,
    file_cfg: Mapping[str, Any],
    cli_project_root: Path | None,
) -> tuple[Path, Path] | None:
    """Return ``(recorded, config_dir)`` when ``project_root`` no longer matches the file.

    An explicit ``--project-root`` is left alone. A config file that lives outside
    the working directory and still points at a real directory is left alone too:
    that is a toml stored somewhere other than the checkout it describes.
    """
    if cli_project_root is not None or config_path is None:
        return None
    path = config_path.expanduser().resolve()
    if path.name != DEFAULT_CONFIG_FILENAME or not path.is_file():
        return None
    raw = file_cfg.get("project_root")
    if raw is None or not str(raw).strip():
        return None
    recorded = resolve_project_root(Path(str(raw)))
    config_dir = path.parent
    if _same_directory(recorded, config_dir):
        return None
    cwd = Path.cwd().resolve()
    if recorded.is_dir() and not _same_directory(config_dir, cwd):
        return None
    return recorded, config_dir


def _format_toml_string(value: str) -> str:
    escaped = value.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def _rewrite_top_level_project_root(path: Path, project_root: Path) -> None:
    """Replace the root-table ``project_root`` assignment, preserving the rest of the file."""
    text = path.read_text(encoding="utf-8")
    newline = "\r\n" if "\r\n" in text else "\n"
    replacement = f"project_root = {_format_toml_string(project_root.as_posix())}"
    in_root = True
    replaced = False
    rewritten: list[str] = []
    for line in text.splitlines():
        stripped = line.strip()
        if in_root and stripped.startswith("[") and not stripped.startswith("#"):
            in_root = False
        if in_root and not replaced and _TOP_LEVEL_PROJECT_ROOT.match(stripped):
            rewritten.append(replacement)
            replaced = True
            continue
        rewritten.append(line)
    if not replaced:
        raise ConfigError(
            f"{path.name} has no single top-level project_root assignment to update. "
            f"Set project_root to {project_root}."
        )
    body = newline.join(rewritten)
    if text.endswith(("\n", "\r\n")):
        body += newline
    path.write_text(body, encoding="utf-8")


def _confirm_project_root_update(prompt: str) -> bool:
    try:
        answer = input(prompt).strip().lower()
    except EOFError:
        return False
    return answer in {"y", "yes"}


def reconcile_relocated_project_root(
    config_path: Path | None,
    file_cfg: dict[str, Any],
    cli_project_root: Path | None,
    *,
    assume_yes: bool = False,
    stdin_is_tty: bool | None = None,
    confirm: Callable[[str], bool] | None = None,
) -> None:
    """Ask to retarget ``project_root`` after the project directory is moved or renamed.

    The recorded path is updated to the directory that contains ``cyclopsctl.toml``.
    ``--yes`` and ``doctor --fix`` apply that update without asking when the recorded
    directory is gone. Declining leaves the recorded path in place. A non-interactive
    run whose recorded directory is gone raises ``ConfigError`` and names both paths.
    A recorded directory that still exists is rewritten only when the operator
    answers yes from the directory that contains the file.
    """
    found = _relocated_project_root(config_path, file_cfg, cli_project_root)
    if found is None or config_path is None:
        return
    recorded, config_dir = found
    missing = not recorded.is_dir()
    is_tty = sys.stdin.isatty() if stdin_is_tty is None else stdin_is_tty
    if missing and assume_yes:
        accepted = True
    elif is_tty:
        if missing:
            print(
                f"cyclopsctl: {config_path.name} records project_root as {recorded}, "
                "which is not a directory.",
                file=sys.stderr,
            )
        else:
            print(
                f"cyclopsctl: {config_path.name} records project_root as {recorded}, "
                "which is not the folder this file is in.",
                file=sys.stderr,
            )
        print(f"cyclopsctl: this config file is in {config_dir}.", file=sys.stderr)
        question = f"Update project_root to {config_dir}? [y/N]: "
        answer = (_confirm_project_root_update if confirm is None else confirm)(question)
        accepted = bool(answer)
    elif missing:
        raise ConfigError(
            f"project-root is not a directory: {recorded}. "
            f"{config_path.name} is in {config_dir}. "
            "Re-run in a terminal and answer yes, or pass --yes to launch "
            "or --fix to doctor."
        )
    else:
        return

    if not accepted:
        return
    _rewrite_top_level_project_root(config_path, config_dir)
    file_cfg["project_root"] = config_dir.as_posix()
    print(
        f"cyclopsctl: updated project_root in {config_path.name} to {config_dir}",
        file=sys.stderr,
    )


def _resolve_project_path(value: Path, project_root: Path, label: str) -> Path:
    candidate = value.expanduser()
    if not candidate.is_absolute():
        candidate = (project_root / candidate).resolve()
    else:
        candidate = candidate.resolve()
    if not candidate.is_file():
        raise ConfigError(f"{label} not found: {candidate}")
    return candidate


def _resolve_ai_context_path(value: Path | None, project_root: Path) -> Path:
    if value is None:
        return (project_root / DEFAULT_AI_CONTEXT).resolve()
    candidate = value.expanduser()
    if not candidate.is_absolute():
        candidate = (project_root / candidate).resolve()
    else:
        candidate = candidate.resolve()
    return candidate


def _resolve_project_relative_path(
    value: Path | None,
    project_root: Path,
    default: Path,
) -> Path:
    """Resolve a path under ``project_root`` without requiring the file to exist."""
    if value is None:
        return (project_root / default).resolve()
    candidate = value.expanduser()
    if not candidate.is_absolute():
        return (project_root / candidate).resolve()
    return candidate.resolve()


def _resolve_state_file_path(
    value: Path | str | None,
    project_root: Path,
) -> Path | None:
    """Resolve optional run-state path; empty string disables persistence."""
    if value is None:
        return (project_root / DEFAULT_STATE_FILE).resolve()
    if str(value).strip() in {"", "."}:
        return None
    candidate = Path(value).expanduser()
    if not candidate.is_absolute():
        return (project_root / candidate).resolve()
    return candidate.resolve()


def _resolve_state_file_setting(
    raw: object | None,
    project_root: Path,
) -> Path | None:
    """Apply default, custom, or disabled run-state path settings."""
    if raw is not None and str(raw).strip() in {"", "."}:
        return None
    if raw is None:
        return _resolve_state_file_path(None, project_root)
    return _resolve_state_file_path(Path(raw), project_root)


def _resolve_history_file_path(
    value: Path | str | None,
    project_root: Path,
) -> Path | None:
    """Resolve optional run-history path; empty string disables persistence."""
    if value is None:
        return (project_root / DEFAULT_HISTORY_FILE).resolve()
    if str(value).strip() in {"", "."}:
        return None
    candidate = Path(value).expanduser()
    if not candidate.is_absolute():
        return (project_root / candidate).resolve()
    return candidate.resolve()


def _resolve_history_file_setting(
    raw: object | None,
    project_root: Path,
) -> Path | None:
    """Apply default, custom, or disabled run-history path settings."""
    if raw is not None and str(raw).strip() in {"", "."}:
        return None
    if raw is None:
        return _resolve_history_file_path(None, project_root)
    return _resolve_history_file_path(Path(raw), project_root)


def _resolve_tasks_cycles_file_alias(merged: dict[str, Any]) -> None:
    """Map top-level scalar ``tasks`` to ``cycles`` (not the ``[tasks]`` table)."""
    tasks_raw = merged.get("tasks")
    if isinstance(tasks_raw, dict):
        return
    if tasks_raw is None:
        return
    try:
        tasks_value = int(tasks_raw)
    except (TypeError, ValueError) as exc:
        raise ConfigError(
            f"tasks must be a positive integer (got: {tasks_raw!r})"
        ) from exc
    if tasks_value < 1:
        raise ConfigError(f"tasks must be at least 1 (got: {tasks_value})")
    cycles_raw = merged.get("cycles")
    if cycles_raw is not None:
        try:
            cycles_value = int(cycles_raw)
        except (TypeError, ValueError) as exc:
            raise ConfigError(
                f"cycles must be a positive integer (got: {cycles_raw!r})"
            ) from exc
        if tasks_value != cycles_value:
            raise ConfigError(
                "tasks and cycles must match when both are set in cyclopsctl.toml "
                f"(got tasks={tasks_value}, cycles={cycles_value})"
            )
    merged["cycles"] = tasks_value


def _merge_run_section(file_cfg: Mapping[str, Any]) -> dict[str, Any]:
    """Flatten optional ``[run]`` table into top-level config keys."""
    merged = dict(file_cfg)
    run_section = file_cfg.get("run")
    if isinstance(run_section, dict):
        for key in ("dry_run", "git_summary", "export_transcript_dir", "cycle_log"):
            if key in run_section and run_section[key] is not None:
                merged[key] = run_section[key]
    _resolve_tasks_cycles_file_alias(merged)
    return merged


def _resolve_export_transcript_dir(
    raw: object | None,
    project_root: Path,
) -> Path | None:
    """Resolve optional transcript export directory under project_root when relative."""
    if raw is None:
        return None
    candidate = Path(str(raw)).expanduser()
    if not candidate.is_absolute():
        return (project_root / candidate).resolve()
    return candidate.resolve()


DEFAULT_CYCLE_LOG = Path(".cyclopsctl/logs/cycles.jsonl")
DEFAULT_LOGS_DIR = Path(".cyclopsctl/logs")


def _resolve_cycle_log(
    raw: object | None,
    project_root: Path,
) -> Path | None:
    """Resolve the durable JSONL cycle-log path under project_root when relative.

    Unset defaults to ``.cyclopsctl/logs/cycles.jsonl`` so an overnight failure
    is diagnosable after the dashboard scrollback is gone; ``""`` disables.
    """
    if raw is None:
        return (project_root / DEFAULT_CYCLE_LOG).resolve()
    if str(raw).strip() in {"", "."}:
        return None
    candidate = Path(str(raw)).expanduser()
    if not candidate.is_absolute():
        return (project_root / candidate).resolve()
    return candidate.resolve()


def normalize_retry_on(value: str) -> RetryOn:
    """Validate and normalize a retry-on setting."""
    normalized = str(value).strip().lower()
    if normalized in {"", "off", "none", "false"}:
        return "off"
    if normalized == "transient":
        return "transient"
    raise ValueError(
        f"retry-on must be 'transient' or off (got: {value!r})"
    )


def _parse_retry_backoff_seconds(raw: object) -> tuple[int, ...]:
    if raw is None:
        return DEFAULT_RETRY_BACKOFF_SECONDS
    if isinstance(raw, (list, tuple)):
        values = list(raw)
    elif isinstance(raw, str):
        values = [part.strip() for part in raw.split(",") if part.strip()]
    else:
        values = [raw]
    if not values:
        return DEFAULT_RETRY_BACKOFF_SECONDS
    parsed: list[int] = []
    for item in values:
        try:
            seconds = int(item)
        except (TypeError, ValueError) as exc:
            raise ConfigError(
                f"retry-backoff-seconds values must be positive integers (got: {raw!r})"
            ) from exc
        if seconds < 1:
            raise ConfigError(
                f"retry-backoff-seconds values must be at least 1 (got: {seconds})"
            )
        parsed.append(seconds)
    return tuple(parsed)


def _apply_routing_cli_overrides(
    routing: RoutingConfig | None,
    cli: Mapping[str, Any],
) -> RoutingConfig | None:
    """Merge launcher/run CLI routing overrides onto file-based routing."""
    from dataclasses import replace

    from cyclopsctl.routing import RoutingConfig as ResolvedRoutingConfig

    composer_tier_raw = cli.get("composer_tier")
    grok_tier_raw = cli.get("grok_tier")
    opus_enabled_raw = cli.get("opus_enabled")
    fable_enabled_raw = cli.get("fable_enabled")
    if (
        composer_tier_raw is None
        and grok_tier_raw is None
        and opus_enabled_raw is None
        and fable_enabled_raw is None
    ):
        return routing

    base = routing if routing is not None else ResolvedRoutingConfig()
    updates: dict[str, Any] = {}
    if composer_tier_raw is not None:
        tier = str(composer_tier_raw).strip()
        if not tier:
            raise ConfigError("composer-tier must be a non-empty string")
        updates["composer_tier"] = tier
    if grok_tier_raw is not None:
        tier = str(grok_tier_raw).strip()
        if not tier:
            raise ConfigError("grok-tier must be a non-empty string")
        updates["grok_tier"] = tier
    if opus_enabled_raw is not None:
        updates["opus_enabled"] = _parse_strict_bool("opus-enabled", opus_enabled_raw)
    if fable_enabled_raw is not None:
        updates["fable_enabled"] = _parse_strict_bool("fable-enabled", fable_enabled_raw)
    return replace(base, **updates)


def _pick_bool(key: str, cli: Mapping[str, Any], file_values: Mapping[str, Any]) -> bool:
    """Resolve an optional boolean setting with strict parsing (default False)."""
    raw = _pick(key, cli, file_values)
    if raw is None:
        return False
    return _parse_strict_bool(key.replace("_", "-"), raw)


def _parse_routing_section(
    file_cfg: Mapping[str, Any],
    project_root: Path,
) -> RoutingConfig | None:
    """Parse optional ``[routing]`` table from cyclopsctl config."""
    from cyclopsctl.routing import (
        RoutingConfigError,
        load_routing_config_from_json,
        parse_routing_config,
    )

    routing_raw = file_cfg.get("routing")
    if routing_raw is None:
        return None
    if not isinstance(routing_raw, dict):
        raise ConfigError("routing section must be a TOML table")

    merged: dict[str, Any] = dict(routing_raw)
    rules_file = merged.pop("rules_file", None)
    if rules_file is not None:
        if not isinstance(rules_file, str) or not rules_file.strip():
            raise ConfigError("routing.rules_file must be a non-empty path string")
        candidate = Path(rules_file).expanduser()
        if not candidate.is_absolute():
            candidate = (project_root / candidate).resolve()
        else:
            candidate = candidate.resolve()
        try:
            file_rules = load_routing_config_from_json(candidate)
        except RoutingConfigError as exc:
            raise ConfigError(str(exc)) from exc
        # ``parse_routing_config`` expects plain tables, so serialize the
        # already-parsed dataclasses back to dicts (previously the dataclass
        # objects were injected directly and rejected as "must be a table").
        merged.setdefault(
            "rules",
            [
                {"min_score": rule.min_score, "max_score": rule.max_score, "model": rule.model}
                for rule in file_rules.rules
            ],
        )
        if file_rules.fallback is not None and "fallback" not in merged:
            fallback = file_rules.fallback
            merged["fallback"] = {
                key: value
                for key, value in {
                    "model": fallback.model,
                    "missing_score": fallback.missing_score,
                    "missing_tier": fallback.missing_tier,
                }.items()
                if value is not None
            }
        merged.setdefault("composer_tier", file_rules.composer_tier)
        merged.setdefault("grok_tier", file_rules.grok_tier)
        merged.setdefault("opus_enabled", file_rules.opus_enabled)
        merged.setdefault("fable_enabled", file_rules.fable_enabled)
        merged.setdefault("advanced_model", file_rules.advanced_model)

    try:
        return parse_routing_config(merged)
    except RoutingConfigError as exc:
        raise ConfigError(str(exc)) from exc


def default_complexity_report_rel(task_backend: str = "native") -> Path:
    """Return the default complexity report path (native storage)."""
    _ = task_backend
    return DEFAULT_COMPLEXITY_REPORT


def resolve_default_complexity_report_path(
    project_root: Path,
    *,
    task_backend: str = "native",
    tag: str | None = None,
) -> Path:
    """Pick the complexity report path: per-tag file when present, else global.

    ``tag`` may be ``None``; the active tag from ``.cyclopsctl/tasks/state.json``
    is used in that case so a project with several phases routes on the scores
    of the phase actually being run.
    """
    _ = task_backend
    from cyclopsctl.tasks.store import (
        TaskStore,
        TaskStoreError,
        tag_complexity_report_path,
    )

    effective_tag = tag
    if effective_tag is None:
        try:
            effective_tag = TaskStore(project_root).current_tag()
        except (TaskStoreError, OSError, ValueError):
            effective_tag = None
    if effective_tag:
        per_tag = tag_complexity_report_path(project_root, effective_tag)
        if per_tag.is_file():
            return per_tag
    return (project_root / DEFAULT_COMPLEXITY_REPORT).resolve()


def _resolve_optional_report(
    value: Path | None,
    project_root: Path,
    *,
    task_backend: str = "native",
    tag: str | None = None,
    prefer_per_tag_on_default: bool = False,
) -> Path:
    if value is None:
        candidate = resolve_default_complexity_report_path(
            project_root,
            task_backend=task_backend,
            tag=tag,
        )
    else:
        candidate = value.expanduser()
        if not candidate.is_absolute():
            candidate = (project_root / candidate).resolve()
        else:
            candidate = candidate.resolve()
        if prefer_per_tag_on_default:
            default_global = (
                project_root / default_complexity_report_rel(task_backend)
            ).resolve()
            if candidate == default_global:
                candidate = resolve_default_complexity_report_path(
                    project_root,
                    task_backend=task_backend,
                    tag=tag,
                )
    if not candidate.is_file():
        raise ConfigError(f"complexity-report not found: {candidate}")
    return candidate


def _resolve_complexity_report_setting(
    cli: Mapping[str, Any],
    file_values: Mapping[str, Any],
    *,
    project_root: Path,
    task_backend: str,
    tag: str | None = None,
    require_exists: bool = False,
) -> Path:
    """Resolve ``complexity_report`` while preferring per-tag reports over the default global path.

    An explicit CLI ``--complexity-report`` always wins verbatim. A TOML setting
    pointing at the standard global default (as generated by ``cyclopsctl init``)
    still resolves to ``.cyclopsctl/reports/<tag>/complexity-report.json`` when
    present so multi-phase repositories route on the active tag's scores.
    """
    cli_raw = cli.get("complexity_report")
    if cli_raw is not None:
        candidate = _resolve_project_relative_path(
            Path(cli_raw),
            project_root,
            default_complexity_report_rel(task_backend),
        )
    else:
        file_raw = file_values.get("complexity_report")
        if file_raw is None:
            candidate = resolve_default_complexity_report_path(
                project_root,
                task_backend=task_backend,
                tag=tag,
            )
        else:
            candidate = _resolve_project_relative_path(
                Path(file_raw),
                project_root,
                default_complexity_report_rel(task_backend),
            )
            default_global = (
                project_root / default_complexity_report_rel(task_backend)
            ).resolve()
            if candidate == default_global:
                candidate = resolve_default_complexity_report_path(
                    project_root,
                    task_backend=task_backend,
                    tag=tag,
                )
    if require_exists and not candidate.is_file():
        raise ConfigError(f"complexity-report not found: {candidate}")
    return candidate


def build_run_config(
    cli: Mapping[str, Any],
    file_cfg: Mapping[str, Any] | None = None,
) -> CyclopsctlConfig:
    """Merge CLI and file settings, normalize paths, and validate inputs."""
    file_values = _merge_run_section(file_cfg or {})

    cycles_raw = _pick("cycles", cli, file_values)
    if cycles_raw is None:
        raise ConfigError("Missing required setting: cycles")
    try:
        cycles = int(cycles_raw)
    except (TypeError, ValueError) as exc:
        raise ConfigError(f"cycles must be a positive integer (got: {cycles_raw!r})") from exc
    if cycles < 1:
        raise ConfigError(f"cycles must be at least 1 (got: {cycles})")

    project_root_raw = _pick("project_root", cli, file_values)
    project_root = resolve_project_root(
        Path(project_root_raw) if project_root_raw is not None else None
    )
    if not project_root.is_dir():
        raise ConfigError(f"project-root is not a directory: {project_root}")

    first_raw = _pick("first_prompt", cli, file_values)
    current_raw = _pick("current_handover", cli, file_values)
    if current_raw is None:
        raise ConfigError("Missing required setting: current-handover")
    update_raw = _pick("update_handover", cli, file_values)
    if update_raw is None:
        raise ConfigError("Missing required setting: update-handover")

    # first-prompt is only read for cycle 1 when handover is missing or --fresh;
    # do not require the file at config load time (see loop validation).
    first_prompt = _resolve_project_relative_path(
        Path(first_raw) if first_raw is not None else None,
        project_root,
        DEFAULT_FIRST_PROMPT,
    )
    current_handover = _resolve_project_path(
        Path(current_raw), project_root, "current-handover"
    )
    update_handover = _resolve_project_path(
        Path(update_raw), project_root, "update-handover"
    )

    task_backend = _resolve_task_backend_or_raise(cli, file_values, project_root=project_root)

    tag_raw = _pick("tag", cli, file_values)
    tag = str(tag_raw).strip() if tag_raw is not None and str(tag_raw).strip() else None

    complexity_report = _resolve_complexity_report_setting(
        cli,
        file_values,
        project_root=project_root,
        task_backend=task_backend,
        tag=tag,
        require_exists=True,
    )

    model_raw = _pick("default_model", cli, file_values)
    default_model = (
        str(model_raw).strip() if model_raw is not None and str(model_raw).strip() else DEFAULT_MODEL
    )

    ai_context_raw = _pick("ai_context", cli, file_values)
    ai_context = _resolve_ai_context_path(
        Path(ai_context_raw) if ai_context_raw is not None else None,
        project_root,
    )

    require_ai_context = _pick_bool("require_ai_context", cli, file_values)

    max_chars_raw = _pick("ai_context_max_chars", cli, file_values)
    if max_chars_raw is None:
        ai_context_max_chars: int | None = DEFAULT_AI_CONTEXT_MAX_CHARS
    else:
        try:
            ai_context_max_chars = int(max_chars_raw)
        except (TypeError, ValueError) as exc:
            raise ConfigError(
                f"ai-context-max-chars must be a positive integer (got: {max_chars_raw!r})"
            ) from exc
        if ai_context_max_chars < 1:
            raise ConfigError(
                f"ai-context-max-chars must be at least 1 (got: {ai_context_max_chars})"
            )

    if require_ai_context and not ai_context.is_file():
        raise ConfigError(f"ai-context not found (required): {ai_context}")

    plain = _pick_bool("plain", cli, file_values)

    strict_handover = _pick_bool("strict_handover", cli, file_values)

    task_source_raw = _pick("task_source", cli, file_values)
    if task_source_raw is None:
        task_source: TaskSource = DEFAULT_TASK_SOURCE
    else:
        try:
            task_source = normalize_task_source(str(task_source_raw))
        except ValueError as exc:
            raise ConfigError(str(exc)) from exc

    pinned_raw = _pick("pinned_task_id", cli, file_values)
    if pinned_raw is None and "task_id" in file_values:
        pinned_raw = file_values["task_id"]
    pinned_task_id: int | None
    if pinned_raw is None:
        pinned_task_id = None
    else:
        try:
            pinned_task_id = int(pinned_raw)
        except (TypeError, ValueError) as exc:
            raise ConfigError(
                f"task-id must be a positive integer (got: {pinned_raw!r})"
            ) from exc
        if pinned_task_id < 1:
            raise ConfigError(
                f"task-id must be at least 1 (got: {pinned_task_id})"
            )

    retry_on_raw = _pick("retry_on", cli, file_values)
    if retry_on_raw is None:
        retry_on: RetryOn = DEFAULT_RETRY_ON
    else:
        try:
            retry_on = normalize_retry_on(str(retry_on_raw))
        except ValueError as exc:
            raise ConfigError(str(exc)) from exc

    retry_max_attempts_raw = _pick("retry_max_attempts", cli, file_values)
    if retry_max_attempts_raw is None:
        retry_max_attempts = DEFAULT_RETRY_MAX_ATTEMPTS
    else:
        try:
            retry_max_attempts = int(retry_max_attempts_raw)
        except (TypeError, ValueError) as exc:
            raise ConfigError(
                f"retry-max-attempts must be a positive integer (got: {retry_max_attempts_raw!r})"
            ) from exc
        if retry_max_attempts < 1:
            raise ConfigError(
                f"retry-max-attempts must be at least 1 (got: {retry_max_attempts})"
            )

    retry_backoff_raw = _pick("retry_backoff_seconds", cli, file_values)
    retry_backoff_seconds = _parse_retry_backoff_seconds(retry_backoff_raw)

    state_file_raw = _pick("state_file", cli, file_values)
    state_file = _resolve_state_file_setting(state_file_raw, project_root)

    history_file_raw = _pick("history_file", cli, file_values)
    history_file = _resolve_history_file_setting(history_file_raw, project_root)

    fresh = _pick_bool("fresh", cli, file_values)
    resume = _pick_bool("resume", cli, file_values)

    if resume and fresh:
        raise ConfigError("--resume and --fresh are mutually exclusive")
    if resume and history_file is None:
        raise ConfigError("--resume requires run history persistence; do not use --no-history")

    dry_run = _pick_bool("dry_run", cli, file_values)
    git_summary = _pick_bool("git_summary", cli, file_values)
    export_transcript_dir = _resolve_export_transcript_dir(
        _pick("export_transcript_dir", cli, file_values),
        project_root,
    )
    cycle_log = _resolve_cycle_log(
        _pick("cycle_log", cli, file_values),
        project_root,
    )

    routing = _parse_routing_section(file_values, project_root)
    routing = _apply_routing_cli_overrides(routing, cli)

    try:
        budget = parse_budget_config(cli, file_values)
    except BudgetConfigError as exc:
        raise ConfigError(str(exc)) from exc
    try:
        resources = parse_resources_config(cli, file_values, project_root=project_root)
    except ResourcesConfigError as exc:
        raise ConfigError(str(exc)) from exc
    memory = parse_memory_config(cli, file_values)
    try:
        verification = parse_verification_config(cli, file_values)
    except VerificationConfigError as exc:
        raise ConfigError(str(exc)) from exc
    try:
        iteration = parse_iteration_config(cli, file_values)
    except IterationConfigError as exc:
        raise ConfigError(str(exc)) from exc
    phases = parse_phases_run_config(cli, file_values)
    cloud = parse_cloud_config(cli, file_values)
    desk = parse_desk_config(cli, file_values)
    git = parse_git_config(cli, file_values)
    parallel = parse_parallel_config(cli, file_values)
    recovery = parse_recovery_config(cli, file_values)
    maintenance = parse_maintenance_config(cli, file_values)

    return CyclopsctlConfig(
        project_root=project_root,
        cycles=cycles,
        first_prompt=first_prompt,
        current_handover=current_handover,
        update_handover=update_handover,
        complexity_report=complexity_report,
        ai_context=ai_context,
        require_ai_context=require_ai_context,
        ai_context_max_chars=ai_context_max_chars,
        tag=tag,
        default_model=default_model,
        strict_handover=strict_handover,
        task_source=task_source,
        pinned_task_id=pinned_task_id,
        plain=plain,
        retry_on=retry_on,
        retry_max_attempts=retry_max_attempts,
        retry_backoff_seconds=retry_backoff_seconds,
        state_file=state_file,
        history_file=history_file,
        fresh=fresh,
        resume=resume,
        dry_run=dry_run,
        git_summary=git_summary,
        export_transcript_dir=export_transcript_dir,
        cycle_log=cycle_log,
        routing=routing,
        task_backend=task_backend,
        budget=budget,
        resources=resources,
        memory=memory,
        verification=verification,
        iteration=iteration,
        phases=phases,
        cloud=cloud,
        desk=desk,
        git=git,
        parallel=parallel,
        recovery=recovery,
        maintenance=maintenance,
    )


def build_launch_config(
    cli: Mapping[str, Any],
    file_cfg: Mapping[str, Any] | None = None,
) -> LaunchConfig:
    """Merge CLI and file settings for the interactive launcher."""
    file_values = file_cfg or {}

    project_root_raw = _pick("project_root", cli, file_values)
    project_root = resolve_project_root(
        Path(project_root_raw) if project_root_raw is not None else None
    )
    if not project_root.is_dir():
        raise ConfigError(f"project-root is not a directory: {project_root}")

    config_path_raw = _pick("config_path", cli, file_values)
    config_path = Path(config_path_raw).resolve() if config_path_raw is not None else None

    first_prompt = _resolve_project_relative_path(
        Path(_pick("first_prompt", cli, file_values))
        if _pick("first_prompt", cli, file_values) is not None
        else None,
        project_root,
        DEFAULT_FIRST_PROMPT,
    )
    current_handover = _resolve_project_relative_path(
        Path(_pick("current_handover", cli, file_values))
        if _pick("current_handover", cli, file_values) is not None
        else None,
        project_root,
        DEFAULT_CURRENT_HANDOVER,
    )
    update_handover = _resolve_project_relative_path(
        Path(_pick("update_handover", cli, file_values))
        if _pick("update_handover", cli, file_values) is not None
        else None,
        project_root,
        DEFAULT_UPDATE_HANDOVER,
    )
    task_backend = _resolve_task_backend_or_raise(cli, file_values, project_root=project_root)

    tag_raw = _pick("tag", cli, file_values)
    tag = str(tag_raw).strip() if tag_raw is not None and str(tag_raw).strip() else None

    complexity_report = _resolve_complexity_report_setting(
        cli,
        file_values,
        project_root=project_root,
        task_backend=task_backend,
        tag=tag,
        require_exists=False,
    )
    ai_context = _resolve_ai_context_path(
        Path(_pick("ai_context", cli, file_values))
        if _pick("ai_context", cli, file_values) is not None
        else None,
        project_root,
    )

    plain = _pick_bool("plain", cli, file_values)

    state_file_raw = _pick("state_file", cli, file_values)
    state_file = _resolve_state_file_setting(state_file_raw, project_root)

    history_file_raw = _pick("history_file", cli, file_values)
    history_file = _resolve_history_file_setting(history_file_raw, project_root)

    return LaunchConfig(
        project_root=project_root,
        first_prompt=first_prompt,
        current_handover=current_handover,
        update_handover=update_handover,
        complexity_report=complexity_report,
        ai_context=ai_context,
        config_path=config_path,
        task_backend=task_backend,
        tag=tag,
        plain=plain,
        state_file=state_file,
        history_file=history_file,
    )


def build_doctor_config(
    cli: Mapping[str, Any],
    file_cfg: Mapping[str, Any] | None = None,
) -> DoctorConfig:
    """Merge CLI and file settings for doctor diagnostics."""
    file_values = file_cfg or {}

    project_root_raw = _pick("project_root", cli, file_values)
    project_root = resolve_project_root(
        Path(project_root_raw) if project_root_raw is not None else None
    )
    if not project_root.is_dir():
        raise ConfigError(f"project-root is not a directory: {project_root}")

    current_raw = _pick("current_handover", cli, file_values)
    current_handover = _resolve_project_relative_path(
        Path(current_raw) if current_raw is not None else None,
        project_root,
        DEFAULT_CURRENT_HANDOVER,
    )

    task_backend = _resolve_task_backend_or_raise(cli, file_values, project_root=project_root)

    tag_raw = _pick("tag", cli, file_values)
    tag = str(tag_raw).strip() if tag_raw is not None and str(tag_raw).strip() else None

    complexity_report = _resolve_complexity_report_setting(
        cli,
        file_values,
        project_root=project_root,
        task_backend=task_backend,
        tag=tag,
        require_exists=False,
    )

    plain = _pick_bool("plain", cli, file_values)
    fix = _pick_bool("fix", cli, file_values)

    state_file_raw = _pick("state_file", cli, file_values)
    state_file = _resolve_state_file_setting(state_file_raw, project_root)

    cloud = parse_cloud_config(cli, file_values)

    return DoctorConfig(
        project_root=project_root,
        current_handover=current_handover,
        complexity_report=complexity_report,
        task_backend=task_backend,
        tag=tag,
        plain=plain,
        fix=fix,
        state_file=state_file,
        resources_configured=isinstance(file_values.get("resources"), dict),
        cloud=cloud,
    )


def build_status_config(
    cli: Mapping[str, Any],
    file_cfg: Mapping[str, Any] | None = None,
) -> StatusConfig:
    """Merge CLI and file settings for status inspection."""
    file_values = file_cfg or {}

    project_root_raw = _pick("project_root", cli, file_values)
    project_root = resolve_project_root(
        Path(project_root_raw) if project_root_raw is not None else None
    )
    if not project_root.is_dir():
        raise ConfigError(f"project-root is not a directory: {project_root}")

    state_file_raw = _pick("state_file", cli, file_values)
    state_file = _resolve_state_file_setting(state_file_raw, project_root)

    history_file_raw = _pick("history_file", cli, file_values)
    history_file = _resolve_history_file_setting(history_file_raw, project_root)

    return StatusConfig(
        project_root=project_root,
        state_file=state_file,
        history_file=history_file,
    )


def _load_project_file_config(
    config_path: Path | None,
    profile: str | None,
    project_root: Path | None,
    *,
    assume_yes: bool = False,
    stdin_is_tty: bool | None = None,
    confirm: Callable[[str], bool] | None = None,
) -> tuple[Path | None, dict[str, Any]]:
    resolved = discover_config_path(config_path, project_root)
    file_cfg = load_effective_config(resolved, profile)
    reconcile_relocated_project_root(
        resolved,
        file_cfg,
        project_root,
        assume_yes=assume_yes,
        stdin_is_tty=stdin_is_tty,
        confirm=confirm,
    )
    return resolved, file_cfg


def load_launch_config(
    *,
    config_path: Path | None = None,
    profile: str | None = None,
    project_root: Path | None = None,
    first_prompt: Path | None = None,
    current_handover: Path | None = None,
    update_handover: Path | None = None,
    complexity_report: Path | None = None,
    ai_context: Path | None = None,
    tag: str | None = None,
    plain: bool | None = None,
    state_file: Path | None = None,
    history_file: Path | None = None,
    task_backend: str | None = None,
    assume_yes: bool = False,
    stdin_is_tty: bool | None = None,
    confirm: Callable[[str], bool] | None = None,
) -> LaunchConfig:
    """Load TOML (if any), merge with CLI values (CLI wins), validate."""
    config_path, file_cfg = _load_project_file_config(
        config_path,
        profile,
        project_root,
        assume_yes=assume_yes,
        stdin_is_tty=stdin_is_tty,
        confirm=confirm,
    )
    cli_values = {
        "config_path": config_path,
        "project_root": project_root,
        "first_prompt": first_prompt,
        "current_handover": current_handover,
        "update_handover": update_handover,
        "complexity_report": complexity_report,
        "ai_context": ai_context,
        "tag": tag,
        "plain": plain,
        "state_file": state_file,
        "history_file": history_file,
        "task_backend": task_backend,
    }
    return build_launch_config(cli_values, file_cfg)


def load_doctor_config(
    *,
    config_path: Path | None = None,
    profile: str | None = None,
    project_root: Path | None = None,
    current_handover: Path | None = None,
    complexity_report: Path | None = None,
    tag: str | None = None,
    plain: bool | None = None,
    fix: bool | None = None,
    state_file: Path | None = None,
    task_backend: str | None = None,
    assume_yes: bool = False,
    stdin_is_tty: bool | None = None,
    confirm: Callable[[str], bool] | None = None,
) -> DoctorConfig:
    """Load TOML (if any), merge with CLI values (CLI wins), validate."""
    _resolved, file_cfg = _load_project_file_config(
        config_path,
        profile,
        project_root,
        assume_yes=assume_yes,
        stdin_is_tty=stdin_is_tty,
        confirm=confirm,
    )
    cli_values = {
        "project_root": project_root,
        "current_handover": current_handover,
        "complexity_report": complexity_report,
        "tag": tag,
        "plain": plain,
        "fix": fix,
        "state_file": state_file,
        "task_backend": task_backend,
    }
    return build_doctor_config(cli_values, file_cfg)


def load_status_config(
    *,
    config_path: Path | None = None,
    profile: str | None = None,
    project_root: Path | None = None,
    state_file: Path | None = None,
    history_file: Path | None = None,
    assume_yes: bool = False,
    stdin_is_tty: bool | None = None,
    confirm: Callable[[str], bool] | None = None,
) -> StatusConfig:
    """Load TOML (if any), merge with CLI values (CLI wins), validate."""
    _resolved, file_cfg = _load_project_file_config(
        config_path,
        profile,
        project_root,
        assume_yes=assume_yes,
        stdin_is_tty=stdin_is_tty,
        confirm=confirm,
    )
    cli_values = {
        "project_root": project_root,
        "state_file": state_file,
        "history_file": history_file,
    }
    return build_status_config(cli_values, file_cfg)


def load_run_config(
    *,
    config_path: Path | None = None,
    profile: str | None = None,
    cycles: int | None = None,
    project_root: Path | None = None,
    first_prompt: Path | None = None,
    current_handover: Path | None = None,
    update_handover: Path | None = None,
    complexity_report: Path | None = None,
    ai_context: Path | None = None,
    require_ai_context: bool | None = None,
    ai_context_max_chars: int | None = None,
    tag: str | None = None,
    default_model: str | None = None,
    strict_handover: bool | None = None,
    task_source: str | None = None,
    pinned_task_id: int | None = None,
    plain: bool | None = None,
    retry_on: str | None = None,
    retry_max_attempts: int | None = None,
    retry_backoff_seconds: str | tuple[int, ...] | list[int] | None = None,
    state_file: Path | str | None = None,
    history_file: Path | str | None = None,
    fresh: bool | None = None,
    resume: bool | None = None,
    dry_run: bool | None = None,
    git_summary: bool | None = None,
    export_transcript_dir: Path | None = None,
    cycle_log: Path | str | None = None,
    composer_tier: str | None = None,
    grok_tier: str | None = None,
    opus_enabled: bool | None = None,
    fable_enabled: bool | None = None,
    implementation_timeout_minutes: int | None = None,
    update_timeout_minutes: int | None = None,
    idle_timeout_minutes: int | None = None,
    test_timeout_minutes: int | None = None,
    max_build_jobs: int | None = None,
    max_test_threads: int | None = None,
    max_memory_gb: float | None = None,
    verification_run_by: str | None = None,
    verification_command: str | None = None,
    verification_timeout_minutes: int | None = None,
    assume_yes: bool = False,
    stdin_is_tty: bool | None = None,
    confirm: Callable[[str], bool] | None = None,
) -> CyclopsctlConfig:
    """Load TOML (if any), merge with CLI values (CLI wins), validate."""
    config_path, file_cfg = _load_project_file_config(
        config_path,
        profile,
        project_root,
        assume_yes=assume_yes,
        stdin_is_tty=stdin_is_tty,
        confirm=confirm,
    )
    cli_values = {
        "cycles": cycles,
        "project_root": project_root,
        "first_prompt": first_prompt,
        "current_handover": current_handover,
        "update_handover": update_handover,
        "complexity_report": complexity_report,
        "ai_context": ai_context,
        "require_ai_context": require_ai_context,
        "ai_context_max_chars": ai_context_max_chars,
        "tag": tag,
        "default_model": default_model,
        "strict_handover": strict_handover,
        "task_source": task_source,
        "pinned_task_id": pinned_task_id,
        "plain": plain,
        "retry_on": retry_on,
        "retry_max_attempts": retry_max_attempts,
        "retry_backoff_seconds": retry_backoff_seconds,
        "state_file": state_file,
        "history_file": history_file,
        "fresh": fresh,
        "resume": resume,
        "dry_run": dry_run,
        "git_summary": git_summary,
        "export_transcript_dir": export_transcript_dir,
        "cycle_log": cycle_log,
        "composer_tier": composer_tier,
        "grok_tier": grok_tier,
        "opus_enabled": opus_enabled,
        "fable_enabled": fable_enabled,
        "implementation_timeout_minutes": implementation_timeout_minutes,
        "update_timeout_minutes": update_timeout_minutes,
        "idle_timeout_minutes": idle_timeout_minutes,
        "test_timeout_minutes": test_timeout_minutes,
        "max_build_jobs": max_build_jobs,
        "max_test_threads": max_test_threads,
        "max_memory_gb": max_memory_gb,
        "verification_run_by": verification_run_by,
        "verification_command": verification_command,
        "verification_timeout_minutes": verification_timeout_minutes,
    }
    config = build_run_config(cli_values, file_cfg)
    if config_path is None:
        return config
    return dataclasses.replace(config, config_path=Path(config_path).resolve())
