"""Complexity report lookup and model routing (task 5 + task 6 + task 17)."""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Literal

from cursor_sdk import ModelSelection, SDKModel

from cyclopsctl.models import (
    COMPOSER_COMPLEXITY_MAX,
    COMPOSER_MODEL_ID,
    FABLE_COMPLEXITY_MIN,
    GROK_COMPLEXITY_MAX,
    GROK_COMPLEXITY_MIN,
    GROK_MODEL_ID,
    ModelCapabilities,
    discover_model_capabilities,
)

DEFAULT_MODEL = "composer-2.5"

logger = logging.getLogger(__name__)

OPUS_COMPLEXITY_THRESHOLD = 9  # legacy alias for FABLE_COMPLEXITY_MIN
MIN_COMPLEXITY_SCORE = 1
MAX_COMPLEXITY_SCORE = 10

ModelTier = Literal["low", "medium", "high"]
VALID_MODEL_TIERS: tuple[ModelTier, ...] = ("low", "medium", "high")
_TIER_RANK: dict[str, int] = {"low": 1, "medium": 2, "high": 3}


def normalize_model_tier(value: object, *, label: str = "modelTier") -> ModelTier:
    if not isinstance(value, str):
        raise ValueError(f"{label} must be a non-empty string")
    normalized = value.strip().lower()
    if not normalized:
        raise ValueError(f"{label} must be a non-empty string")
    if normalized not in _TIER_RANK:
        raise ValueError(
            f'{label} must be one of {", ".join(VALID_MODEL_TIERS)}; got {value!r}'
        )
    return normalized  # narrowed by membership in _TIER_RANK


def legacy_score_to_tier(score: int) -> ModelTier:
    if score <= COMPOSER_COMPLEXITY_MAX:
        return "low"
    if GROK_COMPLEXITY_MIN <= score <= GROK_COMPLEXITY_MAX:
        return "medium"
    return "high"


def tier_to_legacy_score(tier: ModelTier) -> int:
    mapping: dict[ModelTier, int] = {"low": 3, "medium": 6, "high": 9}
    return mapping[tier]


def next_higher_tier(tier: ModelTier) -> ModelTier | None:
    if tier == "low":
        return "medium"
    if tier == "medium":
        return "high"
    return None


def max_model_tier(left: ModelTier | None, right: ModelTier | None) -> ModelTier | None:
    if left is None:
        return right
    if right is None:
        return left
    if _TIER_RANK[left] >= _TIER_RANK[right]:
        return left
    return right


@dataclass(frozen=True)
class TierRoutingOverrides:
    low: str | None = None
    medium: str | None = None
    high: str | None = None


_OPUS_UNAVAILABLE_WARNING = (
    "Opus high-thinking preset is not available on this account; "
    "falling back to %s for high-complexity tasks"
)
_FABLE_UNAVAILABLE_WARNING = (
    "Fable high-thinking preset is not available on this account; "
    "falling back to %s for high-complexity tasks"
)
_GROK_UNAVAILABLE_WARNING = (
    "Grok preset is not available on this account; "
    "falling back to %s for mid-complexity tasks"
)

ModelAlias = Literal[
    "composer-standard",
    "composer-fast",
    "grok-standard",
    "grok-fast",
    "grok-advanced",
    "fable-high-thinking",
    "opus-high-thinking",
    "neon-high",
]

ADVANCED_MODEL_CHOICES = frozenset({"neon", "opus", "fable", "grok"})

KNOWN_MODEL_ALIASES: frozenset[str] = frozenset(
    {
        "composer",
        "composer-standard",
        "composer-2.5",
        "composer-fast",
        "composer-2.5-fast",
        "grok",
        "grok-standard",
        "grok-4.7",
        "grok-4.6",
        "grok-4.5",
        "grok-fast",
        "grok-advanced",
        "fable",
        "fable-high-thinking",
        "fable-5.2",
        "fable-5-2",
        "fable-5.1",
        "fable-5-1",
        "fable-5",
        "opus",
        "opus-high-thinking",
        "neon",
        "neon-high",
        "gemini-neon",
        "gemini-4-neon",
    }
)

_ALIAS_TO_CANONICAL: dict[str, ModelAlias | str] = {
    "composer": "composer-standard",
    "composer-standard": "composer-standard",
    "composer-2.5": "composer-standard",
    "composer-fast": "composer-fast",
    "composer-2.5-fast": "composer-fast",
    "grok": "grok-standard",
    "grok-standard": "grok-standard",
    "grok-4.7": "grok-standard",
    "grok-4.6": "grok-standard",
    "grok-4.5": "grok-standard",
    "grok-fast": "grok-fast",
    "grok-advanced": "grok-advanced",
    "fable": "fable-high-thinking",
    "fable-high-thinking": "fable-high-thinking",
    "fable-5.2": "fable-high-thinking",
    "fable-5-2": "fable-high-thinking",
    "fable-5.1": "fable-high-thinking",
    "fable-5-1": "fable-high-thinking",
    "fable-5": "fable-high-thinking",
    "opus": "opus-high-thinking",
    "opus-high-thinking": "opus-high-thinking",
    "neon": "neon-high",
    "neon-high": "neon-high",
    "gemini-neon": "neon-high",
    "gemini-4-neon": "neon-high",
}

_EXPLICIT_MODEL_ID_PATTERN = re.compile(r"^[a-zA-Z][a-zA-Z0-9._-]*$")


class RoutingConfigError(ValueError):
    """Invalid routing configuration."""


