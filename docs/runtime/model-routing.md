# Model routing and complexity report

`src/cyclopsctl/routing.py` maps native complexity scores to Cursor runtime models (read-only report, no `tasks.json` writes).

## Complexity report

- **Path:** `CyclopsctlConfig.complexity_report`. When `cyclopsctl.toml` uses the default global `.cyclopsctl/reports/complexity-report.json` (as written by `cyclopsctl init`), `_resolve_complexity_report_setting` in `config.py` resolves `.cyclopsctl/reports/<tag>/complexity-report.json` whenever that per-tag report exists for the active tag; explicit `--complexity-report` flags and custom non-default TOML paths override verbatim.
- **`load_complexity_report(path)`** — reads JSON; returns empty scores if the file is missing or invalid.
- **`inspect_complexity_report(path)`** — same scores plus `problem` of `missing` or `invalid`. When the active tag has tasks, `run_cycles` logs that problem once and shows it on the dashboard. Routing still falls back to Composer. A project with no tasks stays quiet.
- **`parse_complexity_payload`** — legacy helper: `taskId` → `complexityScore` only (signature unchanged).
- **`parse_complexity_report_data`** — builds a `ComplexityReport` with `scores`, optional `tiers`, and `oversized` from `complexityAnalysis`; see `docs/runtime/complexity-report-data.md`.
- **`ComplexityReport.tier_for` / `is_oversized`** — dual-read accessors for explicit tiers or score-derived tiers.

## Default routing (no `[routing]` rules)

When `cyclopsctl.toml` has no `[routing]` section, or the section has no `rules`, default score bands apply:

| Score | Model |
|-------|--------|
| 1–5 | Composer (`composer_tier`: standard or fast) |
| 6–8 | Grok 4.7 (`grok_tier`: standard or fast; default **standard** / `fast=false`) |
| 9–10 | Fable 5.2 high-thinking (not Max Mode) |
| 9–10 when Fable disabled (`--no-fable` / launch prompt) or unavailable | Grok advanced (`grok_advanced` or standard Grok), then `default_model` |
| Missing score / missing report entry | Composer + `fallback=True` |
| Grok unavailable on account | Composer + warning |
| Fable and Grok both unavailable for 9–10 | `default_model` (config) + one warning per `ModelRouter` instance |

## Configuring routing

### TOML (`[routing]` in `cyclopsctl.toml`)

Copy from `cyclopsctl.toml.example`. Loaded into `CyclopsctlConfig.routing` via `config.py`.

| Key | Purpose |
|-----|---------|
| `advanced_model` | `"neon"`, `"opus"`, `"fable"`, or `"grok"` — high-tier / 9–10 model choice (`init` writes `"neon"`; bare default without `[routing]` is Fable) |
| `composer_tier` | `"standard"` (default), `"fast"`, or explicit model id |
| `grok_tier` | `"standard"` (default), `"fast"`, or explicit model id |
| `fable_enabled` | `false` forces fallback for high-complexity Fable rules / default band |
| `opus_enabled` | `false` disables Opus when a custom rule selects Opus |
| `rules_file` | Optional JSON file with `rules` / `fallback` keys (merged with inline TOML; inline keys win). File rules are re-serialized to plain tables before the merged config is validated |
| `[[routing.rules]]` | Score bands: `min_score`, `max_score`, `model` |
| `[routing.fallback]` | `model`, `missing_score`, and/or `missing_tier` for unmatched scores or missing tiers |
| `escalate_on_failure` | Strict bool (default `true`); runtime tier escalation — `docs/runtime/runtime-tier-escalation.md`, `docs/setup/tier-routing-config.md` |
| `[routing.tiers]` | Optional `low` / `medium` / `high` model overrides; cannot coexist with non-empty `[[routing.rules]]` |

**Model aliases** (case-insensitive):

| Alias | Resolves to |
|-------|-------------|
| `composer`, `composer-standard`, `composer-2.5` | Standard Composer |
| `composer-fast`, `composer-2.5-fast` | Fast Composer |
| `grok`, `grok-standard`, `grok-4.7`, `grok-4.6`, `grok-4.5` | Grok 4.7 (respects `grok_tier` when using `grok` / `grok-standard`; older ids stay aliases) |
| `grok-fast` | Fast Grok |
| `grok-advanced` | Extended-context Grok (`ModelCapabilities.grok_advanced`, else standard Grok) |
| `fable`, `fable-high-thinking`, `fable-5.2`, `fable-5-2`, `fable-5.1`, `fable-5-1`, `fable-5` | Fable 5.2 high-thinking (older `fable-5.1` / `fable-5` names stay aliases) |
| `opus`, `opus-high-thinking` | Opus high-thinking |

