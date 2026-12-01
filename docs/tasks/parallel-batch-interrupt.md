# Cancel parallel batch agents on Ctrl+C

When the operator interrupts a multi-task parallel batch while implementation agents are still running, cyclopsctl must stop every agent without landing diffs, committing, or advancing the handover.

## When it runs

`run_cycles` passes the run's `RunInterruptController.stop_requested` into `loop._run_parallel_worktree_batch`, which forwards it to `run_parallel_worktree_batch` as `stop_requested`.

A batch of **one** does not use this path; it keeps the normal single-task cycle interrupt behavior (`runtime/graceful-interrupt.md`).

## Behavior

While batch agent threads are alive, `run_parallel_worktree_batch` polls `stop_requested` on a short interval (same hook used for verification subprocesses).

On interrupt:

1. Set the batch `cancel_all` flag.
2. Call `cancel()` on **every** registered `ParallelAgentHandle` (`_cancel_agents`).
3. Skip verification and `ready-to-land` updates for cancelled members (workers check `cancel_all` before `_finish`).
4. Leave parallel records at `implementing`, worktrees on disk, and tasks `in-progress`.
5. Raise `RunInterruptedError` with exit code **130** and `phase` `parallel`.

`loop._run_parallel_worktree_batch` only calls `land_ready_worktrees` and `finish_landed_tasks` after `run_parallel_worktree_batch` returns successfully, so an interrupt does not apply patches or run per-task commits.

If a verification subprocess is stopped via `stop_requested` while a worktree is under the verification lock, the batch takes the same interrupt path (no mistaken `ready-to-land`).

This is separate from verification failure with `[verification] on_failure = stop` (task 20), which cancels siblings after a red suite but raises `VerificationFailedError`, not `RunInterruptedError`.

## Related

- Cooperative SIGINT: `runtime/graceful-interrupt.md`
- Verification failure stop: `parallel-worktree-verification.md`
- Landing only after a successful batch step: `parallel-worktree-landing.md`

## Tests

`tests/test_parallel_schedule.py` — `test_interrupt_cancels_parallel_agents_without_landing`: two held fake agents, interrupt once both are registered; both cancelled, exit 130, records and worktrees unchanged, tasks `in-progress`, land/finish not invoked.