@dataclass(frozen=True)
class ComplexityReport:
    """Read-only task id → complexity score map (parent tasks only)."""

    scores: Mapping[int, int]
    tiers: Mapping[int, ModelTier] = field(default_factory=dict)
    oversized: Mapping[int, bool] = field(default_factory=dict)

    def score_for(self, task_id: int) -> int | None:
        return self.scores.get(task_id)

    def tier_for(self, task_id: int) -> ModelTier | None:
        if task_id in self.tiers:
            return self.tiers[task_id]
        if task_id in self.scores:
            return legacy_score_to_tier(self.scores[task_id])
        return None

    def is_oversized(self, task_id: int) -> bool:
        return bool(self.oversized.get(task_id, False))


@dataclass(frozen=True)
class RoutingRule:
    """Score band mapped to a model alias or explicit model id."""

    min_score: int
    max_score: int
    model: str


@dataclass(frozen=True)
class RoutingFallback:
    """Fallback models when routing cannot resolve a preset."""

    model: str | None = None
    missing_score: str | None = None
    missing_tier: str | None = None


@dataclass(frozen=True)
class RoutingConfig:
    """Validated routing table and tier preferences."""

    rules: tuple[RoutingRule, ...] = ()
    fallback: RoutingFallback | None = None
    composer_tier: str = "standard"
    grok_tier: str = "standard"
    opus_enabled: bool = True
    fable_enabled: bool = True
    advanced_model: str | None = None
    tiers: TierRoutingOverrides | None = None
    escalate_on_failure: bool = True

    @property
    def uses_custom_rules(self) -> bool:
        return bool(self.rules)


@dataclass(frozen=True)
class RoutingDecision:
    """Model chosen for a cycle plus routing metadata."""

    model: ModelSelection
    complexity_score: int | None
    used_opus: bool
    used_fable: bool = False
    used_grok: bool = False
    used_neon: bool = False
    fallback: bool = False
    model_tier: ModelTier | None = None
    escalated_from: ModelTier | None = None

    @property
    def used_premium(self) -> bool:
        """True when the cycle used a frontier (Fable/Opus) model."""
        return self.used_opus or self.used_fable


def parse_complexity_payload(data: Mapping[str, Any]) -> dict[int, int]:
    """Extract parent ``taskId`` → ``complexityScore`` from a report object."""
    analysis = data.get("complexityAnalysis")
    if not isinstance(analysis, list):
        return {}

    scores: dict[int, int] = {}
    for item in analysis:
        if not isinstance(item, dict):
            continue
        task_id_raw = item.get("taskId")
        score_raw = item.get("complexityScore")
        if task_id_raw is None or score_raw is None:
            continue
        try:
            parent_id = int(task_id_raw)
            score = int(score_raw)
        except (TypeError, ValueError):
            continue
        scores[parent_id] = score
    return scores


def parse_complexity_report_data(data: Mapping[str, Any]) -> ComplexityReport:
    """Extract scores, tiers, and oversized flags from a complexity report object."""
    analysis = data.get("complexityAnalysis")
    if not isinstance(analysis, list):
        return ComplexityReport(scores={})

    scores: dict[int, int] = {}
    tiers: dict[int, ModelTier] = {}
    oversized: dict[int, bool] = {}
    for item in analysis:
        if not isinstance(item, dict):
            continue
        task_id_raw = item.get("taskId")
        if task_id_raw is None:
            continue
        try:
            parent_id = int(task_id_raw)
        except (TypeError, ValueError):
            continue

        tier_raw = item.get("modelTier")
        if tier_raw is not None:
            try:
                tiers[parent_id] = normalize_model_tier(tier_raw)
            except ValueError:
                pass

        score_raw = item.get("complexityScore")
        if score_raw is not None:
            try:
                scores[parent_id] = int(score_raw)
            except (TypeError, ValueError):
                pass

        oversized_raw = item.get("oversized")
        if isinstance(oversized_raw, bool):
            oversized[parent_id] = oversized_raw

    return ComplexityReport(scores=scores, tiers=tiers, oversized=oversized)


@dataclass(frozen=True)
class ComplexityReportLoad:
    """Complexity scores plus why the report could not be used."""

    report: ComplexityReport
    problem: Literal["missing", "invalid"] | None = None


def inspect_complexity_report(path: Path | None) -> ComplexityReportLoad:
    """Load a complexity report and record a missing or invalid file."""
    if path is None:
        return ComplexityReportLoad(report=ComplexityReport(scores={}))
    if not path.is_file():
        return ComplexityReportLoad(
            report=ComplexityReport(scores={}),
            problem="missing",
        )

    try:
        raw = path.read_text(encoding="utf-8")
    except OSError:
        logger.warning("Unreadable complexity report at %s; treating as empty", path)
        return ComplexityReportLoad(
            report=ComplexityReport(scores={}),
            problem="invalid",
        )
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        logger.warning("Invalid complexity report JSON at %s; treating as empty", path)
        return ComplexityReportLoad(
            report=ComplexityReport(scores={}),
            problem="invalid",
        )

    if not isinstance(data, dict):
        logger.warning("Complexity report root must be an object: %s", path)
        return ComplexityReportLoad(
            report=ComplexityReport(scores={}),
            problem="invalid",
        )

    return ComplexityReportLoad(report=parse_complexity_report_data(data))


def _fallback_model_candidates(
    failed_model_id: str,
    capabilities: ModelCapabilities,
) -> tuple[ModelSelection, ...]:
    grok_standard = capabilities.grok_standard or ModelSelection(id=GROK_MODEL_ID)
    composer_standard = capabilities.composer_standard or ModelSelection(
        id=COMPOSER_MODEL_ID
    )
    lower = failed_model_id.lower()
    if "gemini" in lower or "neon" in lower:
        return (grok_standard, composer_standard)
    if any(token in lower for token in ("claude", "fable", "opus", "sonnet")):
        return (grok_standard, composer_standard)
    if "grok" in lower:
        return (composer_standard,)
    if "composer" in lower:
        return (grok_standard,)
    return (grok_standard, composer_standard)


