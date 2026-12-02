# Parallel member activity and plan sinks in the run loop

When a Rich split dashboard is active, each worktree agent must stream activity and TodoWrite plan updates into that member's pane only. The run loop builds cached per-task callbacks and passes them into `make_session` for parallel `start_agent` calls.

## `ParallelMemberSinks`

Defined in `loop.py`:

- `parallel_member_sinks_for_logger(log)` returns a `ParallelMemberSinks` for one batch or resume.
- `activity_for(task_id)` and `plan_for(task_id)` memoize one callback per id for the life of the sink object.

Callbacks exist only when `log` is a `RichCycleLogger`. Plain `CycleLogger` instances get `None`, so activity still lands in logs only.

| Callback | Effect |
|----------|--------|
| `_member_activity_callback` | `append_member_activity(task_id, line)` plus `_maybe_refresh_activity` |
| `_member_plan_callback` | `set_member_plan(task_id, todos, merge=merge)` plus `_maybe_refresh_activity` |

Pane APIs never write `RunDashboardState.activity_lines` or the shared `agent_plan` while the split is on (`docs/runtime/parallel-pane-activity.md`).

## Where sinks are wired

| Call site | Behavior |
|-----------|----------|
| `_run_parallel_worktree_batch` → `start_agent` | `on_activity` / `on_plan_update` from `member_sinks` for each task id |
| `resume_parallel_record` → `start_agent` | Same sinks for the resumed member |
| `_recover_dirty_main_checkout` | `make_session` without overrides; single-column sinks |

`run_cycles` still builds `make_session` with default logger callbacks. Per-member kwargs passed into that lambda override the defaults (same contract as `make_session_factory` in `sdk_bridge.py`).

Implementation and **verify-fix** for one member share one `CycleSession`, so they reuse the same sink instances without a second `make_session` call.

## Tests

`tests/test_parallel_tui.py` — `-k member_sink`:

- `test_member_sink_factory_emits_only_in_target_pane` — prose and plan render only under the matching task id; single-column buffers stay empty.
- `test_member_sink_start_agent_reuses_same_callbacks_for_verify_fix` — one `make_session` call; implementation and verify-fix share the same callback objects.