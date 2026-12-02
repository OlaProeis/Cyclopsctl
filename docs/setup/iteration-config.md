# Iteration loop TOML configuration

Optional `[iteration]` settings in `cyclopsctl.toml` hold measure/plan caps and timeouts for the iteration phase (`docs/prd-iteration.md`). This block is loaded on every `cyclopsctl run` like `[verification]`. Operator-facing tables, parse-time vs measure/plan consumption, and `--iterate` / `--no-iterate` on `launch` / `init` / `bootstrap` live in `docs/setup/cli-configuration.md`.

## Operator configuration

See **`docs/setup/cli-configuration.md`** — **Iteration loop (`[iteration]`)** and **Iteration capability flags**. That doc is the hub for the full `IterationConfig` field table and when each key is copied at PRD parse versus read on each measure/plan step. Module-level validation and import boundaries stay in this file.

## Configuration

`cyclopsctl.toml.example` documents the optional `[iteration]` table:

| Key | Default | Purpose |
|-----|---------|---------|
| `max_attempts` | `3` | Measurements before the loop stops (PRD may set a higher value on the objective) |
| `plateau` | `2` | Consecutive measurements without strict improvement before stop |
| `max_failures` | `2` | Consecutive failed measurements before stop |
| `max_new_tasks` | `3` | Maximum tasks one planner reply may add |
| `measure_timeout_seconds` | `600` | Wall clock for check command, measure command, and planner-related subprocess bounds |
| `plan_timeout_seconds` | `900` | Wall clock for the planner agent |
| `model` | `auto` | Cursor model id for the planner (`resolve_replan_model` in later tasks) |

`parse_iteration_config()` in `iteration_config.py` reads the `[iteration]` section; `build_run_config` maps `IterationConfigError` to `ConfigError`. The result is exposed on `CyclopsctlConfig.iteration`.

Unknown keys and wrong types fail config load. Integer caps and both timeouts must be integers ≥ 1 (booleans are rejected). `model` must be a non-empty string.

## Import boundary

`iteration_config.py` must not import `cyclopsctl.tasks.models` at module level — that module pulls in `cursor_sdk`, and `config` is imported by desk, capabilities, and cloud-executor entry points that enforce a light import graph. The default model string is the local constant `DEFAULT_ITERATION_MODEL = "auto"`.

## Wiring

| Consumer | Role |
|----------|------|
| `build_run_config` / `load_run_config` | Loads `IterationConfig` onto `CyclopsctlConfig.iteration` |
| `persist_scaffold_and_objective` / parse | Copies `max_attempts`, `plateau`, `max_failures` into the tag objective when the parse JSON omits them |
| `iteration_measure.py` | `measure_timeout_seconds` per measure step |
| `iteration_plan.py` | `plan_timeout_seconds`, `model`, `max_new_tasks` per planner run |
| `iteration_objectives.matching_stop_reason` | Stop caps from the **stored objective**, not live TOML after parse |

## Tests

`tests/test_config.py -k iteration` — defaults, TOML merge, validation errors, and example-block values via `load_run_config`.