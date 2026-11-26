# Phase replan TOML configuration

Optional `[phases]` settings in `cyclopsctl.toml` for gate and stuck replan agents. Product behavior is defined in `docs/archive/prd-math.md`; loop consumption is wired in later tasks.

## When it applies

The table is loaded on every `cyclopsctl run`, but **only tags with a `phases.json` entry** use these limits at runtime. Unphased tags behave as before.

## Configuration

`cyclopsctl.toml.example` documents the optional `[phases]` table:

| Key | Default | Purpose |
|-----|---------|---------|
| `replan_on_stuck` | `true` | Run a stuck-replan agent instead of exit 5 when the run is stuck |
| `max_stuck_replans` | `3` | Stuck replans per phase before the run stops stuck (counter resets when a phase task becomes `done`) |
| `max_new_tasks` | `10` | Maximum tasks one replan patch may add |
| `replan_model` | `auto` | Cursor model for gate and stuck replan agents |

`parse_phases_run_config()` in `config.py` merges optional CLI overrides with the `[phases]` section. `PhasesRunConfig` is the validated result and is exposed on `CyclopsctlConfig.phases` (not to be confused with `phases.definitions.PhasesConfig`, which describes `phases.json`).

Unknown keys in `[phases]` raise `ConfigError`. `max_stuck_replans` must be a non-negative integer; `max_new_tasks` must be at least 1.

## Model resolution (`tasks/models.py`)

`resolve_replan_model()` delegates to `resolve_parse_model()` — explicit ids are used as-is; `auto` prefers Composer from account listings with `composer-2.5` fallback when listing fails.

## Wiring

| Consumer | Status |
|----------|--------|
| `build_run_config` / `load_run_config` | Loads `PhasesRunConfig` onto `CyclopsctlConfig.phases` |
| Run loop (stuck replan, gate replan, patch caps) | Future tasks — not consumed yet |

## Tests

`tests/test_config.py -k phases` — defaults, TOML merge via `load_run_config`, and replan model resolution.