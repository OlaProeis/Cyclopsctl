# Desk restart policy

`handle_restart_request` in `desk.py` decides whether a waiting row or operator run is spawned again. `apply_outcome` only enqueues `restart_requests`. Checkout gating and the host-pressure memory wait live in `pump_waiting_actions` (`docs/tasks/desk-checkout.md`). `run_desk` does not call either function yet.

## API

```text
compute_remaining_cycles(target, task_store_reader) -> int
replace_argv_for_restart(argv, remaining) -> list[str]
handle_restart_request(desk_dir, queue, run_id, row_or_manual_run, task_store_reader, spawn_run_child, clock=time.monotonic) -> QueueFile
```

`task_store_reader(tag)` is the same read-only task list `apply_outcome` uses. `spawn_run_child(target, argv)` is called only when a replacement is allowed. A returned string becomes the new `run_id`. `clock` is monotonic time of this decision, used for the 15-second guard. The queue is saved on every return.

## Remaining cycles

| Subject | Remaining |
|---------|-----------|
| Row with `cycles == "all"` | Count of runnable tasks (`pending` or `in-progress`) on the tag |
| Integer row or operator run | `cycles_requested - (done_now - done_at_start)` (`done_at_start` of `None` counts as 0) |

`cycles_requested` is `Row.cycles` or `ManualRun.cycles_requested`. When remaining is 0 or less there is no spawn. If every task is `done` or `cancelled`, status becomes `completed`. Otherwise status becomes `partial`, `last_event` names parked or still-runnable tasks, and `pipeline` is cleared when this row is listed.

## Replacement argv

`replace_argv_for_restart` makes only these edits:

- Remove `--fresh`.
- Remove `--task-id` and the following value, or a `--task-id=<n>` token.
- Set `--cycles` to the remaining count (existing `--cycles` / `--cycles=` token, or append `--cycles <n>`).
- Append `--resume` when it is absent.

Operator runs start from `ManualRun.argv`, and the replaced list is stored back on the run. A row is spawned as `python -m cyclopsctl run --cycles <remaining> --tag <tag> --resume --project-root <root>`, where `<root>` is the parent of `.cyclopsctl` (`desk_dir` is `<root>/.cyclopsctl/desk`).

## Limits

Progress is the tag's `done` count. The baseline is `restart_done_seen` on the row or manual run (serialized in `queue.json`; legacy in-memory `_restart_done_seen` is still read once when the field is absent). When `done` has grown since the previous restart, `restarts_used` is set to 0 before this attempt is counted.

| Condition | Result |
|-----------|--------|
| `restarts_used` is already 3 and `done` has not grown | `crashed`, `last_event` `restart limit without progress`, no spawn. `pipeline` cleared when this row is listed. |
| Two replacement deaths in a row, each sooner than 15 seconds after the spawn recorded by `clock` | `crashed`, `last_event` `replacement died within 15s of spawn`, no spawn. A death 15 seconds or more after spawn resets the immediate-death streak. |
| Otherwise | `restarts_used` increments, `spawn_run_child` runs, status becomes `running`, `last_event` is `restarted; <n> cycles`. |

The first request has no prior spawn time, so it is not an immediate death. The next death inside 15 seconds is the first immediate death and still restarts. The one after that, still inside 15 seconds of its own spawn, crashes the row. Three successful restarts leave `restarts_used` at 3; the fourth request with no `done` growth crashes.

Spawn time and the immediate-death streak live on the process-local object (`_last_spawn_monotonic`, `_immediate_deaths`). They are not written to `queue.json`.

## Log

Each decision appends one line through the supervision logger to `.cyclopsctl/logs/desk.log` (`row=`, `run=`, `outcome=` `restart`, `completed`, `partial`, or `crashed`, `restarts=`, `next_cycles=`, `event=`).

## Tests

`tests/test_desk.py` injects `task_store_reader` and `clock`. See `testing/desk-restart-tests.md` for the test matrix (remaining cycles, argv replacement, 3-restart cap, progress reset, 15-second immediate-death guard, remaining 0 → `completed` or `partial` without spawn).
