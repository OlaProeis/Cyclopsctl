# Split dashboard bracket around parallel agents

When `run_cycles` runs a local batch of two or more tasks (not `--dry-run`), the Rich dashboard must show the split header and panes for the agent phase only. Landing, update, and commit on main stay on the default single column until the next single-task cycle calls `log_cycle_start`.

## Where it runs

`loop._run_parallel_worktree_batch` logs `Starting parallel worktree agents` after any clean-main agent from `_plan_and_mark_local_batch` has finished, then:

1. Builds pane members with `_parallel_batch_dashboard_members` (task title from the store, model id from `model_router.route`).
2. Builds `on_phase` via `_parallel_batch_on_phase` (same `len(task_ids) >= 2` and not `dry_run` gate as the split).
3. Calls `_parallel_dashboard_brackets_batch`, which invokes `log.begin_parallel_dashboard` when `not dry_run` and `len(task_ids) >= 2`.
4. Runs `run_parallel_worktree_batch` with `on_phase` inside `try` / `finally` so `log.end_parallel_dashboard` always runs, including when the batch raises.
5. Continues with `land_ready_worktrees` and `finish_landed_tasks` with the same `on_phase` (outside the bracket; pane updates apply only while the split is still open — see `parallel-cycle-logger.md`).

`run_cycles` passes `result.completed_cycles` (cycles finished before this batch) and a queue snapshot from `_capture_queue_snapshot` with the anchor task as `current_task_id`, matching what `_run_single_cycle` would pass to `log_cycle_start`.

## Eligibility

| Condition | Dashboard |
|-----------|-----------|
| `len(task_ids) >= 2` and not `dry_run` | `begin_parallel_dashboard` → agents → `end_parallel_dashboard` |
| One-member batch or `max_agents == 1` path | Normal `log_cycle_start` in `_run_single_cycle` (unchanged) |
| `--dry-run` with a multi-task plan | No agents, no `begin_parallel_dashboard` |

Plain `CycleLogger` keeps no-op `begin_parallel_dashboard` / `end_parallel_dashboard` hooks from `tui.py`.

## Tests

`tests/test_parallel_tui.py` (`-k parallel_dashboard`) exercises `_parallel_dashboard_brackets_batch` with a fake logger: two-member begin (cycle 1/34, member ids), end on success and on exception, and no begin for dry-run or a one-member batch.