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

The run loop sets `begin_clean_main` before the cleanup implementation agent and `begin_parallel` when batch members start. See `docs/tasks/parallel-batch-clean-main.md` for the porcelain gate.

## Tests

`tests/test_parallel_tui.py` — `begin_clean_main` rendering, `begin_parallel` dropping cleanup activity, and clean-main vs idle heartbeat behavior.