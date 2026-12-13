# Model display names

Human-readable model labels for diagnostics, cycle logs, the Rich dashboard, and post-run outcomes are built in `src/cyclopsctl/models.py` and emitted from `src/cyclopsctl/loop.py`.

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

## Run loop and dashboard wiring

`loop.py` calls `format_model_display_name(routing.model)` anywhere operators see a model id on a cycle:

| Consumer | Field | Display name? |
|----------|-------|---------------|
| `log.log_cycle_start` / dry-run plan | `model_id` | Yes |
| `CycleLogRecord` / `log.log_cycle` | `model_id` | Yes |
| `CycleOutcome` | `model_id` | Yes |
| Parallel batch dashboard members | `"model"` | Yes |
| `write_transcript_sidecar` | `model` | No — raw `routing.model.id` for tooling |
| `create_local_agent` / `CycleSession` | `ModelSelection` | No — full selection for the SDK |
| Fallback bookkeeping | `tried_models`, `excluded_models_by_task`, `next_fallback_model` | No — raw ids |

`RichCycleLogger.log_cycle_start` copies the string into `RunDashboardState.model_id` unchanged; the **Model** metadata row in `render_dashboard` is display text, not the SDK catalog id. Cloud cycles still use `model_id="cloud"`.

Dashboard behavior: `docs/runtime/cycle-dashboard.md`.

## `format_models_diagnostic` tier section

`cyclopsctl models` (`format_models_diagnostic`) keeps the existing inventory and score-band lines and adds:

- **Grok advanced (tier high / 500k + max effort):** always printed after the main Grok line — resolved `grok_advanced` selection or `not available`
- **Tier mappings** — `low → Composer`, `medium → Grok`, and `high → fable` (default advanced family when `[routing].advanced_model` is not passed into diagnostics) with `format_model_display_name` on each preset

High-tier mapping in diagnostics assumes default advanced `fable` when unset; runtime routing still uses `effective_advanced_model` in `routing.py`.

## Related

- Preset detection: `docs/runtime/model-discovery.md`
- CLI entry: `docs/cli/model-inspection-cli.md`
- Tier routing: `docs/runtime/model-tier.md`, `docs/runtime/model-routing.md`

Tests: `tests/test_models.py` (`test_format_model_display_name_*`, `test_format_models_diagnostic_includes_tier_mappings`); loop/TUI wiring in `tests/test_loop.py` and `tests/test_tui.py` (`test_*display_name*`, `test_sdk_create_agent_uses_raw_id`, `test_tried_models_uses_raw_id`).