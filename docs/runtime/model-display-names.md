# Model display names

Human-readable model labels for diagnostics and (in follow-on wiring) run observability live in `src/cyclopsctl/models.py`.

## `format_model_display_name`

```python
format_model_display_name(selection: ModelSelection) -> str
```

Builds a short label from a routed `ModelSelection`:

| Input signal | Display effect |
|--------------|----------------|
| `fast=true` in variant params | Appends `-fast` to the base id when the id does not already end with `-fast` or `_fast` |
| Extended context (`context` / `context_window` ≥ 500k, `1m`, etc.) | Adds the param value to a parenthetical qualifier list |
| Max-mode toggle (`max` / `max_mode` truthy) | Adds `max` to qualifiers |
| `effort` of `xhigh` or `max` (after `_canonical_effort`) | Adds that effort to qualifiers |
| Standard `effort=high`, `fast=false`, or empty params | Returns `selection.id` unchanged |

Examples:

- `composer-2.5` + `fast=true` → `composer-2.5-fast`
- `composer-2.5-fast` + `fast=true` → `composer-2.5-fast` (no double suffix)
- `grok-4.7` + `context=500k`, `effort=xhigh` → `grok-4.7 (500k, xhigh)`
- `grok-4.7` + `effort=high`, `fast=true` → `grok-4.7-fast` (high effort is not shown)

Loop, TUI, and cycle logging adoption is described in `docs/prd-model-tier-routing.md` (separate task).

## `format_models_diagnostic` tier section

`cyclopsctl models` (`format_models_diagnostic`) keeps the existing inventory and score-band lines and adds:

- **Grok advanced (tier high / 500k + max effort):** always printed after the main Grok line — resolved `grok_advanced` selection or `not available`
- **Tier mappings** — `low → Composer`, `medium → Grok`, and `high → fable` (default advanced family when `[routing].advanced_model` is not passed into diagnostics) with `format_model_display_name` on each preset

High-tier mapping in diagnostics assumes default advanced `fable` when unset; runtime routing still uses `effective_advanced_model` in `routing.py`.

## Related

- Preset detection: `docs/runtime/model-discovery.md`
- CLI entry: `docs/cli/model-inspection-cli.md`
- Tier routing: `docs/runtime/model-tier.md`, `docs/runtime/model-routing.md`

Tests: `tests/test_models.py` (`test_format_model_display_name_*`, `test_format_models_diagnostic_includes_tier_mappings`).