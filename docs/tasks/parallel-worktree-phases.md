# Parallel phase hooks

`parallel_schedule.py` exposes the same optional hook on the worktree batch and on landing / finish: `Callable[[str, str, str], None]`, default `None` (no-op). Arguments are `(task_id, phase, detail)` with `task_id` as a string. The module does not import Rich. `loop._run_parallel_worktree_batch` passes one shared hook from `_parallel_batch_on_phase` that forwards to `CycleLogger.note_parallel_phase` for multi-member batches (`runtime/parallel-cycle-logger.md`).

## `run_parallel_worktree_batch`

The hook is passed into `_verify_one_worktree`. This function does not emit `update`, `done`, or conflict `parked`.

| Moment | Phase | Detail |
|--------|-------|--------|
| Record is already `ready-to-land` at worker start | `ready-to-land` | empty; `implementing` is not emitted and `start_agent` is not called |
| `start_agent` is called, before `handle.wait` | `implementing` | empty |
| After `wait` returns, before the verification body | `waiting to verify` | empty |
| Suite subprocess starts (including flake and fix retries) | `verifying` | log file name only, such as `verify-task-<id>-cycle-<n>.log` |
| `run_verify_fix` starts | `verify-fix` | empty |
| Record written `ready-to-land` after a pass or a skipped suite | `ready-to-land` | empty |
| Suite failed and `on_failure` is `continue` | `ready-to-land` | `verify-failed` |
| Record written `parked` for a path breach before the suite | `parked` | `breach`, a newline, then breach paths one per line |

A conflict park is written by `land_ready_worktrees`, not by this batch function.

## `land_ready_worktrees`

Applying a diff does not emit a phase; the pane stays at `ready-to-land` until a conflict or until finish moves it.

| Moment | Phase | Detail |
|--------|-------|--------|
| `git apply` or untracked copy fails | `parked` | `conflict`, a newline, then conflict paths one per line |

## `finish_landed_tasks`

| Moment | Phase | Detail |
|--------|-------|--------|
| Before `update_fn` | `update` | empty |
| `update_fn` or commit fails for that member | `update` | `failed`; other ready members continue in ascending task id order |
| Member cleared after update and commit (or skip) | `done` | empty, or `not committing` when commit was skipped (`skipCommit` or equivalent) |

Parked records are not finished here and do not emit these phases.

## Tests

`tests/test_parallel_schedule.py` uses fake hooks without Rich: batch path (`implementing` before `wait`, breach `parked`, omitted hook unchanged); landing conflict emits `parked` with `conflict` and paths and does not emit `update`; finish emits `update` then `done`, `not committing` on skip, and `update`/`failed` on a raising `update_fn` while the next member still gets `update`.