# Desk restart policy tests

`tests/test_desk.py` covers `compute_remaining_cycles`, `replace_argv_for_restart`, and `handle_restart_request` with injected `task_store_reader` and monotonic `clock`. No subprocesses, SDK, or network—only `tmp_path` desk layouts and `MagicMock` for `spawn_run_child`.

## Helpers

| Helper | Role |
|--------|------|
| `_restart` | Builds a minimal `QueueFile`, steps an index into a scripted `clock` list, calls `handle_restart_request` |
| `_queue_row` / `_tasks` / `_desk_layout` | Row fixtures and fake task lists by status |
| `_log_text` | Asserts `outcome=` lines in `.cyclopsctl/logs/desk.log` when crashes are exercised |

Runtime policy is documented in `tasks/desk-restart.md`.

## Cases

| Test | Asserts |
|------|---------|
| `test_compute_remaining_cycles_all_and_integer` | `cycles == "all"` with three runnable tasks → remaining `3`; integer row `5 - (4 - 2)` → `3` |
| `test_replace_argv_for_restart_strips_fresh_and_task_id` | `--cycles` set to remaining, `--fresh` / `--task-id` / task id value removed, `--resume` appended |
| `test_restart_limit_marks_crashed_on_fourth_unchanged_done` | Three spawns with flat `done` count; fourth request → `crashed`, no fourth spawn |
| `test_restart_progress_resets_counter` | Two no-progress restarts, `done` growth resets `restarts_used`, two more no-progress restarts still not `crashed` |
| `test_immediate_death_within_15s_crashes_on_second` | Scripted clock gaps under 15 s; second sub-15 s death after spawn → `crashed` |
| `test_remaining_zero_does_not_spawn_completed` | All tasks finished → `completed`, spawn not called |
| `test_remaining_zero_does_not_spawn_partial` | Remaining `0` with runnable or parked tasks left → `partial`, spawn not called |