def resolve_fallback_model(
    failed_model_id: str,
    *,
    excluded_model_ids: Collection[str] = (),
    capabilities: ModelCapabilities | None = None,
) -> ModelSelection | None:
    """Return the next cross-provider model after a refused or failed runtime id."""
    if capabilities is None:
        caps = ModelCapabilities(
            composer=ModelSelection(id=COMPOSER_MODEL_ID),
            composer_standard=ModelSelection(id=COMPOSER_MODEL_ID),
            grok_available=True,
            grok=ModelSelection(id=GROK_MODEL_ID),
            grok_standard=ModelSelection(id=GROK_MODEL_ID),
            opus_available=False,
            opus=None,
        )
    else:
        caps = capabilities
    excluded_lower = {model_id.lower() for model_id in excluded_model_ids}
    failed_lower = failed_model_id.lower()
    for candidate in _fallback_model_candidates(failed_model_id, caps):
        candidate_lower = candidate.id.lower()
        if candidate_lower == failed_lower:
            continue
        if candidate_lower in excluded_lower:
            continue
        return candidate
    return None


def load_complexity_report(path: Path | None) -> ComplexityReport:
    """
    Load complexity scores read-only from the native complexity report file.

    Returns an empty report when the path is missing or unreadable.
    """
    return inspect_complexity_report(path).report


def _family_alias(normalized: str) -> str | None:
    """Map a versioned catalog id onto the current family alias.

    ``grok-4.8`` and ``fable-5.3`` stay valid without a cyclopsctl release.
    Names with no version, such as ``composer-ultra``, stay unknown aliases.
    Carbon is not a Neon alias.
    """
    from cyclopsctl.models import extract_version_tuple

    if not extract_version_tuple(normalized):
        return None
    if "carbon" in normalized:
        return None
    if "neon" in normalized:
        return "neon"
    if normalized.startswith("grok"):
        return "grok-fast" if "fast" in normalized else "grok"
    if normalized.startswith("fable"):
        return "fable"
    if normalized.startswith("opus"):
        return "opus"
    if normalized.startswith("composer"):
        return "composer-fast" if "fast" in normalized else "composer"
    return None


