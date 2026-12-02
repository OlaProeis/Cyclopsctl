# Parallel batch hooks on cycle loggers

The run loop (tasks 9+) will drive the split through `CycleLogger` / `RichCycleLogger` instead of calling `RunDashboardState` directly. Today the hooks exist on the loggers; the batch scheduler does not call them yet.

## Methods

| Method | Plain `CycleLogger` | `RichCycleLogger` |
|--------|---------------------|-------------------|
| `note_parallel_phase(task_id, phase, detail="")` | One warning: `parallel pane task=<id> phase=<phase>` (no ASCII split, `detail` ignored). | Same text as a `warning` JSONL line when `jsonl_path` is set; `set_member_phase` on the dashboard; optional stderr when `suppress_plain_logs` is false. |
| `begin_parallel_dashboard(...)` | No-op | Forwards to `RunDashboardState.begin_parallel` and refreshes. |
| `end_parallel_dashboard()` | No-op | `end_parallel` + refresh. |
| `begin_clean_main_dashboard(...)` | No-op | `begin_clean_main` + refresh. |

`begin_parallel_dashboard` takes the same arguments as `RunDashboardState.begin_parallel`: cycle numbers, completed cycles, member dicts (`id`, `title`, `model`), optional queue snapshot, and `verification_due`.

## Plain logger registration

`CycleLogger` is defined in `cyclopsctl.logging`. Parallel plain hooks are bound onto that class when `cyclopsctl.tui` loads (after `RichCycleLogger` is defined), so `managed_cycle_display` and Rich tests see one API without editing `logging.py`. Import `cyclopsctl.tui` (or anything that imports it) before using the new methods on a bare `CycleLogger` instance in tests.

## Wiring (planned)

- Task 9 (`loop.py`): `begin_parallel_dashboard` / `end_parallel_dashboard` around `run_parallel_worktree_batch`.
- Tasks 7–8 (`parallel_schedule.py`): optional phase hook calls `note_parallel_phase` on the run logger.

## Tests

`tests/test_parallel_tui.py` — plain warning line and Rich JSONL + pane phase for `note_parallel_phase`.