# Iteration advance state machine

`advance_iteration` in `iteration.py` is the only step that measures, plans, or promotes an attempt task. `run_cycles` calls it (`docs/tasks/iteration-cycle-hook.md`).

## Returns

`idle`, `promoted`, or `finished`.

Rules run in order:

1. No objective, or status `done` or `stopped`: `idle`. A stopped objective does not promote.
2. Any task without `attempt` whose status is not `done` or `cancelled`: `idle`.
3. An attempt task is `pending` or `in-progress`: `idle`.
4. A `deferred` attempt whose dependencies are `done`. If the deadline is already past, set `done` / `deadline`, restore the winning tree, and return `finished` without measuring. Otherwise set the lowest such id to `pending` and return `promoted`.
5. Otherwise run one measurement (`run_iteration_measure`, including confirm-on-win when `confirm_runs > 1`), commit `refs/cyclopsctl/best/<tag>` only when the confirmed `ok` record satisfies `is_strict_improvement(..., min_delta=objective.min_delta, valid=record.valid)`, record it, and apply stop rules (including `budget` when cumulative `cost >= max_cost`). A confirmation failure, or `ok=true` with `valid=false`, leaves `best` unchanged, skips the winning-tree commit, and restores the winning tree. `valid=false` also skips confirm-on-win reruns. A stop restores unless this measurement became `best`, returns `finished`, and does not call the planner. When nothing stops, capture `capture_pre_planner_diffstat` against the pre-measurement `best.tree`, restore unless this measurement became `best`, then call `run_iteration_planner`. Planner `stopped` (two barren plans, restore, and `memory.record_runtime_fact` inside the planner) returns `finished`. An applied patch that leaves an attempt `pending` returns `promoted`. A barren plan below that cap returns `idle`.

On the first measurement (`n == 0`, scaffold already finished), `snapshot_baseline_tree(..., preserve_paths=objective.preserve_paths)` is stored as `objective.baseline_tree` before any command. Protected paths are not checked at `n == 0`. If `check` or `screen` auto-calibrates its timeout on Attempt 0, `advance_iteration` logs a warning, writes a runtime fact (`record_runtime_fact`), records calibration `notes` on the experiment ledger entry, and persists the updated timeout on `objective`. If `measured.baseline_timed_out` is `True` (Attempt 0 `check`/`screen` timed out even after escalation to the ceiling), `advance_iteration` sets `objective.status = "stopped"`, `objective.reason = "baseline_timeout"`, writes `iteration.jsonl` (`outcome="baseline_timeout"`) and `iteration-ledger.jsonl`, records an actionable runtime fact naming the stage/timeout and `protectedPaths`, restores the worktree, and returns `"finished"` without calling the planner or burning `maxFailures`. On `n >= 1`, measure receives `attempt_index=n`, `protected_paths`, and `reference_tree` (`best.tree` when set, otherwise `baseline_tree`). Every commit and restore receives `preserve_paths`. The diffstat callable receives the same argument. `capture_pre_planner_diffstat` accepts `preserve_paths` and appends a preserved-artifacts footer (`docs/tasks/iteration-plan-hypothesis.md`). The default wrapper in `iteration.py` still drops that argument before the call.

After the planner returns, `hypothesis` and `strategy` on the plan result (when present and valid) are written to `.cyclopsctl/iteration-planner-meta.json`. The next measurement copies them onto the saved `Measurement`. The baseline measurement has neither.

The first measurement start sets `pending` to `running` via `begin_iteration_measurement`. Ctrl+C during measure (including during confirmation) saves that status, writes no measurement, does not commit or restore, and raises `RunInterruptedError`.

Measure, plan, restore, commit, diffstat, and baseline snapshot callables are injectable. Defaults are the modules above.

## Tests

`tests/test_iteration_loop.py` — rule order with fakes; a stopped objective does not promote; baseline capture on attempt 0; protected-path rejection on later attempts; `preserve_paths` on restore; `valid=false` skipping confirmation; hypothesis and strategy on the next measurement.
