# Iteration measure tests

`tests/test_iteration_measure.py` locks check/measure runners, stdout parsing, strict-improvement `best` updates, and stop rules without live subprocesses or git. Maps to `docs/archive/prd-iteration.md` measure acceptance and complements `docs/tasks/iteration-measure.md`, `docs/tasks/iteration-measure-parse.md`, `docs/tasks/iteration-measure-best.md`, and `docs/tasks/iteration-stop-rules.md`.

Run: `python -m pytest tests/test_iteration_measure.py -q`.

## Subprocess runners (injected `runner`)

| Expectation | Tests |
|-------------|--------|
| Check failure → `check failed`, measure skipped | `test_check_failure_skips_measure_and_records_check_failed` |
| Measure timeout → `timed out` | `test_measure_timeout_records_timed_out` |
| Exit codes on check/measure | `test_measure_exit_codes`, `test_check_exit_zero_then_measure` |
| Interrupt → no measurement | `test_interrupt_writes_no_measurement` |
| `pending`→`running` when measure starts (including check-only) | `test_begin_measurement_pending_to_running_on_check_start` |

## Parse and records

| Expectation | Tests |
|-------------|--------|
| Trailing JSON wins; boolean / missing score fail | `test_trailing_json_score_wins`, `test_boolean_score_fails`, `test_missing_score_fails` |
| `parts` / `log` validation | `test_parts_and_log_validation` |
| Non-zero exit ignores printed score | `test_exit_nonzero_ignores_score_even_when_printed` |
| Exit 0 without score → `no score` | `test_measure_exit_zero_without_score_is_failure_record` |
| Success builds `ok: true` record | `test_measure_exit_zero_builds_success_record` |

## Strict improvement

| Expectation | Tests |
|-------------|--------|
| First ok sets `best`; max higher / min lower updates | `test_first_ok_measurement_sets_best_max`, `test_max_higher_score_updates_best`, `test_min_lower_score_updates_best` |
| Ties and regressions leave `best` | `test_max_equal_score_leaves_best`, `test_max_worse_score_leaves_best`, `test_min_worse_score_leaves_best` |
| `is_strict_improvement` edges | `test_is_strict_improvement_max_min_edges` |
| Failed measure / check failure does not move `best` | `test_failed_measurement_does_not_move_best`, `test_check_failure_record_does_not_move_best` |

## Streaks and stop precedence

| Expectation | Tests |
|-------------|--------|
| Attempt cap beats plateau, failures, and target on same record | `test_attempt_cap_wins_over_plateau`, `test_attempt_cap_wins_over_failures_on_same_run`, `test_attempt_cap_wins_over_target_on_same_run` |
| Two trailing failures → `failures` | `test_two_failures_stop` |
| Failures skip plateau increment; ok ends failure streak | `test_plateau_ignores_failures`, `test_failed_measurement_does_not_increment_plateau_streak`, `test_ok_measurement_ends_failure_streak` |
| Target after strict improvement | `test_target_after_strict_improvement` |
| Worse score still past target continues | `test_worse_score_past_target_does_not_stop` |
| Deadline via fake `clock` | `test_deadline_uses_fake_clock` |

## Audit via `advance_iteration` fakes

| Expectation | Tests |
|-------------|--------|
| Measure outcome line | `test_advance_iteration_appends_measure_audit_line` |
| Failed measure `rejection_reason` | `test_advance_iteration_failed_measure_logs_rejection_reason` |
| Stop skips planner | `test_advance_iteration_measure_stop_skips_plan_log` |