def _normalize_model_reference(value: object, *, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise RoutingConfigError(f"{label} must be a non-empty string")
    stripped = value.strip()
    normalized = stripped.lower()
    if normalized in KNOWN_MODEL_ALIASES:
        return normalized
    family = _family_alias(normalized)
    if family is not None:
        return family
    if normalized.startswith(("composer", "opus", "grok", "fable")):
        raise RoutingConfigError(f"unknown model alias or id in {label}: {value!r}")
    if _EXPLICIT_MODEL_ID_PATTERN.fullmatch(stripped):
        return stripped
    raise RoutingConfigError(f"unknown model alias or id in {label}: {value!r}")


def _parse_score(value: object, *, label: str) -> int:
    try:
        score = int(value)
    except (TypeError, ValueError) as exc:
        raise RoutingConfigError(f"{label} must be an integer (got: {value!r})") from exc
    if score < MIN_COMPLEXITY_SCORE or score > MAX_COMPLEXITY_SCORE:
        raise RoutingConfigError(
            f"{label} must be between {MIN_COMPLEXITY_SCORE} and "
            f"{MAX_COMPLEXITY_SCORE} (got: {score})"
        )
    return score


def _parse_routing_rule(raw: object, *, index: int) -> RoutingRule:
    if not isinstance(raw, dict):
        raise RoutingConfigError(f"routing.rules[{index}] must be a table")
    min_score = _parse_score(raw.get("min_score"), label=f"routing.rules[{index}].min_score")
    max_score = _parse_score(raw.get("max_score"), label=f"routing.rules[{index}].max_score")
    if min_score > max_score:
        raise RoutingConfigError(
            f"routing.rules[{index}] has reversed range: "
            f"min_score ({min_score}) > max_score ({max_score})"
        )
    model = _normalize_model_reference(
        raw.get("model"),
        label=f"routing.rules[{index}].model",
    )
    return RoutingRule(min_score=min_score, max_score=max_score, model=model)


def _validate_non_overlapping_rules(rules: Sequence[RoutingRule]) -> None:
    for left_index, left in enumerate(rules):
        for right in rules[left_index + 1 :]:
            if left.min_score <= right.max_score and right.min_score <= left.max_score:
                raise RoutingConfigError(
                    "routing rules have overlapping score bands: "
                    f"{left.min_score}-{left.max_score} and "
                    f"{right.min_score}-{right.max_score}"
                )


def _parse_routing_fallback(raw: object) -> RoutingFallback:
    if not isinstance(raw, dict):
        raise RoutingConfigError("routing.fallback must be a table")
    model_raw = raw.get("model")
    missing_raw = raw.get("missing_score")
    model = (
        _normalize_model_reference(model_raw, label="routing.fallback.model")
        if model_raw is not None
        else None
    )
    missing_score = (
        _normalize_model_reference(
            missing_raw,
            label="routing.fallback.missing_score",
        )
        if missing_raw is not None
        else None
    )
    missing_tier_raw = raw.get("missing_tier")
    missing_tier = (
        _normalize_model_reference(
            missing_tier_raw,
            label="routing.fallback.missing_tier",
        )
        if missing_tier_raw is not None
        else None
    )
    if model is None and missing_score is None and missing_tier is None:
        raise RoutingConfigError(
            "routing.fallback must include at least one of model, missing_score, "
            "or missing_tier"
        )
    return RoutingFallback(
        model=model,
        missing_score=missing_score,
        missing_tier=missing_tier,
    )


def _parse_tier(raw: object | None, *, field: str) -> str:
    if raw is None:
        return "standard"
    if not isinstance(raw, str) or not raw.strip():
        raise RoutingConfigError(f"routing.{field} must be a non-empty string")
    tier = raw.strip()
    normalized = tier.lower()
    if normalized in {"standard", "fast"}:
        return normalized
    if _EXPLICIT_MODEL_ID_PATTERN.fullmatch(tier):
        return tier
    raise RoutingConfigError(
        f"routing.{field} must be 'standard', 'fast', or an explicit model id "
        f"(got: {raw!r})"
    )


def _parse_composer_tier(raw: object | None) -> str:
    return _parse_tier(raw, field="composer_tier")


def _parse_grok_tier(raw: object | None) -> str:
    return _parse_tier(raw, field="grok_tier")


_ROUTING_TIER_KEYS: frozenset[str] = frozenset({"low", "medium", "high"})


def _parse_routing_tiers(raw: object | None) -> dict[str, str] | None:
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise RoutingConfigError("routing.tiers must be a table")
    if not raw:
        return None
    parsed: dict[str, str] = {}
    for key, value in raw.items():
        if not isinstance(key, str):
            raise RoutingConfigError(f"routing.tiers unknown key: {key!r}")
        if key not in _ROUTING_TIER_KEYS:
            raise RoutingConfigError(f"routing.tiers unknown key: {key}")
        parsed[key] = _normalize_model_reference(
            value,
            label=f"routing.tiers.{key}",
        )
    return parsed


def parse_routing_config(data: Mapping[str, Any]) -> RoutingConfig:
    """Parse and validate a routing config mapping from TOML or JSON."""
    rules_raw = data.get("rules", [])
    if rules_raw is None:
        rules_raw = []
    if not isinstance(rules_raw, list):
        raise RoutingConfigError("routing.rules must be an array")

    raw_tiers = _parse_routing_tiers(data.get("tiers"))
    if raw_tiers and rules_raw:
        raise RoutingConfigError("routing.tiers and routing.rules cannot both be set")

    escalate_on_failure_raw = data.get("escalate_on_failure", True)
    if not isinstance(escalate_on_failure_raw, bool):
        raise RoutingConfigError("routing.escalate_on_failure must be a boolean")
    escalate_on_failure = escalate_on_failure_raw

    rules = tuple(_parse_routing_rule(item, index=index) for index, item in enumerate(rules_raw))
    _validate_non_overlapping_rules(rules)

    fallback_raw = data.get("fallback")
    fallback = _parse_routing_fallback(fallback_raw) if fallback_raw is not None else None

    composer_tier = _parse_composer_tier(data.get("composer_tier"))
    grok_tier = _parse_grok_tier(data.get("grok_tier"))
    opus_enabled_raw = data.get("opus_enabled", True)
    if not isinstance(opus_enabled_raw, bool):
        raise RoutingConfigError("routing.opus_enabled must be a boolean")
    opus_enabled = opus_enabled_raw
    fable_enabled_raw = data.get("fable_enabled", True)
    if not isinstance(fable_enabled_raw, bool):
        raise RoutingConfigError("routing.fable_enabled must be a boolean")
    fable_enabled = fable_enabled_raw
    advanced_model = _parse_advanced_model(data.get("advanced_model"))

    tier_overrides: TierRoutingOverrides | None = None
    if raw_tiers:
        tier_overrides = TierRoutingOverrides(
            low=raw_tiers.get("low"),
            medium=raw_tiers.get("medium"),
            high=raw_tiers.get("high"),
        )

    return RoutingConfig(
        rules=rules,
        fallback=fallback,
        composer_tier=composer_tier,
        grok_tier=grok_tier,
        opus_enabled=opus_enabled,
        fable_enabled=fable_enabled,
        advanced_model=advanced_model,
        tiers=tier_overrides,
        escalate_on_failure=escalate_on_failure,
    )


def _parse_advanced_model(raw: object | None) -> str | None:
    if raw is None:
        return None
    if not isinstance(raw, str) or not raw.strip():
        raise RoutingConfigError(
            "routing.advanced_model must be neon, opus, fable, or grok"
        )
    normalized = raw.strip().lower()
    aliases = {
        "neon": "neon",
        "gemini-neon": "neon",
        "gemini-4-neon": "neon",
        "opus": "opus",
        "opus-high-thinking": "opus",
        "fable": "fable",
        "fable-high-thinking": "fable",
        "grok": "grok",
        "grok-standard": "grok",
    }
    chosen = aliases.get(normalized, normalized)
    if chosen not in ADVANCED_MODEL_CHOICES:
        raise RoutingConfigError(
            "routing.advanced_model must be neon, opus, fable, or grok "
            f"(got: {raw!r})"
        )
    return chosen


def effective_advanced_model(
    routing_config: RoutingConfig | None,
    *,
    fable_enabled: bool = True,
    opus_enabled: bool = True,
) -> str:
    """Family used for complexity 9–10.

    Missing ``advanced_model`` keeps the previous default: Fable, or Grok when
    Fable is disabled. A saved family is not replaced by a newer different family.
    """
    chosen = routing_config.advanced_model if routing_config is not None else None
    if not chosen:
        return "grok" if not fable_enabled else "fable"
    if chosen == "fable" and not fable_enabled:
        return "grok"
    if chosen == "opus" and not opus_enabled:
        return "grok"
    return chosen


def load_routing_config_from_json(path: Path) -> RoutingConfig:
    """Load routing rules from a standalone JSON file."""
    if not path.is_file():
        raise RoutingConfigError(f"routing config file not found: {path}")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise RoutingConfigError(f"invalid routing JSON in {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise RoutingConfigError(f"routing JSON root must be an object: {path}")
    return parse_routing_config(data)


def _grok_for_tier(
    capabilities: ModelCapabilities,
    *,
    tier: ModelTier | None,
) -> ModelSelection | None:
    """Standard Grok for medium/low; advanced preset (or standard) for high."""
    if not capabilities.grok_available:
        return None
    if tier == "high":
        return capabilities.grok_advanced or capabilities.grok
    return capabilities.grok


def resolve_model_alias(
    model_ref: str,
    *,
    capabilities: ModelCapabilities,
    grok_tier: str = "standard",
) -> tuple[ModelSelection, bool, bool, bool, bool]:
    """
    Resolve a model alias or explicit id to a ``ModelSelection``.

    Returns ``(selection, used_opus, used_fable, used_grok, used_neon)``.
    """
    canonical = _ALIAS_TO_CANONICAL.get(model_ref.lower(), model_ref)
    if canonical == "composer-standard":
        return capabilities.composer_standard, False, False, False, False
    if canonical == "composer-fast":
        if capabilities.composer_fast is not None:
            return capabilities.composer_fast, False, False, False, False
        return capabilities.composer_standard, False, False, False, False
    if canonical == "grok-standard":
        # Respect run-level grok_tier when rules say "grok" / "grok-standard".
        preferred = capabilities.grok
        if grok_tier.lower() == "fast" and capabilities.grok_fast is not None:
            preferred = capabilities.grok_fast
        elif capabilities.grok_standard is not None:
            preferred = capabilities.grok_standard
        if preferred is not None:
            return preferred, False, False, True, False
        return capabilities.composer, False, False, False, False
    if canonical == "grok-fast":
        if capabilities.grok_fast is not None:
            return capabilities.grok_fast, False, False, True, False
        if capabilities.grok_standard is not None:
            return capabilities.grok_standard, False, False, True, False
        if capabilities.grok is not None:
            return capabilities.grok, False, False, True, False
        return capabilities.composer, False, False, False, False
    if canonical == "fable-high-thinking":
        if capabilities.fable_available and capabilities.fable is not None:
            return capabilities.fable, False, True, False, False
        return capabilities.composer, False, False, False, False
    if canonical == "opus-high-thinking":
        if capabilities.opus_available and capabilities.opus is not None:
            return capabilities.opus, True, False, False, False
        return capabilities.composer, False, False, False, False
    if canonical == "grok-advanced":
        preferred = capabilities.grok_advanced or capabilities.grok
        if preferred is not None:
            return preferred, False, False, True, False
        return capabilities.composer, False, False, False, False
    if canonical == "neon-high":
        if capabilities.neon_available and capabilities.neon is not None:
            return capabilities.neon, False, False, False, True
        return capabilities.composer, False, False, False, False
    return ModelSelection(id=model_ref), False, False, False, False


def resolve_model_for_score(
    score: int | None,
    *,
    routing_config: RoutingConfig | None,
    capabilities: ModelCapabilities,
    default_model: str,
    opus_enabled: bool = True,
    fable_enabled: bool = True,
    advanced_model: str | None = None,
) -> RoutingDecision:
    """Resolve a runtime model for a complexity score."""
    advanced = advanced_model or effective_advanced_model(
        routing_config,
        fable_enabled=fable_enabled,
        opus_enabled=opus_enabled,
    )
    if routing_config is None or not routing_config.uses_custom_rules:
        user_chose_grok = (
            routing_config is not None and routing_config.advanced_model == "grok"
        )
        return _resolve_legacy_score(
            score,
            capabilities=capabilities,
            default_model=default_model,
            advanced=advanced,
            grok_is_substitute=advanced == "grok" and not user_chose_grok,
        )
    return _resolve_configured_score(
        score,
        routing_config=routing_config,
        capabilities=capabilities,
        default_model=default_model,
        opus_enabled=opus_enabled,
        fable_enabled=fable_enabled,
    )


def _resolve_legacy_score(
    score: int | None,
    *,
    capabilities: ModelCapabilities,
    default_model: str,
    advanced: str,
    grok_is_substitute: bool = False,
) -> RoutingDecision:
    """
    Default bands (no custom ``[[routing.rules]]``):

    - 1–5 → Composer (tier from ``composer_tier``)
    - 6–8 → Grok (tier from ``grok_tier``)
    - 9–10 → ``advanced`` family (neon, opus, fable, or grok)
    """
    if score is None:
        return RoutingDecision(
            model=capabilities.composer,
            complexity_score=None,
            used_opus=False,
            fallback=True,
        )

    if score <= COMPOSER_COMPLEXITY_MAX:
        return RoutingDecision(
            model=capabilities.composer,
            complexity_score=score,
            used_opus=False,
        )

    if GROK_COMPLEXITY_MIN <= score <= GROK_COMPLEXITY_MAX:
        if capabilities.grok_available and capabilities.grok is not None:
            return RoutingDecision(
                model=capabilities.grok,
                complexity_score=score,
                used_opus=False,
                used_grok=True,
            )
        return RoutingDecision(
            model=capabilities.composer,
            complexity_score=score,
            used_opus=False,
            fallback=True,
        )

    return _resolve_advanced_band(
        score,
        capabilities=capabilities,
        default_model=default_model,
        advanced=advanced,
        grok_is_substitute=grok_is_substitute,
        tier="high",
    )


def _resolve_advanced_band(
    score: int,
    *,
    capabilities: ModelCapabilities,
    default_model: str,
    advanced: str,
    grok_is_substitute: bool = False,
    tier: ModelTier | None = "high",
) -> RoutingDecision:
    """Pick the configured 9–10 family, then Grok, then the default model."""
    if advanced == "neon" and capabilities.neon_available and capabilities.neon is not None:
        return RoutingDecision(
            model=capabilities.neon,
            complexity_score=score,
            used_opus=False,
            used_neon=True,
        )
    if advanced == "opus" and capabilities.opus_available and capabilities.opus is not None:
        return RoutingDecision(
            model=capabilities.opus,
            complexity_score=score,
            used_opus=True,
        )
    if advanced == "fable" and capabilities.fable_available and capabilities.fable is not None:
        return RoutingDecision(
            model=capabilities.fable,
            complexity_score=score,
            used_opus=False,
            used_fable=True,
        )
    grok_model = _grok_for_tier(capabilities, tier=tier)
    if advanced == "grok" and grok_model is not None:
        return RoutingDecision(
            model=grok_model,
            complexity_score=score,
            used_opus=False,
            used_grok=True,
            fallback=grok_is_substitute,
        )

    if grok_model is not None:
        return RoutingDecision(
            model=grok_model,
            complexity_score=score,
            used_opus=False,
            used_grok=True,
            fallback=True,
        )

    fallback = ModelSelection.from_value(default_model)
    return RoutingDecision(
        model=fallback,
        complexity_score=score,
        used_opus=False,
        fallback=True,
    )


def _resolve_configured_score(
    score: int | None,
    *,
    routing_config: RoutingConfig,
    capabilities: ModelCapabilities,
    default_model: str,
    opus_enabled: bool = True,
    fable_enabled: bool = True,
) -> RoutingDecision:
    fallback_ref = (
        routing_config.fallback.model if routing_config.fallback is not None else None
    )
    missing_ref = (
        routing_config.fallback.missing_score
        if routing_config.fallback is not None
        else None
    )
    grok_tier = routing_config.grok_tier

    if score is None:
        model_ref = missing_ref or fallback_ref or default_model
        model, used_opus, used_fable, used_grok, used_neon = resolve_model_alias(
            model_ref,
            capabilities=capabilities,
            grok_tier=grok_tier,
        )
        return RoutingDecision(
            model=model,
            complexity_score=None,
            used_opus=used_opus,
            used_fable=used_fable,
            used_grok=used_grok,
            used_neon=used_neon,
            fallback=True,
        )

    matched_rule: RoutingRule | None = None
    for rule in routing_config.rules:
        if rule.min_score <= score <= rule.max_score:
            matched_rule = rule
            break

    if matched_rule is None:
        model_ref = fallback_ref or default_model
        model, used_opus, used_fable, used_grok, used_neon = resolve_model_alias(
            model_ref,
            capabilities=capabilities,
            grok_tier=grok_tier,
        )
        return RoutingDecision(
            model=model,
            complexity_score=score,
            used_opus=used_opus,
            used_fable=used_fable,
            used_grok=used_grok,
            used_neon=used_neon,
            fallback=True,
        )

    canonical = _ALIAS_TO_CANONICAL.get(
        matched_rule.model.lower(),
        matched_rule.model,
    )
    wants_opus = canonical == "opus-high-thinking"
    wants_fable = canonical == "fable-high-thinking"
    wants_neon = canonical == "neon-high"

    def _premium_substitute() -> RoutingDecision:
        """When Fable/Opus is gated or unavailable, prefer Grok then fallback."""
        grok_model = _grok_for_tier(capabilities, tier="high")
        if grok_model is not None:
            return RoutingDecision(
                model=grok_model,
                complexity_score=score,
                used_opus=False,
                used_grok=True,
                fallback=True,
            )
        model_ref = fallback_ref or default_model
        model, used_opus, used_fable, used_grok, used_neon = resolve_model_alias(
            model_ref,
            capabilities=capabilities,
            grok_tier=grok_tier,
        )
        return RoutingDecision(
            model=model,
            complexity_score=score,
            used_opus=used_opus,
            used_fable=used_fable,
            used_grok=used_grok,
            used_neon=used_neon,
            fallback=True,
        )

    if wants_opus and not opus_enabled:
        return _premium_substitute()
    if wants_fable and not fable_enabled:
        return _premium_substitute()

    model, used_opus, used_fable, used_grok, used_neon = resolve_model_alias(
        matched_rule.model,
        capabilities=capabilities,
        grok_tier=grok_tier,
    )
    if wants_opus and not used_opus:
        return _premium_substitute()
    if wants_fable and not used_fable:
        return _premium_substitute()
    if wants_neon and not used_neon:
        return _premium_substitute()

    return RoutingDecision(
        model=model,
        complexity_score=score,
        used_opus=used_opus,
        used_fable=used_fable,
        used_grok=used_grok,
        used_neon=used_neon,
        fallback=False,
    )


def resolve_model_for_tier(
    tier: ModelTier | None,
    *,
    capabilities: ModelCapabilities,
    routing_config: RoutingConfig | None,
    default_model: str,
    opus_enabled: bool = True,
    fable_enabled: bool = True,
    neon_enabled: bool = True,
    advanced_model: str | None = None,
) -> RoutingDecision:
    """Resolve a runtime model for a complexity tier."""
    grok_tier = routing_config.grok_tier if routing_config is not None else "standard"
    fallback_cfg = routing_config.fallback if routing_config is not None else None

    if tier is None:
        model_ref = None
        if fallback_cfg is not None:
            model_ref = (
                fallback_cfg.missing_tier
                or fallback_cfg.missing_score
                or fallback_cfg.model
            )
        if model_ref:
            model, used_opus, used_fable, used_grok, used_neon = resolve_model_alias(
                model_ref,
                capabilities=capabilities,
                grok_tier=grok_tier,
            )
        else:
            model = capabilities.composer
            used_opus = used_fable = used_grok = used_neon = False
        return RoutingDecision(
            model=model,
            complexity_score=None,
            used_opus=used_opus,
            used_fable=used_fable,
            used_grok=used_grok,
            used_neon=used_neon,
            fallback=True,
            model_tier=None,
        )

    override: str | None = None
    if routing_config is not None and routing_config.tiers is not None:
        override = getattr(routing_config.tiers, tier)

    if override:
        return _resolve_tier_override(
            tier,
            override,
            capabilities=capabilities,
            grok_tier=grok_tier,
            fallback_ref=fallback_cfg.model if fallback_cfg is not None else None,
            default_model=default_model,
            opus_enabled=opus_enabled,
            fable_enabled=fable_enabled,
            neon_enabled=neon_enabled,
        )

    if tier == "low":
        return RoutingDecision(
            model=capabilities.composer,
            complexity_score=None,
            used_opus=False,
            model_tier="low",
        )

    if tier == "medium":
        if capabilities.grok is not None:
            return RoutingDecision(
                model=capabilities.grok,
                complexity_score=None,
                used_opus=False,
                used_grok=True,
                model_tier="medium",
            )
        return RoutingDecision(
            model=capabilities.composer,
            complexity_score=None,
            used_opus=False,
            fallback=True,
            model_tier="medium",
        )

    advanced = advanced_model or effective_advanced_model(
        routing_config,
        fable_enabled=fable_enabled,
        opus_enabled=opus_enabled,
    )
    if advanced == "neon" and not neon_enabled:
        advanced = "grok"
    user_chose_grok = (
        routing_config is not None and routing_config.advanced_model == "grok"
    )
    decision = _resolve_advanced_band(
        tier_to_legacy_score("high"),
        capabilities=capabilities,
        default_model=default_model,
        advanced=advanced,
        grok_is_substitute=advanced == "grok" and not user_chose_grok,
        tier="high",
    )
    return replace(decision, model_tier="high")


def _resolve_tier_override(
    tier: ModelTier,
    model_ref: str,
    *,
    capabilities: ModelCapabilities,
    grok_tier: str,
    fallback_ref: str | None,
    default_model: str,
    opus_enabled: bool,
    fable_enabled: bool,
    neon_enabled: bool,
) -> RoutingDecision:
    """Apply one ``[routing.tiers]`` alias with the same gates as custom rules."""
    canonical = _ALIAS_TO_CANONICAL.get(model_ref.lower(), model_ref)
    wants_opus = canonical == "opus-high-thinking"
    wants_fable = canonical == "fable-high-thinking"
    wants_neon = canonical == "neon-high"

    def _premium_substitute() -> RoutingDecision:
        grok_model = _grok_for_tier(capabilities, tier=tier)
        if grok_model is not None:
            return RoutingDecision(
                model=grok_model,
                complexity_score=None,
                used_opus=False,
                used_grok=True,
                fallback=True,
                model_tier=tier,
            )
        substitute_ref = fallback_ref or default_model
        model, used_opus, used_fable, used_grok, used_neon = resolve_model_alias(
            substitute_ref,
            capabilities=capabilities,
            grok_tier=grok_tier,
        )
        return RoutingDecision(
            model=model,
            complexity_score=None,
            used_opus=used_opus,
            used_fable=used_fable,
            used_grok=used_grok,
            used_neon=used_neon,
            fallback=True,
            model_tier=tier,
        )

    if wants_opus and not opus_enabled:
        return _premium_substitute()
    if wants_fable and not fable_enabled:
        return _premium_substitute()
    if wants_neon and not neon_enabled:
        return _premium_substitute()

    model, used_opus, used_fable, used_grok, used_neon = resolve_model_alias(
        model_ref,
        capabilities=capabilities,
        grok_tier=grok_tier,
    )
    if wants_opus and not used_opus:
        return _premium_substitute()
    if wants_fable and not used_fable:
        return _premium_substitute()
    if wants_neon and not used_neon:
        return _premium_substitute()

    return RoutingDecision(
        model=model,
        complexity_score=None,
        used_opus=used_opus,
        used_fable=used_fable,
        used_grok=used_grok,
        used_neon=used_neon,
        fallback=False,
        model_tier=tier,
    )


class ModelRouter:
    """Resolve runtime model from complexity scores and account capabilities."""

    def __init__(
        self,
        *,
        default_model: str = DEFAULT_MODEL,
        complexity_report: ComplexityReport | None = None,
        capabilities: ModelCapabilities | None = None,
        routing_config: RoutingConfig | None = None,
        list_models: Callable[..., list[SDKModel]] | None = None,
        api_key: str | None = None,
        report_problem: Literal["missing", "invalid"] | None = None,
    ) -> None:
        self._default_model = (
            default_model.strip() if default_model.strip() else DEFAULT_MODEL
        )
        self._report = complexity_report or ComplexityReport(scores={})
        self._routing_config = routing_config
        composer_tier = (
            routing_config.composer_tier
            if routing_config is not None
            else "standard"
        )
        grok_tier = (
            routing_config.grok_tier if routing_config is not None else "standard"
        )
        self._capabilities = capabilities or discover_model_capabilities(
            list_models=list_models,
            api_key=api_key,
            composer_tier=composer_tier,
            grok_tier=grok_tier,
        )
        self._opus_warned = False
        self._fable_warned = False
        self._grok_warned = False
        self._opus_runtime_enabled = True
        self._fable_runtime_enabled = True
        self._neon_runtime_enabled = True
        self.report_problem = report_problem

    @classmethod
    def from_paths(
        cls,
        *,
        complexity_report_path: Path | None,
        default_model: str = DEFAULT_MODEL,
        routing_config: RoutingConfig | None = None,
        list_models: Callable[..., list[SDKModel]] | None = None,
        api_key: str | None = None,
    ) -> ModelRouter:
        loaded = inspect_complexity_report(complexity_report_path)
        return cls(
            default_model=default_model,
            complexity_report=loaded.report,
            routing_config=routing_config,
            list_models=list_models,
            api_key=api_key,
            report_problem=loaded.problem,
        )

    @property
    def capabilities(self) -> ModelCapabilities:
        return self._capabilities

    @property
    def complexity_report(self) -> ComplexityReport:
        return self._report

    @property
    def routing_config(self) -> RoutingConfig | None:
        return self._routing_config

    def _warn_opus_unavailable_once(self) -> None:
        if self._opus_warned:
            return
        self._opus_warned = True
        logger.warning(_OPUS_UNAVAILABLE_WARNING, self._default_model)

    def _warn_fable_unavailable_once(self) -> None:
        if self._fable_warned:
            return
        self._fable_warned = True
        logger.warning(_FABLE_UNAVAILABLE_WARNING, self._default_model)

    def _warn_grok_unavailable_once(self) -> None:
        if self._grok_warned:
            return
        self._grok_warned = True
        logger.warning(_GROK_UNAVAILABLE_WARNING, self._default_model)

    def disable_opus_runtime(self) -> None:
        """Disable Opus for the remainder of this run (e.g. after billing failure)."""
        self._opus_runtime_enabled = False

    def disable_fable_runtime(self) -> None:
        """Disable Fable for the remainder of this run (e.g. after billing failure)."""
        self._fable_runtime_enabled = False

    def disable_neon_runtime(self) -> None:
        """Disable Neon for the remainder of this run (e.g. after billing failure)."""
        self._neon_runtime_enabled = False

    def disable_premium_runtime(self) -> None:
        """Disable Fable, Opus, and Neon after a premium-model billing failure."""
        self.disable_fable_runtime()
        self.disable_opus_runtime()
        self.disable_neon_runtime()

    @property
    def opus_runtime_enabled(self) -> bool:
        return self._opus_runtime_enabled

    @property
    def fable_runtime_enabled(self) -> bool:
        return self._fable_runtime_enabled

    @property
    def neon_runtime_enabled(self) -> bool:
        return self._neon_runtime_enabled

    def next_fallback_model(
        self,
        failed_model_id: str,
        *,
        excluded_model_ids: Collection[str] = (),
    ) -> ModelSelection | None:
        """Pick the next cross-provider model after ``failed_model_id``."""
        return resolve_fallback_model(
            failed_model_id,
            excluded_model_ids=excluded_model_ids,
            capabilities=self._capabilities,
        )

    def route(
        self,
        task_id: int,
        *,
        min_tier: ModelTier | None = None,
    ) -> RoutingDecision:
        """
        Select a runtime model for a parent task id.

        ``min_tier`` raises the report tier and never lowers it. Custom
        ``[[routing.rules]]`` still resolve by score; otherwise the effective
        tier selects the model.
        """
        base_tier = self._report.tier_for(task_id)
        score = self._report.score_for(task_id)
        effective_tier = max_model_tier(base_tier, min_tier)
        if min_tier is not None and (
            effective_tier != base_tier or base_tier is None
        ):
            escalated_from: ModelTier | None = base_tier or "low"
        else:
            escalated_from = None
        config_opus_enabled = (
            self._routing_config.opus_enabled
            if self._routing_config is not None
            else True
        )
        config_fable_enabled = (
            self._routing_config.fable_enabled
            if self._routing_config is not None
            else True
        )
        opus_enabled = config_opus_enabled and self._opus_runtime_enabled
        fable_enabled = config_fable_enabled and self._fable_runtime_enabled
        advanced = effective_advanced_model(
            self._routing_config,
            fable_enabled=fable_enabled,
            opus_enabled=opus_enabled,
        )
        if advanced == "neon" and not self._neon_runtime_enabled:
            advanced = "grok"
        if (
            self._routing_config is not None
            and self._routing_config.uses_custom_rules
        ):
            if escalated_from is None and score is not None:
                effective_score: int | None = score
            elif effective_tier is not None:
                effective_score = tier_to_legacy_score(effective_tier)
            else:
                effective_score = None
            decision = resolve_model_for_score(
                effective_score,
                routing_config=self._routing_config,
                capabilities=self._capabilities,
                default_model=self._default_model,
                opus_enabled=opus_enabled,
                fable_enabled=fable_enabled,
                advanced_model=advanced,
            )
            decision = replace(
                decision,
                model_tier=effective_tier,
                escalated_from=escalated_from,
            )
        else:
            decision = resolve_model_for_tier(
                effective_tier,
                routing_config=self._routing_config,
                capabilities=self._capabilities,
                default_model=self._default_model,
                opus_enabled=opus_enabled,
                fable_enabled=fable_enabled,
                neon_enabled=self._neon_runtime_enabled,
                advanced_model=advanced,
            )
            decision = replace(
                decision,
                complexity_score=score,
                escalated_from=escalated_from,
            )

        if decision.fallback and (
            self._routing_config is None
            or not self._routing_config.uses_custom_rules
        ):
            is_medium = decision.model_tier == "medium" or (
                decision.complexity_score is not None
                and GROK_COMPLEXITY_MIN
                <= decision.complexity_score
                <= GROK_COMPLEXITY_MAX
            )
            is_high = decision.model_tier == "high" or (
                decision.complexity_score is not None
                and decision.complexity_score >= FABLE_COMPLEXITY_MIN
            )
            if is_medium and not decision.used_grok:
                self._warn_grok_unavailable_once()
            elif (
                is_high
                and not decision.used_fable
                and not decision.used_opus
                and not decision.used_grok
                and not decision.used_neon
            ):
                self._warn_fable_unavailable_once()

        return decision
