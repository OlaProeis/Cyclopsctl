# Parallel batch hooks on cycle loggers

The run loop drives the split through `CycleLogger` / `RichCycleLogger` instead of calling `RunDashboardState` directly. Task 9 brackets `run_parallel_worktree_batch` with `begin_parallel_dashboard` / `end_parallel_dashboard` in `loop.py` (see `parallel-batch-dashboard.md`). Phase hooks from the batch scheduler call `note_parallel_phase` (tasks 7–8).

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

## Wiring

- `loop.py` — `_recover_dirty_main_checkout` calls `begin_clean_main_dashboard` before the cleanup implementation agent; `_parallel_dashboard_brackets_batch` around `run_parallel_worktree_batch` only (`parallel-batch-dashboard.md`).
- `loop._parallel_batch_on_phase` — when `not dry_run` and `len(task_ids) >= 2`, returns an `on_phase` that calls `log.note_parallel_phase(int(task_id), phase, detail)`; otherwise `None`. The same callable is passed into `run_parallel_worktree_batch`, `land_ready_worktrees`, and `finish_landed_tasks` from `_run_parallel_worktree_batch`. Cloud cycles never use this hook; batches of one omit it (same eligibility as the split dashboard).
- `parallel_schedule.py` — emits `(task_id, phase, detail)` through that hook; no Rich import (`parallel-worktree-phases.md`).

## Tests

`tests/test_parallel_tui.py` — plain warning line and Rich JSONL + pane phase for `note_parallel_phase`; `-k parallel_dashboard` for the batch bracket helper; fake scheduler tests assert hook forwarding for `implementing`, `verifying`, and `update`, solo/dry-run omission, and that `run_cloud_cycle` does not call `begin_parallel_dashboard`.