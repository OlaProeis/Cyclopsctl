# Cycle Recovery (`cycle_recovery.py`)

`src/cyclopsctl/cycle_recovery.py` holds exception-recovery helpers extracted from `src/cyclopsctl/loop.py`: `_recovery_case`, `_offer_exception_recovery`, `_invoke_run_recovery`, `_affected_task_ids`, `_reset_guard_after_recovery`, and `_refresh_after_recovery`. `loop.py` re-exports those symbols. `_run_cycle_loop` still wraps `_offer_exception_recovery` so it can pass the active router, escalated tiers, and resume callback.

## Repeated path-breach escalation

`cycle_commit._restore_other_breaches` still refuses a second silent revert and raises `PathBreachError` when `consecutive_restored_paths[p] >= 2` (`docs/runtime/cycle-commit.md`). The cycle `except` handler calls `escalate_repeated_path_breach` before ordinary exception recovery:

- One `run_recovery` attempt with `kind="repeated_path_breach_loop"`, `incident_key="repeated_restore:<path>"`, and error text that names `p`.
- When that attempt resumes, the cycle retries.
- When recovery halts or is disabled, the same `PathBreachError` propagates and names `p`.

A path whose count is still 1 is left to the normal `path_breach` recovery case.

## Desk restart context

`load_and_consume_restart_context(project_root, run_id)` reads `.cyclopsctl/desk/restart-context/<run-id>.json` and deletes it. The returned mapping keeps `previous_run_id`, `attempt`, `reason`, `error_type`, `failure_class`, `task_id`, and `native_crash`. A missing run id, a missing file, a run id that is not a single path segment, or invalid JSON returns `None` (invalid JSON is left on disk).

`_run_cycle_loop` loads the file for `CYCLOPSCTL_DESK_RUN_ID` and calls `apply_restart_context_tier`, which promotes that task's in-run capability tier by one rung through `_escalate_task_tier` when a higher rung exists. `cli.py` consumes the file first, prints the resume banner, and passes that snapshot into the loop so the tier step still runs. See `docs/runtime/run-startup-guards.md`.

## Tests

`tests/test_cycle_recovery.py` covers re-exports, the repeated-restore escalation, restart-context read/delete, and the one-rung tier promotion. `tests/test_loop_recovery.py` and `tests/test_recovery.py` cover the re-exported recovery runner.
