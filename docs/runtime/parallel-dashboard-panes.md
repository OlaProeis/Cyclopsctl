# Parallel dashboard panes

`RunDashboardState` can render one bordered pane per local-batch member. The split stays off until `begin_parallel`. A dashboard with no batch still uses the single column (`Cycle 0/0`, phase `idle`, `Waiting for next task…`).

The run loop does not call `begin_parallel` yet. This module only draws the header and empty panes.

## State

| Field / method | Role |
|----------------|------|
| `ParallelPaneMember` | `{id, title, model}` in batch order. Mappings with those keys are accepted. |
| `begin_parallel(cycle_number, total_cycles, completed_cycles, members, queue, verification_due)` | Turns the split on. Stores the same `TaskQueueSnapshot` `log_cycle_start` uses and applies it to `queue_strip`. |
| `parallel_completed_cycles` | Progress-bar numerator. `begin_parallel` does not raise it, and a later pane phase change does not either. |
| `parallel_verification_due` | When false, panes hide Full verification. Step icons are in `docs/runtime/parallel-pane-phases.md`. |
| `end_parallel()` | Clears members and the queue strip and restores cycle `0/0`, phase `idle`. |

## Layout

When the split is on, `render_dashboard` draws:

1. Header `Cursor Cyclopsctl  ·  Cycle {n}/{total}  ·  Tasks {ids}`.
2. The existing overall progress bar from `parallel_completed_cycles`.
3. Existing complexity and operator warning lines.
4. The queue strip with every member id marked current (`●`). The single-task strip still marks one id. Pass `current_ids` to `format_queue_strip_line` / `render_queue_strip_section`.
5. One bordered pane per member, in batch order: `Task {id} — {title}` (single line, ellipsis), `Model`, and `Phase`. New panes start in `implementing`. Phase, steps, and the per-pane heartbeat are `set_member_phase` (`docs/runtime/parallel-pane-phases.md`).

Below 110 console columns (`PARALLEL_PANE_ROW_MIN_WIDTH`) panes stack full width. At 110 and above they share the row equally. Per-pane activity and plans are documented in `docs/runtime/parallel-pane-activity.md`.

## Tests

`tests/test_parallel_tui.py` renders through a Rich console at fixed widths. No live console.
