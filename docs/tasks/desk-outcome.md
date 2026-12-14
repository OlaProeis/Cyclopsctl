# Desk outcome mapping

`apply_outcome` in `desk.py` consumes one supervision event and updates `queue.json`. It does not enforce restart limits or the memory-headroom wait, and `run_desk` does not call it yet.

## API

```text
apply_outcome(desk_dir, queue, run_id, result, task_store_reader, spawn_setup_child, spawn_run_child) -> QueueFile
```

| Argument | Role |
|----------|------|
| `result` | `DeskRunResult` or `None` when the run died with no result file |
| `task_store_reader(tag)` | Read-only task list, or `{"tasks": [...]}`. Each item is a dict or object with `status` |
| `spawn_setup_child(row)` | Called only when the pipeline advances to the next row |
| `spawn_run_child(target, cycles)` | Next pipeline row, or the same `all` row on continuation. A returned string becomes the new `run_id` |

The queue is saved after every call. Matching rows (`row.run_id`) and `manual_runs` are updated. A manual run never advances or clears `pipeline`.

## Completed result

| Observation | Status | Then |
|-------------|--------|------|
| Every task is `done` or `cancelled` (including an empty tag) **and** no scored-iteration objective is open (`_objective_open_for_tag` is false) | `completed` | Drop this row from `pipeline`. If another row id remains, `spawn_setup_child` then `spawn_run_child` with that row's integer cycles, or the current runnable count when cycles is `all`. The next row becomes `running`. |
| Every task is `done` or `cancelled`, but a scored-iteration objective on the tag is still `pending` or `running` (`_objective_open_for_tag`) | `running` (continuation) | Do **not** mark the row `completed`; spawn another run so the scored loop continues measuring and planning until a stop rule finishes the objective. |
| No runnable task, but other statuses remain (`deferred`, `blocked`, `review`, or anything else unfinished) | `partial` | Clear `pipeline`. `last_event` is `name=count` pairs. |
| Cycles is `all`, runnable tasks remain (`pending` or `in-progress`), and the tag's `done` count is greater than `done_at_start` | `running` | `spawn_run_child` with the new runnable count. No setup. `restarts_used` is not changed. `done_at_start` becomes the current `done` count so the next check measures this run. |
| Runnable tasks remain and the row is not an `all` continuation | `partial` | Clear `pipeline`. `last_event` states how many runnable tasks remain. |

## Other outcomes

| Result | Status | Then |
|--------|--------|------|
| `needs_operator` | `needs_operator` | Clear `pipeline` when this row is listed. `last_event` is the result `reason`. No restart. |
| `stopped` | `stopped` | Clear `pipeline` when this row is listed. |
| `failed`, and the reason is an introduced path breach, a worktree path breach, or a parallel batch that stopped early | `waiting` | Leave `pipeline` as it is. Restore paths the task introduced (main checkout only; a path already in the commit baseline is left alone and this row stays `failed`). Append `{"run_id": ...}` to `queue.restart_requests`. |
| `failed`, any other reason | `failed` | Clear `pipeline` when this row is listed. |
| `host_pressure` or `result is None` | `waiting` | Leave `pipeline` as it is. Append `{"run_id": ...}` to the in-memory `queue.restart_requests` list (not a `queue.json` field). |

## Log

Each applied outcome appends one line to `.cyclopsctl/logs/desk.log` (`row=`, `run=`, `outcome=`, `restarts=`, `next_cycles=`, `event=`). The log path is `.cyclopsctl/logs/desk.log` when `desk_dir` is `<root>/.cyclopsctl/desk`.

## Tests

`tests/test_desk.py` injects the task-store reader and both spawn callables. Cases cover pipeline advance, parked-task `partial`, the six-test `all`-row continuation matrix (progress, stale exit, full completion, deferred-only partial, and `restarts_used` with vs without a follow-on crash restart), integer-cycle `partial`, `needs_operator` / `stopped` / `failed`, and restart enqueue for `host_pressure` and a missing result. Matrix and helpers: `testing/desk-outcome-supervision-tests.md`.
