# Parallel pane activity and plans

While `parallel_active`, each `ParallelPaneState` owns an eight-line activity buffer and an `AgentPlanState`. Tool rows and TodoWrite updates for one batch member stay in that member's pane and never touch the single-column `RunDashboardState.activity_lines` or `agent_plan`.

The batch loop and `RichCycleLogger` callbacks are not wired to these methods yet; tests and future loop work call them directly.

## APIs

| Method | Behavior |
|--------|----------|
| `append_member_activity(task_id, line)` | No-op when the split is off or the id is unknown. Prose coalescing and the eight-line cap use `_append_activity_to_buffer` (same rules as `append_activity`). Updates that pane's `last_activity_monotonic`. |
| `set_member_plan(task_id, plan, *, merge)` | `AgentPlanState.apply_todo_write` on that pane only. Unknown ids and `parallel_active` false are ignored. |

`end_parallel()` clears `parallel_panes`, so per-pane buffers and plans drop with the split.

## Rendering

Inside `_render_parallel_pane`, **Recent activity** appears only after the first buffered line. Activity wraps to the pane's inner width (`pane_width - 4`), not the full console. **Agent plan** uses `render_agent_plan_section` and is omitted when that pane has no todos.

Pane order in the panel: heading, model/phase meta, steps, optional agent plan, optional recent activity, optional heartbeat.

## Tests

`tests/test_parallel_tui.py` asserts cross-pane isolation for tool and prose activity, shared buffer emptiness, plan and activity sections hidden on quiet panes, and TodoWrite content only under the matching task id.