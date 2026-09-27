"""Per-phase wall-clock and idle budgets for agent runs.

Long implementation runs (multi-hour test suites, VM builds) are the most
expensive failure mode of an orchestrated cycle: nothing bounds them, and the
only implicit limit (the bridge RPC read timeout) is then classified as a
transient failure and the task is restarted from scratch. ``BudgetConfig``
gives the loop explicit limits; ``RunBudget`` is the per-send view the runner
enforces with a watchdog around ``run.wait()``.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

DEFAULT_IMPLEMENTATION_TIMEOUT_MINUTES = 120
DEFAULT_UPDATE_TIMEOUT_MINUTES = 20
DEFAULT_IDLE_TIMEOUT_MINUTES = 30
DEFAULT_TEST_TIMEOUT_MINUTES = 15

_BUDGET_KEYS: tuple[str, ...] = (
    "implementation_timeout_minutes",
    "update_timeout_minutes",
    "idle_timeout_minutes",
    "test_timeout_minutes",
)


class BudgetConfigError(ValueError):
    """Invalid ``[budget]`` setting."""


@dataclass(frozen=True)
class BudgetConfig:
    """Time limits for one cycle. ``None`` disables that limit."""

    implementation_timeout_minutes: int | None = DEFAULT_IMPLEMENTATION_TIMEOUT_MINUTES
    update_timeout_minutes: int | None = DEFAULT_UPDATE_TIMEOUT_MINUTES
    idle_timeout_minutes: int | None = DEFAULT_IDLE_TIMEOUT_MINUTES
    test_timeout_minutes: int | None = DEFAULT_TEST_TIMEOUT_MINUTES

    def phase_timeout_minutes(self, phase: str) -> int | None:
        if _is_implementation_like(phase):
            return self.implementation_timeout_minutes
        # update, followup/nudge, and any other short same-agent send
        return self.update_timeout_minutes

    def for_phase(self, phase: str) -> RunBudget:
        """Build the runner-facing budget for ``phase``."""
        timeout = self.phase_timeout_minutes(phase)
        return RunBudget(
            phase=phase,
            deadline_seconds=None if timeout is None else float(timeout * 60),
            idle_seconds=(
                None if self.idle_timeout_minutes is None else float(self.idle_timeout_minutes * 60)
            ),
        )

    @property
    def enabled(self) -> bool:
        return any(
            value is not None
            for value in (
                self.implementation_timeout_minutes,
                self.update_timeout_minutes,
                self.idle_timeout_minutes,
            )
        )


@dataclass(frozen=True)
class RunBudget:
    """Limits enforced around one ``send`` + ``wait``."""

    phase: str
    deadline_seconds: float | None = None
    idle_seconds: float | None = None

    @property
    def enabled(self) -> bool:
        return self.deadline_seconds is not None or self.idle_seconds is not None

    def deadline_reason(self) -> str:
        minutes = int((self.deadline_seconds or 0) // 60)
        return (
            f"time budget exceeded: {self.phase} phase ran longer than "
            f"{minutes} min (budget.{_phase_key(self.phase)})"
        )

    def idle_reason(self) -> str:
        minutes = int((self.idle_seconds or 0) // 60)
        return (
            f"idle budget exceeded: no agent activity for {minutes} min during "
            f"the {self.phase} phase (budget.idle_timeout_minutes)"
        )


def _is_implementation_like(phase: str) -> bool:
    """Phases that do real code work and deserve the implementation budget.

    ``verify-fix`` is the same-agent follow-up after cyclopsctl's verification
    run failed; a 20-minute bookkeeping budget is too short to fix a red suite.
    """
    return phase == "implementation" or phase.startswith("verify-fix")


def _phase_key(phase: str) -> str:
    return (
        "implementation_timeout_minutes"
        if _is_implementation_like(phase)
        else "update_timeout_minutes"
    )


def _parse_minutes(key: str, raw: Any) -> int | None:
    """``0`` disables a limit; otherwise a positive integer number of minutes."""
    if raw is None:
        return None
    if isinstance(raw, bool):
        raise BudgetConfigError(f"budget.{key} must be an integer number of minutes")
    try:
        value = int(raw)
    except (TypeError, ValueError) as exc:
        raise BudgetConfigError(
            f"budget.{key} must be an integer number of minutes (got: {raw!r})"
        ) from exc
    if value < 0:
        raise BudgetConfigError(f"budget.{key} must be >= 0 (0 disables; got: {value})")
    return None if value == 0 else value


def parse_budget_config(
    cli: Mapping[str, Any],
    file_cfg: Mapping[str, Any],
) -> BudgetConfig:
    """Parse ``[budget]`` with CLI overrides. Missing keys keep the defaults."""
    section_raw = file_cfg.get("budget")
    if section_raw is not None and not isinstance(section_raw, dict):
        raise BudgetConfigError("budget section must be a TOML table")
    section: Mapping[str, Any] = section_raw or {}
    unknown = sorted(set(section) - set(_BUDGET_KEYS))
    if unknown:
        raise BudgetConfigError(
            "unknown budget key(s): " + ", ".join(unknown)
            + "; expected " + ", ".join(_BUDGET_KEYS)
        )

    defaults = BudgetConfig()
    values: dict[str, int | None] = {}
    for key in _BUDGET_KEYS:
        raw = cli.get(key)
        if raw is None:
            raw = section.get(key)
        if raw is None:
            values[key] = getattr(defaults, key)
            continue
        values[key] = _parse_minutes(key, raw)
    return BudgetConfig(**values)


def format_budget_summary(budget: BudgetConfig) -> str:
    """One-line human summary for logs and the launch overview."""

    def _fmt(value: int | None) -> str:
        return "off" if value is None else f"{value}m"

    return (
        f"impl {_fmt(budget.implementation_timeout_minutes)} / "
        f"update {_fmt(budget.update_timeout_minutes)} / "
        f"idle {_fmt(budget.idle_timeout_minutes)} / "
        f"tests {_fmt(budget.test_timeout_minutes)}"
    )
