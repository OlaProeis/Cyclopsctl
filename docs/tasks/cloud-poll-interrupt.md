# Cloud poll interrupt

Operator interrupt during `poll_run` must leave the remote run alive, keep the cloud attempt record open, and leave the task `in-progress` so the next cyclopsctl run reattaches. Local-cycle interrupt behavior is unchanged.

## Poll loop

`poll_run` in `cloud_executor.py` accepts optional `stop_requested` (same pattern as `runner.wait_for_run`). Each iteration:

1. If `stop_requested()` is true, log `cloud run <run_id> left running; the next run will reattach` and raise `KeyboardInterrupt` (no `cancel_run`, no `completed_at` / `last_error`).
2. On `KeyboardInterrupt` from `get_run` (via `call_with_retry`) or from `sleep(poll_seconds)`, log the same line and re-raise.

Timeout handling is unchanged: when the monotonic deadline from `started_at` expires, `cancel_run` runs once and the outcome is `remote_failure`.

`stop_requested` is threaded from `execute_cloud_task` through `_continue_open_attempt`, `run_cloud_attempt`, and `_launch_saved_attempt`.

## Run loop

`run_cloud_cycle` passes `ctx.interrupt` into `CloudCycleContext` and wires cooperative `stop_requested` from `RunInterruptController`.

On `KeyboardInterrupt` from `execute_cloud_task`, it loads the cloud record for agent/run ids and raises `RunInterruptedError` with `phase="cloud"` and exit code 130. The task stays `in-progress`; the attempt record stays open with `run_id` set.

Reattach on the next run still uses `_monotonic_started_at` (`cloud-executor-reattach.md`), so an attempt interrupted and resumed past `[cloud] timeout_seconds` is cancelled once as `remote_failure`.

## Tests

- `tests/test_cloud_cycle.py` — `test_cloud_poll_interrupt_leaves_in_progress_and_reattaches`: `KeyboardInterrupt` on the second `get_run`, then a second `run_cycles` finishes via reattach with zero `create_agent` calls.
- `tests/test_interrupt_hardening.py` — local interrupt tests unchanged.