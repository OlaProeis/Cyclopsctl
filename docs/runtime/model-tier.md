# Model capability tiers (`ModelTier`)

Foundation types in `src/cyclopsctl/routing.py` for the capability-tier routing PRD (`docs/archive/prd-model-tier-routing.md`). `ComplexityReport` stores parsed `modelTier` / `oversized` rows and derives tiers from legacy scores via `legacy_score_to_tier`; see `docs/runtime/complexity-report-data.md`. `ModelRouter.route` consumes those tiers (`docs/runtime/tier-aware-routing.md`). Runtime escalation in `loop.py` is `docs/runtime/runtime-tier-escalation.md`.

## Canonical type

- **`ModelTier`**: `Literal["low", "medium", "high"]`
- **`VALID_MODEL_TIERS`**: `("low", "medium", "high")`
- **`_TIER_RANK`**: `low` → 1, `medium` → 2, `high` → 3 (used by `max_model_tier`)

## Helpers

| Function | Role |
|----------|------|
| `normalize_model_tier(value, *, label="modelTier")` | Strip, lower-case; accept the three tiers case-insensitively; `ValueError` on empty/non-string or unknown values |
| `legacy_score_to_tier(score)` | Map legacy 1–10 scores using `COMPOSER_COMPLEXITY_MAX`, `GROK_COMPLEXITY_MIN`, `GROK_COMPLEXITY_MAX`: ≤5 → `low`, 6–8 → `medium`, else `high` |
| `tier_to_legacy_score(tier)` | Representative legacy scores: `low` → 3, `medium` → 6, `high` → 9 (for round-trips through `legacy_score_to_tier`) |
| `next_higher_tier(tier)` | `low` → `medium`, `medium` → `high`, `high` → `None` |
| `max_model_tier(left, right)` | Higher rank wins; single non-`None` operand wins; both `None` → `None` |

## Tests

`tests/test_routing.py` — filter `tier`:

```bash
python -m pytest tests/test_routing.py -k tier
```

## Related

- Default score bands and `ModelRouter`: `docs/runtime/model-routing.md`
- Phase goals: `docs/archive/prd-model-tier-routing.md`
- Runtime escalation: `docs/runtime/runtime-tier-escalation.md`