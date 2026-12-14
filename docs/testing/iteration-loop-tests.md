# Iteration loop tests

`tests/test_iteration_loop.py` covers `advance_iteration` rule order with injected measure, plan, restore, and diffstat fakes, then `run_cycles` with `_FakeAgent` from `tests/test_loop.py`. Maps to `docs/archive/prd-iteration.md` loop acceptance and complements `docs/tasks/iteration-advance.md` and `docs/tasks/iteration-cycle-hook.md`.

Run: `python -m pytest tests/test_iteration_loop.py -q`.

## `advance_iteration` rules

| Expectation | Tests |
|-------------|--------|
| Missing objective returns `idle` and does not measure | `test_missing_objective_is_idle` |
| `stopped` does not promote a deferred attempt | `test_stopped_objective_does_not_promote` |
| Unfinished scaffold waits, including before a deferred attempt | `test_scaffold_pending_waits_before_deferred_attempt`, `test_unfinished_scaffold_statuses_idle` |
| A pending attempt does not promote a sibling | `test_pending_attempt_idles_without_promoting_sibling` |
| Lowest eligible deferred attempt is promoted | `test_promotes_lowest_eligible_deferred_attempt` |
| Past deadline finishes with reason `deadline` and no promotion | `test_past_deadline_finishes_without_promoting`, `test_deadline_during_measurement_stops_without_planning` |
| Stop after measure restores and skips the planner | `test_measure_stop_restores_and_skips_planner` |
| Continue path is measure, diffstat, restore, then plan | `test_continue_path_orders_diffstat_restore_then_plan` |
| A winning measurement commits, restores that tree, then plans and promotes | `test_winning_measurement_skips_restore_and_promotes_plan` |
| Planner `stopped` returns `finished` | `test_planner_stop_returns_finished` |
| Interrupted measure raises `RunInterruptedError` without plan or restore | `test_interrupted_measure_does_not_plan_or_restore` |

## `run_cycles` with fake agents

| Expectation | Tests |
|-------------|--------|
| Scaffold cycle runs orchestrator verification and the update prompt | `test_scaffold_cycle_runs_verify_and_update` |
| Attempt cycle skips verify, update, commit baseline, and a branch commit when `commit_per_task` is on; the implementation prompt includes `## Iteration` | `test_attempt_cycle_skips_verify_update_and_per_task_commit` |
| Three tasks that share an `attempt` produce one measurement | `test_three_same_attempt_tasks_measure_once` |
| An idle-queue promotion implements inside the same `--cycles` budget | `test_promotion_continues_without_an_extra_cycle` |
| A waiting phase gate and a held cloud task do not measure | `test_phase_hold_and_cloud_hold_do_not_measure` |
| A finished objective writes `# Task ID: 0` with status, reason, and winning score | `test_finished_iteration_writes_task_id_zero` |
| A stopped objective through `run_cycles` does not promote, measure, or create an agent, and does not write Task ID 0 | `test_stopped_objective_does_not_promote_through_run_cycles` |
| Ten scaffold tasks with `--cycles 10` and a pending objective measure and plan | `test_scaffold_budget_matching_queue_measures_and_plans` |
| A shorter budget than the scaffold does not measure | `test_partial_scaffold_budget_does_not_measure` |
| A promotion after the scaffold budget is implemented | `test_attempt_after_scaffold_budget_is_implemented` |
| Iteration on, scaffold done, and no objective file raises `ConfigError` | `test_missing_objective_after_scaffold_raises` |
