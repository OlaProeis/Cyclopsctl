# Phase hook on the worktree batch

`run_parallel_worktree_batch` accepts an optional `on_phase` hook, `Callable[[str, str, str], None]`. The default `None` calls nothing. The hook is `(task_id, phase, detail)` with `task_id` as a string. The module does not import Rich. The same hook is passed into `_verify_one_worktree`. Landing, `finish_landed_tasks`, and dashboard rendering do not use it. This function does not emit `update`.

## When it fires

| Moment | Phase | Detail |
|--------|-------|--------|
| Record is already `ready-to-land` at worker start | `ready-to-land` | empty; `implementing` is not emitted and `start_agent` is not called |
| `start_agent` is called, before `handle.wait` | `implementing` | empty |
| After `wait` returns, before the verification body | `waiting to verify` | empty |
| Suite subprocess starts (including flake and fix retries) | `verifying` | log file name only, such as `verify-task-<id>-cycle-<n>.log` |
| `run_verify_fix` starts | `verify-fix` | empty |
| Record written `ready-to-land` after a pass or a skipped suite | `ready-to-land` | empty |
| Suite failed and `on_failure` is `continue` | `ready-to-land` | `verify-failed` |
| Record written `parked` for a path breach before the suite | `parked` | `breach`, a newline, then `breachPaths` one per line |

A conflict park is written by landing, not by this batch function.

## Tests

`tests/test_parallel_schedule.py` uses a fake hook and no Rich console: `implementing` arrives before `wait` returns, then `waiting to verify` and `verifying` with the log name; a member that is already `ready-to-land` does not emit `implementing`; a breach emits `parked` with `breach` and the path; callers that omit the hook keep the previous batch results.
