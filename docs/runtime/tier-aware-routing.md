# Tier-aware model routing

`resolve_model_for_tier` and `ModelRouter.route(..., min_tier=...)` in `src/cyclopsctl/routing.py` choose a runtime model from a capability tier. Score-band routing (`resolve_model_for_score`) stays in place when `RoutingConfig.uses_custom_rules` is true.

## Default bands

| Tier | Model |
|------|--------|
| `low` | `capabilities.composer` |
| `medium` | `capabilities.grok`, or Composer with `fallback=True` when Grok is missing |
| `high` | Existing `_resolve_advanced_band` (`advanced_model`, then Grok advanced or standard Grok, then `default_model`) |

`disable_premium_runtime()` still drops Neon, Fable, and Opus for the rest of the run, so a `high` tier falls through to **`grok_advanced`** (or standard Grok when the catalog has no extended-context variant).

A non-`None` entry on `RoutingConfig.tiers` (`TierRoutingOverrides`) replaces the default for that tier. The alias goes through `resolve_model_alias` with the same Opus, Fable, and Neon gates as custom score rules, including `_premium_substitute` (tier-aware Grok via `_grok_for_tier`, then the configured fallback).

When `tier` is `None`, resolution walks `fallback.missing_tier`, then `fallback.missing_score`, then `fallback.model`, then Composer, and sets `fallback=True`. Every returned decision sets `model_tier` to the tier that was passed in.

## `ModelRouter.route`

`route(task_id, *, min_tier=None)` reads `tier_for` and `score_for`, then sets `effective_tier = max_model_tier(base_tier, min_tier)`. `min_tier` never lowers the report tier.

`escalated_from` is set only when `min_tier` is not `None` and the effective tier differs from the report tier, or the report has no tier. In that case it is the report tier, or `"low"` when the report tier is missing.

- Custom `[[routing.rules]]`: the score stays the report score unless the tier was raised or the score is missing, in which case the score is `tier_to_legacy_score(effective_tier)`. `resolve_model_for_score` runs, then the decision gets `model_tier` and `escalated_from`.
- Otherwise `resolve_model_for_tier(effective_tier, ...)` runs, and the decision keeps the report `complexity_score` plus `escalated_from`.

Runtime loop escalation (`escalate_on_failure`, `_escalate_task_tier`, trigger points) is documented in `docs/runtime/runtime-tier-escalation.md`. Escalating to `high` when Grok is the advanced family upgrades from standard Grok to `grok_advanced` when listed.

## Tests

```bash
python -m pytest tests/test_routing.py -k "resolve_model_for_tier or modelrouter_route_min_tier or routing_tier_overrides_resolve or modelrouter_route_legacy_rules"
```

## Related

- Tier helpers: `docs/runtime/model-tier.md`
- Override types: `docs/runtime/tier-routing-overrides.md`
- Config keys: `docs/setup/tier-routing-config.md`
- Score bands: `docs/runtime/model-routing.md`
- Runtime escalation: `docs/runtime/runtime-tier-escalation.md`
