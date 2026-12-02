# Clean-main single column before the split

While `ensure_clean_main_for_multi_task_batch` runs the dirty-checkout cleanup agent, the Rich dashboard stays on one column. The split is off until `begin_parallel`.

## State

| Field / method | Role |
|----------------|------|
| `begin_clean_main(cycle_number, total_cycles, completed_cycles, task_ids)` | Sets phase `clean-main`, batch cycle numbers, `clean_main_task_ids`, and `clean_main_completed_cycles` for the progress bar. Calls `begin_active_phase` for heartbeat tracking. |
| `clean_main_task_ids` / `clean_main_completed_cycles` | Cleared when `begin_parallel` runs. |
| `activity_lines` / `agent_plan` | Same buffers as a normal single-column cycle; cleanup activity and TodoWrite plan render here. |

`begin_parallel` clears those buffers and plans. It does not copy them into split panes.

## Render

When `phase == "clean-main"` and `parallel_active` is false, `render_dashboard` shows:

1. Header `Cycle {n}/{total}  ·  Tasks {ids}` (same pattern as the split header).
2. Overall progress from `clean_main_completed_cycles`.
3. Meta phase `clean-main`.
4. A task line `Tasks {ids}` instead of `Task {id} — title` or `Waiting for next task…`.
5. One running step, **Clean main checkout** — normal cycle steps (Resolve, Implementation, suite, snapshot, update, verify) are hidden.
6. Single-column activity and agent plan sections when present.

There are no bordered pane columns (`●5` / `Task 5 —` pane headings do not appear).

## Heartbeat

`render_heartbeat` treats `clean-main` as an active SDK wait only while `state.phase` is `clean-main` (union with `ACTIVE_RUN_PHASES` for that render). Idle dashboards are unchanged.

## Wiring

`loop._recover_dirty_main_checkout` (called from `ensure_clean_main_for_multi_task_batch` via `recover_fn`) invokes `log.begin_clean_main_dashboard` on the run logger **after** `make_session` succeeds and **before** `session.start_implementation`. Arguments are the batch `cycle_number`, `config.cycles`, `result.completed_cycles` from the outer run loop, and the batch task ids. It does **not** call `log_cycle_start`; the cleanup agent uses the default session `on_activity` / `on_plan_update` sinks so activity and TodoWrite plan stay on the single column.

If `make_session` fails, the dashboard hook is skipped and no cleanup agent runs. The next dashboard transition is still `begin_parallel_dashboard` from `_parallel_dashboard_brackets_batch`, which clears the single-column buffers and turns on the split.

See `docs/tasks/parallel-batch-clean-main.md` for the porcelain gate and `docs/runtime/parallel-batch-dashboard.md` for the split bracket.

## Tests

`tests/test_parallel_tui.py` — `begin_clean_main` rendering, `begin_parallel` dropping cleanup activity, clean-main vs idle heartbeat, and stubbed `_recover_dirty_main_checkout` calling `begin_clean_main_dashboard` before implementation (`-k clean_main`). Stubs that call `_recover_dirty_main_checkout` must implement `begin_clean_main_dashboard` on the fake logger (see `test_failed_clean_main_agent_is_closed_and_does_not_raise` in `tests/test_parallel_schedule.py`).