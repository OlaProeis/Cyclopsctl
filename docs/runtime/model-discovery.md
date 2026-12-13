# Cursor SDK model discovery

`src/cyclopsctl/models.py` wraps `Cursor.models.list()` with a stable capability contract for routing.

## APIs

- **`discover_model_capabilities`** — calls `Cursor.models.list()` (injectable `list_models` / `api_key` for tests) and returns **`ModelCapabilities`**. Accepts optional `composer_tier` and `grok_tier` (`"standard"`, `"fast"`, or explicit model id).
- **`detect_composer`** — resolves Composer from listings with tier preference; prefers explicit `fast=false` / `fast=true` variant params when listed.
- **`detect_grok`** / **`detect_grok_standard`** / **`detect_grok_fast`** — resolve Grok (`grok-4.7`, falling back to 4.6 then 4.5) with the requested `fast` flag. Catalog default is often `fast=true`; cycle routing defaults to **standard** (`fast=false`, `effort=high`). `prefer_effort="xhigh"` selects extra-high and falls back to high when that variant is missing. PRD parse uses extra-high, not fast. Standard and fast presets **skip** extended-context variants (`context` ≥ 500k, `1m`, etc.) so medium-tier routing stays on the default window.
- **`detect_grok_advanced`** — picks the newest stable Grok with **extended context** when listed (`500k`/`512k`, `Nk` for N ≥ 500, `Nm` for N ≥ 1, plus legacy `1m` / `1000k` via `_is_extended_context_param`), highest available `effort` (`max` > `xhigh` > `high`), and non-fast preferred. When no extended variant exists, falls back to the highest-effort standard-context Grok. Exposed as **`ModelCapabilities.grok_advanced`**; **`high`**-tier Grok routing and the **`grok-advanced`** alias use it via **`_grok_for_tier`** in `routing.py` (see `docs/runtime/model-routing.md`). `cyclopsctl models` diagnostics print **Grok advanced (tier high / 500k + max effort)** when set.
- **`detect_fable_high_thinking`** — picks Fable 5.2 (then 5.1, then Fable 5) with `thinking=true` + `effort=high` on non-Max context.
- **`detect_opus_high_thinking`** — picks an Opus high-thinking / high-effort preset; excludes fast and Max tiers.
- **`detect_sonnet_max`** / **`detect_opus_max`** — bootstrap Max Mode presets.
- **`COMPOSER_MODEL_ID`** / **`COMPOSER_FAST_MODEL_ID`** / **`GROK_MODEL_ID`** — fallback catalog ids.

## Tier selection

| Setting | Behavior |
|---------|----------|
| `composer_tier = "standard"` (default) | Prefer Composer with `fast=false` |
| `composer_tier = "fast"` | Prefer `fast=true`; warn and fall back to standard if missing |
| `grok_tier = "standard"` (default) | Prefer Grok `effort=high,fast=false` |
| `grok_tier = "fast"` | Prefer `effort=high,fast=true`; warn and fall back to standard if missing |
| explicit model id | Use `ModelSelection(id=...)` directly |

Set via `[routing]` in `cyclopsctl.toml`, CLI (`--composer-tier`, `--grok-tier`), or interactive launch prompts.

## Default complexity bands (diagnostics labels)

| Band | Model family |
|------|----------------|
| 1–5 | Composer |
| 6–8 | Grok |
| 9–10 | Fable |

## ModelCapabilities

| Field | Meaning |
|-------|---------|
| `composer` | Preferred Composer preset for the configured tier |
| `composer_standard` / `composer_fast` | Explicit tier presets |
| `grok` | Preferred Grok preset for the configured tier |
| `grok_standard` / `grok_fast` / `grok_advanced` / `grok_available` | Grok tier presets, 500k+ advanced preset, and availability |
| `fable` / `fable_available` | Fable high-thinking for complexity 9–10 |
| `opus` / `opus_available` | Opus preset for optional custom rules |

`routing.py` imports discovery from this module; complexity score → model selection stays in `ModelRouter` (see `docs/runtime/model-routing.md`).

Tests: `tests/test_models.py`.
