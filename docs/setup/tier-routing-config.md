# Tier routing configuration keys

Optional TOML keys for the model-tier routing phase. Parsing lives in `parse_routing_config` (`routing.py`) and `parse_memory_config` (`config.py`); examples are commented in `cyclopsctl.toml.example`. `ModelRouter` applies `[routing.tiers]` and `missing_tier` (`docs/runtime/tier-aware-routing.md`). Loop escalation is `docs/runtime/runtime-tier-escalation.md`; memory nudge tier awareness is a separate task.

## `[routing]`

| Key | Default | Validation |
|-----|---------|------------|
| `escalate_on_failure` | `true` | Strict TOML boolean only (not `"yes"` / `1`); raises `RoutingConfigError` with `routing.escalate_on_failure must be a boolean`. |

When `false`, runtime tier escalation is disabled for the run (`loop._escalate_task_tier`).

## `[routing.tiers]`

Optional per-tier model overrides. Keys must be exactly `low`, `medium`, and/or `high`. Each value is validated with `_normalize_model_reference` (same aliases as `[[routing.rules]]`).

You cannot set `[routing.tiers]` and non-empty `[[routing.rules]]` in the same `[routing]` table. Config load raises `RoutingConfigError`: `routing.tiers and routing.rules cannot both be set`.

`parse_routing_config` stores overrides on `RoutingConfig.tiers` as the frozen `TierRoutingOverrides` dataclass (`docs/runtime/tier-routing-overrides.md`).

## `[routing.fallback]`

| Key | Purpose |
|-----|---------|
| `missing_tier` | Model used when a task has no tier in the complexity report (validated like `model` / `missing_score`). |

At least one of `model`, `missing_score`, or `missing_tier` must be present in the fallback table.

## `[memory]`

| Key | Default | Validation |
|-----|---------|------------|
| `nudge_min_tier` | `"medium"` | `low`, `medium`, or `high` (case-insensitive); invalid values raise `ConfigError`. |

Used in a later task for tier-aware fact nudging alongside legacy `nudge_min_complexity` (1–10). See `docs/workflow/memory-automation.md`.

## Tests

- `tests/test_config.py` — parse and validation cases for the keys above.
- `tests/test_cyclopsctl_toml_example.py` — example file contains documented keys and strips comments to valid TOML.