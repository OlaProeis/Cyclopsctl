# Cloud held-task stop (exit code 6)

When selection finds no eligible task but `RunLoopResult.held` is non-empty, the run stops with process exit **6**. This is not an empty queue and not a phase gate stop.

## When it applies

After one or more cloud tasks were **held** in the same invocation (`cloud-hold.md`), those ids sit in `resume_exclude`. When `get_next` returns nothing and `RunLoopResult.held` is non-empty, `_advance_when_no_eligible_task` calls `_finish_if_held_cloud_tasks` instead of `TaskQueueBlockedError` or an empty-queue stop. That includes an unphased queue whose other pending tasks are only blocked on the hold.

The same stop runs after the `--cycles` budget is used up when the last cycle held a cloud task and nothing else is eligible. `tracker.mark_completed()` is not called.

Other eligible local work can still run before that point.

When `[cloud]` is not enabled, `_include_pending_cloud_tasks_when_disabled` adds every other non-terminal cloud task to `held` before the stdout lines, using the same reason and advice as the task that was actually selected. A later `needsRepo` task that was never started is still named.

## Exit code and stdout

| Constant | Value |
|----------|-------|
| `EXIT_CLOUD_TASKS_HELD` | 6 |

For each held id (sorted), one line is printed to **stdout** during the run and again on **stderr** under the run summary, and logged:

`task <id> <reason>; <advice>`

(`advice` is omitted when empty.) Example:

`task 30 needs the repository in the cloud: 12 uncommitted changes; commit and push, then run again`

`RunLoopResult.phase_stop` is `held` and `phase_stop_exit` is 6. `resolve_run_exit_code` returns 6; `cyclopsctl run` and launch pass it through unchanged (no `format_phase_run_stop_line` for this stop).

## Run summary and state

- `empty_queue` stays **false**; `tracker.mark_completed()` is not called on this path (same as gate/replan idle stops).
- Handover is rewritten via `write_next_handover` with `exclude_task_ids` including held ids and `hold_fallback_task_ids` so the file stays on a held pending task instead of `## Status: Task queue complete`.

Formatting helper: `format_held_cloud_task_line` in `phase_exit.py`.

## Phase gates

A held task in the current phase blocks settlement and preempts the stuck replan with the same exit 6. A `waiting` or `failed` gate still stops with exit 3 or 4 and also prints the held lines. See `cloud-held-phase.md`.

## Tests

- `tests/test_cloud_cycle.py` — held-only queue, stdout, handover without queue-complete wording, normal empty queue unchanged
- `tests/test_phase_exit_codes.py` — `resolve_run_exit_code`, line format, CLI returns 6

## Files

| Piece | Role |
|-------|------|
| `loop.py` | `_finish_if_held_cloud_tasks`, called from `_advance_when_no_eligible_task` |
| `phase_exit.py` | `EXIT_CLOUD_TASKS_HELD`, `format_held_cloud_task_line`, `resolve_run_exit_code` |
| `bootstrap.py` | `hold_fallback_task_ids` on `write_next_handover` |
| `cli._run_command` | Returns `resolve_run_exit_code(result)` |