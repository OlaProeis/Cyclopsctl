# Tier routing types (`TierRoutingOverrides`)

Typed config and decision fields in `src/cyclopsctl/routing.py` for capability-tier routing. Parsing of TOML keys is described in `docs/setup/tier-routing-config.md`. Tier resolution is `docs/runtime/tier-aware-routing.md`. Loop escalation is `docs/runtime/runtime-tier-escalation.md`.

## `TierRoutingOverrides`

Frozen dataclass with optional model references per tier:

| Field | Type | Meaning |
|-------|------|---------|
| `low` | `str \| None` | Override for `low` tier tasks |
| `medium` | `str \| None` | Override for `medium` tier tasks |
| `high` | `str \| None` | Override for `high` tier tasks |

Values are normalized model aliases or explicit ids (same validation as `[[routing.rules]]`). Instances are hashable for use inside frozen `RoutingConfig`.

`parse_routing_config` maps a non-empty `[routing.tiers]` table to `RoutingConfig.tiers`; omitted keys stay `None`.

## `RoutingConfig`

Besides legacy score-band rules and tier flags (`composer_tier`, `grok_tier`, …), tier mode adds:

| Field | Default | Role |
|-------|---------|------|
| `tiers` | `None` | `TierRoutingOverrides` from `[routing.tiers]` |
| `escalate_on_failure` | `True` | When `false`, disables runtime tier escalation for the run (`loop._escalate_task_tier`) |

`[routing.tiers]` and non-empty `[[routing.rules]]` cannot coexist; load raises `RoutingConfigError`.

## `RoutingDecision`

Each cycle’s model choice includes optional tier metadata (defaults preserve existing call sites):

| Field | Type | Role |
|-------|------|------|
| `model_tier` | `ModelTier \| None` | Tier used for this decision |
| `escalated_from` | `ModelTier \| None` | Prior tier when escalation bumped the run |

`ModelRouter.route` sets both fields. Custom `[[routing.rules]]` still resolve by score, then attach `model_tier` and `escalated_from`. The default path sets them inside `resolve_model_for_tier`. See `docs/runtime/tier-aware-routing.md`.

## Tests

```bash
python -m pytest tests/test_routing.py -k "tier_routing_overrides or routing_config_accepts_tier or routing_decision_model_tier or parse_routing_config_tiers"
```

`tests/test_config.py` covers TOML parse of `[routing.tiers]` into `TierRoutingOverrides`.

## Related

- Canonical `ModelTier` helpers: `docs/runtime/model-tier.md`
- Config keys and validation: `docs/setup/tier-routing-config.md`
- Product direction: `docs/archive/prd-model-tier-routing.md`