# Parallel batch run dashboard

The Rich split dashboard is a **view** of the local parallel batch the run has already chosen (`plan_local_batch` in `_plan_and_mark_local_batch`). It does not pick tasks, batch size, or partners. Landing, per-task update, commit, and handover advancement on main stay on the default single-column layout until the next ordinary cycle.

Deeper rendering and logger wiring live under `docs/runtime/parallel-batch-dashboard.md`, `parallel-dashboard-panes.md`, `parallel-clean-main-dashboard.md`, `parallel-pane-phases.md`, and `parallel-cycle-logger.md`.

## When the split is on or off

| Moment | Dashboard |
|--------|-----------|
| Clean main needed for a batch of two or more | Single column stays up through phase `clean-main` (see below) until parallel agents start. |
| Split **on** | Immediately after the log line `Starting parallel worktree agents`, once any clean-main cleanup agent from the same batch prep has finished. |
| Split **off** | When `run_parallel_worktree_batch` returns, including when it raises; `end_parallel_dashboard` runs in a `finally` block. Work after that (for example `land_ready_worktrees` and `finish_landed_tasks`) uses the normal single column again. |

The split is **not** opened for:

- A batch of **one** task (including resume-as-one),
- **`--dry-run`** (no agents),
- **`[parallel] max_agents = 1`** (only single-task cycles).

Those paths keep the existing one-column dashboard from `log_cycle_start`.

## Pane phases

While the split is active, each batch member has its own pane. Phase updates come from the parallel scheduler `on_phase` hook (`parallel-worktree-phases.md`). Expected pane phase strings:

| Phase | Typical meaning |
|-------|-----------------|
| `implementing` | Worktree implementation agent running. |
| `waiting to verify` | Implementation finished; waiting for the serial verification lock on main. |
| `verifying` | Orchestrator verification for this member's worktree. |
| `verify-fix` | Bounded verify-fix agent for this member. |
| `ready-to-land` | Verification passed; patch not yet applied on main. |
| `parked` | Path breach or land conflict; member skipped for verify/land. |
| `update` | Update-phase agent on main for a landed task. |
| `done` | Member finished bookkeeping for this batch step. |

Step icons, parked paths, verify log names, and per-pane heartbeats are described in `docs/runtime/parallel-pane-phases.md`.

## Clean-main column (before the split)

When `_recover_dirty_main_checkout` runs for a multi-task batch, the dashboard stays on **one** column:

- Meta phase `clean-main`.
- Batch header with cycle numbers and the batch task ids on the **Tasks** line.
- A single running step: **Clean main checkout**.

`begin_parallel` clears that activity and plan buffer and turns on the split; it does not copy clean-main content into the panes. See `docs/runtime/parallel-clean-main-dashboard.md` and `docs/tasks/parallel-batch-clean-main.md`.

## Plain mode (`--plain`)

Rich layout is disabled, but parallel batches of two or more still report phase changes. Each hook emits **one** warning line per change:

```text
parallel pane task=<id> phase=<phase>
```

No ASCII split is drawn; `detail` from the scheduler is not included in the plain line. The same string is written to `cycles.jsonl` when cycle JSONL logging is enabled.

## Tests

`tests/test_parallel_tui.py` — split header and panes, clean-main single column, `note_parallel_phase` plain and Rich behavior, and `_parallel_dashboard_brackets_batch` begin/end eligibility (`-k parallel_dashboard`). Batch scheduling and clean-main gating: `tests/test_parallel_schedule.py`.