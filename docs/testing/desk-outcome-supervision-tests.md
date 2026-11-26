# Desk supervision and outcome tests

`tests/test_desk.py` exercises `start_supervision_thread` and `apply_outcome` together with mocked spawns and a fake task store. No live cyclopsctl runs, no SDK, and no network—only `tmp_path` desk layouts under `.cyclopsctl/desk`.

## Injection helpers

| Helper | Role |
|--------|------|
| `_ImmediateExitHandle` | `poll()` returns `0` so the supervision worker treats the child as exited immediately |
| `_wait_for_queue_event(..., done=threading.Event)` | Polls the event queue without long sleeps; sets `done` when an item arrives |
| `_apply` / `_desk_layout` / `_tasks` | Builds `QueueFile`, calls `apply_outcome` with `MagicMock` setup/run spawns and a lambda `task_store_reader` |
| `_log_text` | Reads `.cyclopsctl/logs/desk.log` and asserts `outcome=` lines after each applied outcome |

Runtime behavior is documented in `tasks/desk-supervision.md` and `tasks/desk-outcome.md`.

## Supervision thread

| Test | Asserts |
|------|---------|
| `test_supervision_thread_enqueues_parsed_result` | Result file present → `(run_id, DeskRunResult)` on the queue with expected `outcome` |
| `test_supervision_thread_enqueues_none_without_result_file` | No result file → `(run_id, None)` |
| `test_supervision_exception_on_one_run_still_watches_second` | `poll()` exception on one handle does not block the other run |

## `apply_outcome` matrix

| Scenario | Row status | Pipeline / spawns |
|----------|------------|-------------------|
| `completed`, every task `done`/`cancelled` | `completed` | `spawn_setup_child` + `spawn_run_child` for next row |
| `completed`, `all` row, runnable remain, `done` count grew | `running` | `spawn_run_child` only; `restarts_used` unchanged; `done_at_start` updated |
| `completed`, runnable remain, no `all` progress | `partial` | No spawns; pipeline cleared |
| `completed`, only parked statuses (`deferred`, `blocked`, `review`, …) | `partial` | No spawns |
| `needs_operator` / `stopped` / `failed` | matching terminal status | Pipeline cleared; no spawns |
| `host_pressure` | `waiting` | `restart_requests` appended; pipeline unchanged |
| `result is None` | `waiting` (manual or row) | `restart_requests` appended |

Each path above asserts a matching `outcome=` line in `desk.log`.

## `all`-row continuation edge cases

These tests pin the PRD continuation table for `cycles == "all"` only. All use `_apply` with injected `task_store_reader` and `spawn_run_child` (no subprocess).

| Test | Asserts |
|------|---------|
| `test_all_row_continuation_healthy_progress_spawns_runnable_count` | `done_at_start=0`, two new `done` tasks, three runnable → row stays `running`, `spawn_run_child` called with `cycles=3`, `done_at_start` updated, `restarts_used` stays `0` |
| `test_all_row_stale_exit_without_done_growth_is_partial` | Runnable remain but `done` count did not grow → `partial`, pipeline cleared, no spawn |
| `test_all_row_full_completion_advances_pipeline` | Every task `done`/`cancelled` on an `all` row → `completed`, `spawn_setup_child` + next row `spawn_run_child` |
| `test_all_row_deferred_only_is_partial` | `done` plus only `deferred` (no runnable) → `partial`, `deferred=` in `last_event` |
| `test_all_row_continuation_after_crash_restart_keeps_restarts_used` | `restarts_used=1` before a healthy continuation → still `1` after `apply_outcome` (continuation is not a restart) |
| `test_all_row_continuation_then_crash_restart_increments_restarts_used` | Healthy continuation leaves `restarts_used=0`; a following `handle_restart_request` via `_restart` increments to `1` |

Behavior: `tasks/desk-outcome.md` (`_classify_completed`). Restart coupling: `tasks/desk-restart.md`.

## Supervision → outcome integration

`test_supervision_death_feeds_apply_outcome_advance` chains the two layers: injected `process_watcher` returns `_ImmediateExitHandle`, the worker enqueues a parsed `completed` result, and `apply_outcome` advances the pipeline with mocked spawns—proving death detection and outcome mapping in one flow.

## Related tests in the same module

The same file also covers desk bootstrap, adoption, restart policy, and checkout (`docs/tasks/desk-process.md`, `desk-restart.md`, `desk-checkout.md`). Those cases are not part of the supervision/outcome matrix above.