# Iteration loop TOML configuration

Optional `[iteration]` settings in `cyclopsctl.toml` hold measure/plan caps and timeouts for the iteration phase (`docs/archive/prd-iteration.md`). This block is loaded on every `cyclopsctl run` like `[verification]`. Operator-facing tables, parse-time vs measure/plan consumption, and `--iterate` / `--no-iterate` on `launch` / `init` / `bootstrap` live in `docs/setup/cli-configuration.md`.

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
| `confirm_runs` | `1` | Median confirmation measure runs before promoting a candidate `best` (iteration v2; `1` keeps single-run behavior) |
| `min_delta` | `0.0` | Minimum score margin over `best` before strict improvement counts (iteration v2) |
| `max_cost` | omitted (`None`) | Optional cumulative spend cap from measure JSON `cost`; omitted means no budget stop |
| `protected_paths` | `()` | Relative POSIX globs — verification assets that must not change between measure steps (research / Lean) |
| `preserve_paths` | `()` | Globs retained across winning-tree restore/commit; must not overlap `.git` or `.cyclopsctl` |
| `check_timeout_seconds` | `None` | Optional wall clock for the check command only; omit to fall through to `measure_timeout_seconds` at measure time |
| `screen_timeout_seconds` | `None` | Optional wall clock for the screen command only; omit to fall through to `measure_timeout_seconds` at measure time |
| `pivot_after` | `None` | Optional plateau streak before a stagnation-pivot planner directive; should be `< plateau` |
| `domain` | `"default"` | Planner prompt domain: `default`, `research`, or `lean` |

`parse_iteration_config()` in `iteration_config.py` reads the `[iteration]` section; `build_run_config` maps `IterationConfigError` to `ConfigError`. The result is exposed on `CyclopsctlConfig.iteration`.

Unknown keys and wrong types fail config load. Integer caps, `confirm_runs`, measure/plan timeouts, and optional `check_timeout_seconds`, `screen_timeout_seconds`, and `pivot_after` must be integers ≥ 1 (booleans are rejected). `model` must be a non-empty string. `min_delta` must be a finite float ≥ 0.0 (int or float TOML values accepted). `max_cost`, when set, must be a finite float > 0.0; omit the key for no cap.

### Research / Lean path lists

`protected_paths` and `preserve_paths` are TOML arrays of at most **50** non-empty relative POSIX glob strings: forward slashes only, no leading `/`, no `..` segments, no drive letters. The same pattern must not appear in both lists (`IterationConfigError`). Each `preserve_paths` entry must not target `.git` or `.cyclopsctl` (equality, prefix, or in-path segment). When `pivot_after` is set and `>= plateau`, config load succeeds but `cyclopsctl.iteration_config` logs a warning because the stagnation pivot may never run before the plateau stop.

`domain` must be exactly `default`, `research`, or `lean`. All six research keys default to inert values when omitted so existing `[iteration]` tables keep working (`docs/archive/prd-iteration-research.md`).

## Import boundary

`iteration_config.py` must not import `cyclopsctl.tasks.models` at module level — that module pulls in `cursor_sdk`, and `config` is imported by desk, capabilities, and cloud-executor entry points that enforce a light import graph. The default model string is the local constant `DEFAULT_ITERATION_MODEL = "auto"`.

## Wiring

| Consumer | Role |
|----------|------|
| `build_run_config` / `load_run_config` | Loads `IterationConfig` onto `CyclopsctlConfig.iteration` |
| `persist_scaffold_and_objective` / parse | Copies caps, v2 floats, and the six research keys into the tag objective when the parse JSON omits the matching objective fields |
| `iteration_measure.py` | Stage timeouts (`check_timeout_seconds`, `screen_timeout_seconds`, `measure_timeout_seconds`), protected-path pre-check, `valid`/`constraints` parsing; uses stored `screen`, `confirm_runs`, and `min_delta` on the objective |
| `iteration_plan.py` | `plan_timeout_seconds`, `model`, `max_new_tasks`, `pivot_after`, and `domain` per planner run |
| `iteration.py` / tree helpers | `preserve_paths` on restore, commit, baseline snapshot, and planner diffstat |
| `iteration_objectives.matching_stop_reason` | Stop caps and `max_cost` from the **stored objective**, not live TOML after parse |

## Tests

`tests/test_config.py -k iteration` — defaults, TOML merge, validation errors (including v2 floats and research glob/path rules), and example-block values via `load_run_config`. `tests/test_cyclopsctl_toml_example.py` asserts the example file documents v2 and research iteration keys.