Other values matching `^[a-zA-Z][a-zA-Z0-9._-]*$` are treated as explicit model ids. Unknown `composer-*` / `opus-*` / `grok-*` / `fable-*` strings fail validation at config load.

**Validation:** overlapping score bands, reversed ranges (`min_score > max_score`), and invalid aliases raise `ConfigError` during `build_run_config`.

**JSON rules file:** `load_routing_config_from_json(path)` accepts the same shape as the `[routing]` table root.

### CLI / launch overrides

| Flag | Effect |
|------|--------|
| `--composer-tier standard\|fast` | Override Composer tier for this run |
| `--grok-tier standard\|fast` | Override Grok tier for this run |
| `--no-fable` | Disable Fable for complexity 9–10 |
| `--no-opus` | Disable Opus when custom rules select it |

Routing prompts apply to **`cyclopsctl launch`** (and to `run` when you pass tier flags). On **Windows**, bare `cyclopsctl` with no arguments opens the **pipeline desk**, not the launch menu — set per-row composer/grok/fable tiers when adding a desk row (`a`), or use `launch` / `run` with `--composer-tier`, `--grok-tier`, and `--no-fable`. See `docs/runtime/pipeline-desk.md`.

### High-tier Grok (`grok_advanced`)

When the **`high`** tier resolves to Grok (`advanced_model = "grok"`, billing-disabled premium fallback, or `_resolve_advanced_band` final fallback), **`_grok_for_tier`** selects **`capabilities.grok_advanced or capabilities.grok`**. **`medium`** tier and score-band 6–8 keep standard **`capabilities.grok`**. Discovery of the advanced preset is in `docs/runtime/model-discovery.md`; tier defaults are in `docs/runtime/tier-aware-routing.md`.

Interactive `cyclopsctl launch` (and normalized `cyclopsctl --flags…`) prompts for:

1. Composer tier (standard / fast)
2. Grok tier (standard / fast) — default **standard** (not-fast)
3. Whether to use Fable on complexity 9–10

### Profiles

Named `[profile.*]` / `[routing_profile.*]` may set `composer_tier`, `grok_tier`, `fable_enabled`, `opus_enabled`, and nested `[profile.<name>.routing]` rules. See `docs/setup/config-profiles.md`.

## Cross-provider fallback (content refusal)

After a provider content-policy refusal, cyclopsctl may retry on a different provider without editing `[routing]`. **`resolve_fallback_model`** and **`ModelRouter.next_fallback_model`** map the failed model id to a deterministic Grok/Composer chain; see `docs/runtime/cross-provider-fallback.md`. Loop wiring uses `should_retry_with_fallback_model` from `docs/runtime/provider-content-refusal.md`.

## APIs

- **`ModelRouter`** — `from_paths(...)` or constructor with `ComplexityReport`, `ModelCapabilities`, and optional `RoutingConfig`; **`route(task_id, *, min_tier=None)`** → `RoutingDecision` (`model`, `complexity_score`, `used_opus`, `used_fable`, `used_grok`, `used_neon`, `used_premium`, `fallback`, `model_tier`, `escalated_from`); **`next_fallback_model(...)`** after a refused runtime model. `used_premium` includes `used_neon` alongside `used_fable` and `used_opus`; `disable_premium_runtime()` disables Neon (`neon_runtime_enabled` / `neon_enabled`), Fable, and Opus for the rest of the run (including custom `[[routing.rules]]` targeting `"neon"`), and billing fallback logs `"Neon"` / `"Fable"` / `"Opus"` along with the actual resolved fallback model. Unavailable-model fallback warnings trigger on `model_tier` (`medium` / `high`) as well as legacy numeric scores. Tier selection is `docs/runtime/tier-aware-routing.md`.
- **`parse_routing_config`**, **`resolve_model_for_score`**, **`resolve_model_for_tier`**, **`resolve_fallback_model`** — config parsing, score or tier → model resolution, and cross-provider fallback (used by `ModelRouter` and tests).
- Model discovery (`discover_model_capabilities`, `detect_composer`, `detect_grok`, `detect_fable_high_thinking`) lives in `models.py` — see `docs/runtime/model-discovery.md`.
- Lookup uses **`NextTaskResult.numeric_id`** from `tasks/types.py`.

## Types

`ComplexityReport`, `RoutingConfig`, `RoutingRule`, `RoutingFallback`, `ModelCapabilities`, `RoutingDecision`, `ModelSelection` (from `cursor_sdk`).

Tests: `tests/test_routing.py`.
