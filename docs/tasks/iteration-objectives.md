# Iteration objectives (`.cyclopsctl/tasks/objectives.json`)

One scored-loop objective per tag lives outside `tasks.json`. `load_objective` / `save_objective` in `iteration_objectives.py` read and write the file. Save holds `task_store_lock` on the objectives path and uses `write_atomic`. A missing file, or a tag with no entry, means there is no objective (`None`). Corrupt JSON or a schema mismatch raises `ObjectivesCorruptError`.

Parse writers and loop mutators are not in this module. Callers persist a full `IterationObjective`; save re-validates via `to_dict` / `from_dict` and keeps other tags already in the file.

## Schema (version `1`)

Top level keys are only `version` (`1`) and `tags` (object keyed by non-empty tag name). Tags are written in sorted key order.

Each tag entry (`IterationObjective`):

| JSON key | Field | Rules |
|----------|--------|--------|
| `measure` | `measure` | Required command: non-empty, at most 400 characters, no newline |
| `check` | `check` | Optional; same command rules when present (rejects `null`) |
| `screen` | `screen` | Optional; same command rules when present (rejects `null`) |
| `direction` | `direction` | `max` or `min` |
| `target` | `target` | Optional finite number when present |
| `confirmRuns` | `confirm_runs` | Optional integer `>= 1` (default `1`, omitted on save when `1`; rejects booleans) |
| `minDelta` | `min_delta` | Optional finite number `>= 0` (default `0.0`, omitted on save when `0.0`; rejects booleans) |
| `maxCost` | `max_cost` | Optional finite number `> 0` (default `None`, omitted on save when `None`; rejects `null` and booleans) |
| `maxAttempts` | `max_attempts` | Integer `>= 1` |
| `plateau` | `plateau` | Integer `>= 1` |
| `maxFailures` | `max_failures` | Required integer `>= 1` (omitting it is invalid) |
| `deadline` | `deadline` | `null` or an ISO-8601 instant with a timezone (`Z` accepted) |
| `status` | `status` | `pending`, `running`, `done`, or `stopped` |
| `reason` | `reason` | Required terminal reason when status is `done` or `stopped` (`attempts`, `failures`, `target`, `budget`, `plateau`, `deadline`, `planner`, `operator`, `baseline_timeout`); must be `null` otherwise |
| `barrenPlans` | `barren_plans` | Integer `>= 0` |
| `measurements` | `measurements` | List; index must equal `n` |
| `best` | `best` | `null` or `{n, score, tree, at}` |
| `protectedPaths` | `protected_paths` | Optional list of relative POSIX globs (max 50; omitted when empty; no overlap with `preservePaths`) |
| `preservePaths` | `preserve_paths` | Optional list of relative POSIX globs (max 50; omitted when empty; must not overlap `.git`, `.cyclopsctl`, or `protectedPaths`) |
| `checkTimeoutSeconds` | `check_timeout_seconds` | Optional integer `>= 1` (default `None`, omitted when `None`; rejects `null` and booleans) |
| `screenTimeoutSeconds` | `screen_timeout_seconds` | Optional integer `>= 1` (default `None`, omitted when `None`; rejects `null` and booleans) |
| `pivotAfter` | `pivot_after` | Optional integer `>= 1` (default `None`, omitted when `None`; rejects `null` and booleans) |
| `domain` | `domain` | Optional `"default"`, `"research"`, or `"lean"` (default `"default"`, omitted when `"default"`) |
| `baselineTree` | `baseline_tree` | Optional commit SHA with no whitespace (default `None`, omitted when `None`; rejects `null`) |

Unknown keys on the document or an objective are rejected. Optional objective keys (`check`, `target`, `screen`, `confirmRuns`, `minDelta`, `maxCost`, `protectedPaths`, `preservePaths`, `checkTimeoutSeconds`, `screenTimeoutSeconds`, `pivotAfter`, `domain`, `baselineTree`) are omitted from `to_dict` when at their default/`None`.

### Measurements

`ok: true` requires `score` (finite number) and must not include `error`. `ok: false` requires a non-empty single-line `error` and must not include `score`. Both shapes require `n`, `ok`, `parts`, `log`, `at`, and `tree`.

- `parts`: object, at most 100 keys; values are finite numbers or strings (booleans rejected).
- `log`: `null` or a project-relative path (no absolute path, no `..`).
- `at`: timezone-aware ISO-8601 instant.
- `tree`: `null` or a commit SHA with no whitespace. `best.tree` is required (not null).
- `samples`: optional on `ok: true` only (omitted when `None`); non-empty list of finite numbers (booleans rejected).
- `cost`: optional on `ok: true` and `ok: false` (omitted when `None`); finite number `>= 0` (booleans rejected).
- `valid`: optional boolean (default `True`, omitted when `True`). When `False` on an `ok: true` measurement, the record never updates `best`, never triggers `target`, resets `failure_streak`, and increments `plateau_streak`.
- `constraints`: optional non-empty `str -> bool` object (max 50 keys, omitted when `None`).
- `hypothesis`: optional non-empty string of at most 500 characters (omitted when `None`).
- `strategy`: optional `"exploit"`, `"explore"`, `"falsify"`, or `"formalize"` (omitted when `None`).
- `stageDurations`: optional non-empty object mapping stage names (e.g. `check`, `screen`, `measure`, `confirm`) to finite wall-clock seconds `>= 0` (max 20 keys; allowed on both `ok: true` and `ok: false`, omitted when `None`).
- `failureKind`: optional on `ok: false` only (omitted when `None`); one of `check_timeout`, `check_nonzero`, `check_launch_error`, `screen_timeout`, `screen_nonzero`, `screen_launch_error`, `measure_timeout`, `measure_nonzero`, `measure_launch_error`, `no_score`, `protected_path`, `confirm_failed`.
- `exitCode`: optional integer on `ok: false` only (omitted when `None`).
- `timeoutSeconds`: optional finite number `> 0` on `ok: false` only (omitted when `None`).

### Improvement and cost helpers

- `is_strict_improvement(direction, score, best, *, min_delta=0.0, valid=True)` returns `False` when `valid` is `False`; otherwise `True` when `best is None`, or `score > best.score + min_delta` (`max`) / `score < best.score - min_delta` (`min`). `apply_iteration_measurement` passes `objective.min_delta` and `measurement.valid`.
- `total_cost(measurements)` sums non-`None` `cost` values across both `ok: true` and `ok: false` measurements (returning `0.0` when absent).

## Stop rules after a measurement

`apply_iteration_measurement` updates `best` when the new record is `ok: true` and strictly improves per `min_delta`, then evaluates `matching_stop_reason`. The **first** match sets `status=done` and `reason`:

1. **attempts** — measurement count ≥ `max_attempts`
2. **failures** — trailing failure streak ≥ `max_failures`
3. **target** — this record improved `best` and the updated `best` meets `target`
4. **budget** — `max_cost` is set and `total_cost(measurements)` ≥ `max_cost`
5. **plateau** — plateau streak ≥ `plateau` (failures do not reset; non-improving successes count)
6. **deadline** — `now` is at or past `deadline`

The **attempts** cap wins when the same record would also match **plateau**, **budget**, or **deadline**. Operator **stop** uses `reason=operator` instead. Streak helpers and planner **barren** stops are documented in `docs/tasks/iteration-stop-rules.md`.

## Tests

`tests/test_iteration_objectives.py` covers legacy v1 default loading and omission on save, round-trip with all v2 optional fields and `reason="budget"`, invalid-field rejection, `is_strict_improvement` with `min_delta`, `total_cost`, and `matching_stop_reason` precedence.
