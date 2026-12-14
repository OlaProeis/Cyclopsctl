# Desk restart policy

`apply_outcome`, `pump_waiting_actions`, and `handle_restart_request` in `src/cyclopsctl/desk.py` implement the unified desk auto-restart policy, persisted circuit breakers, native-crash `--plain` handling, and restart-context handoff. All dynamic attribute mutations (`_restart_done_seen`, `_last_spawn_monotonic`, `_immediate_deaths`, `_defer_advance`, `_setup_failed`, `_setup_error`) have been removed in favor of persisted `Row` / `ManualRun` fields from `desk_queue.py` and the typed `SetupOutcome` dataclass.

## API

```text
SetupOutcome(status: Literal["ok", "deferred", "failed"] = "ok", error: str = "")
compute_remaining_cycles(target, task_store_reader) -> int
build_row_run_argv(project_root, row, cycles) -> list[str]
replace_argv_for_restart(argv, remaining, *, plain=False) -> list[str]
write_restart_context(desk_dir, new_run_id, *, previous_run_id, attempt, ...) -> Path
handle_restart_request(
    desk_dir, queue, run_id, row_or_manual_run,
    task_store_reader, spawn_run_child, clock=time.time, *,
    result=None, native_crash=False, exit_code=None,
    sleep_fn=time.sleep, desk_config=None, new_run_id=None,
) -> QueueFile
```

`clock` returns epoch seconds (persisted as ISO UTC on `last_spawn_at`). The queue is saved on every return.

## Restart decision table (`apply_outcome`)

| Outcome / failure class | Action | Status |
|-------------------------|--------|--------|
| Missing result (`outcome is None`) | `restart` | `waiting` (detects Windows `0xC0000005` / `0xC0000409` or `.cyclopsctl/logs/crash.log` modified after `last_spawn_at`) |
| `host_pressure` | `restart` | `waiting` (`pump_waiting_actions` waits up to 600s for memory headroom) |
| `sharing_lock` | `restart` | `waiting` |
| `failed` + `infra_transient` | `restart` | `waiting` (applies `[desk] restart_backoff_seconds` before spawning) |
| `failed` + `recover_failed_run` `restart=True` | `restart` | `waiting` |
| `failed` + `orchestrator_internal` | `stop` | `failed` (surfaces `internal_error_bundle` in `last_event`; clears pipeline) |
| `failed` + `operator_required` / `needs_operator` | `stop` | `needs_operator` (clears pipeline) |
| `stopped` | `stop` | `stopped` (clears pipeline) |
| `completed` (`cycles == "all"`, runnable tasks remain, `done` grew) | `continue` | `running` (spawns runnable count without incrementing `restarts_used`) |
| `completed` (all tasks `done` or `cancelled`) | `advance` | `completed` (advances pipeline via `SetupOutcome`) |

## Persisted circuit breakers (`handle_restart_request`)

All counters live on `Row` / `ManualRun` in `queue.json` and survive desk reloads:

1. **Progress reset:** When `done_now > restart_done_seen`, reset `restarts_used = 0`, `immediate_deaths = 0`, and `last_failure_fingerprint = ""`. Always update `restart_done_seen = done_now`.
2. **Immediate-death guard:** If `clock() - last_spawn_at < 15s`, increment `immediate_deaths`; otherwise reset to `0`. At `immediate_deaths >= 2`, halt as `crashed` (`replacement died within 15s of spawn`) and clear the pipeline.
3. **Fingerprint loop breaker:** Two consecutive identical non-empty `failure_fingerprint` values without `done` growth halt as `failed` (`repeated failure fingerprint (<fp>)`) and clear the pipeline.
4. **Restart cap:** At `restarts_used >= desk_config.max_restarts_without_progress` (default 3), halt as `crashed` (`restart limit without progress`) and clear the pipeline.

## Native-crash `--plain`, routing preservation, dirty-file protection, and restart context

- **Routing flags preserved:** Both initial row launches (`desk_session._run_argv`) and restart argv construction (`_row_restart_argv`) call shared `build_row_run_argv(project_root, row, cycles)` so restarts keep `--composer-tier`, `--grok-tier`, and `--no-fable`.
- **Pre-existing dirty files protected on path-breach recovery:** When `recover_failed_run` (`failure_recovery.py`) runs without an explicit `run_start_porcelain` snapshot, it reads `run_start_porcelain` from `desk_dir/runs/<run-id>.json` (recorded at run startup by `cli._open_desk_integration`) so Desk path-breach restores never revert operator edits that predated the run.
- **Native-crash `--plain`:** When a missing-result crash has Windows exit code `0xC0000005` / `0xC0000409` or `.cyclopsctl/logs/crash.log` was modified after `last_spawn_at`, `replace_argv_for_restart` appends `--plain` if `[desk] plain_on_native_crash = true`. `desk_session` forwards the polled child `exit_code`, `result`, and `last_spawn_at` into outcome handling and writes `.cyclopsctl/desk/restart-context/<new-run-id>.json` before spawning the replacement child.
- **Restart context:** Before calling `spawn_run_child`, `handle_restart_request` atomically writes `.cyclopsctl/desk/restart-context/<new-run-id>.json` with `previous_run_id`, `attempt`, `reason`, `error_type`, `failure_class`, `task_id`, and `native_crash`.

## Tests

`tests/test_desk.py` and `tests/test_desk_import_boundary.py` cover the decision table, `SetupOutcome`, persisted circuit breakers across `load_queue` reload, `[desk]` backoff and restart cap config, native-crash `--plain`, and pre-spawn restart-context JSON creation.
