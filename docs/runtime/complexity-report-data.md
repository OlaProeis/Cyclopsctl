# Complexity report data model

`src/cyclopsctl/routing.py` reads `.cyclopsctl/reports/complexity-report.json` for per-task routing hints. Task 2 of the model-tier phase extends the in-memory shape so reports can carry explicit capability tiers and oversized flags while legacy score-only rows keep working.

## `ComplexityReport`

| Field | Type | Role |
|-------|------|------|
| `scores` | `Mapping[int, int]` | Legacy `complexityScore` per parent task id (unchanged) |
| `tiers` | `Mapping[int, ModelTier]` | Optional explicit `modelTier` from analysis (default empty) |
| `oversized` | `Mapping[int, bool]` | Optional oversized flag per task (default empty) |

Constructors that pass only `scores={...}` remain valid; new fields default to empty mappings.

### Lookup helpers

| Method | Behavior |
|--------|----------|
| `score_for(task_id)` | `scores.get(task_id)` |
| `tier_for(task_id)` | Explicit tier when present; else `legacy_score_to_tier(score)` when a score exists; else `None` |
| `is_oversized(task_id)` | `oversized.get(task_id, False)` |

Tier derivation for legacy rows uses the same bands as `legacy_score_to_tier` (see `docs/runtime/model-tier.md`).

## Parsing

| Function | Role |
|----------|------|
| `parse_complexity_payload(data)` | **Unchanged** — returns `dict[int, int]` of parent `taskId` → `complexityScore` only |
| `parse_complexity_report_data(data)` | Walks `complexityAnalysis`; skips non-dict entries; tolerates bad `modelTier` values (ignored per entry); requires `bool` for `oversized`; returns a full `ComplexityReport` |
| `inspect_complexity_report(path)` | Loads JSON and returns `ComplexityReportLoad` built via `parse_complexity_report_data` |
| `load_complexity_report(path)` | `.report` from `inspect_complexity_report` |

Each analysis entry may include any combination of `taskId`, `modelTier`, `complexityScore`, and `oversized`. Entries without a parseable `taskId` are skipped.

## Out of scope (later model-tier tasks)

- `[routing]` tier overrides, `ModelRouter.route(..., min_tier=...)`, and runtime tier escalation still use scores or future wiring; this task does not change routing bands.

## Tests

```bash
python -m pytest tests/test_routing.py -k "complexity_report or parse_complexity"
```

## Related

- Canonical tiers: `docs/runtime/model-tier.md`
- Score bands and `ModelRouter`: `docs/runtime/model-routing.md`
- Phase goals: `docs/prd-model-tier-routing.md`