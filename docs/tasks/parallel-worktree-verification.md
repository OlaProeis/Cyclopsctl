# Verify worktree agents one at a time

A batch of two or more local tasks starts implementation agents together, then runs orchestrator verification on one finished worktree at a time. Landing the diff onto main is a later step in the same loop helper (`parallel-worktree-landing.md`). The update phase and the per-task commit are not done here.

## When it runs

`run_cycles` calls `loop._run_parallel_worktree_batch` only when `plan_local_batch` returns two or more task ids and the run is not a dry run. That path verifies, then lands ready diffs (`parallel-worktree-landing.md`). It does not send the update prompt and does not commit. A batch of one keeps the normal single-task cycle.

Agents are created with `compose_parallel_worktree_implementation_prompt`. Each session's project root is the task worktree, so agent cwd is the worktree. They share the process bridge already opened for the run (`make_session` pops an optional `project_root`).

## Path breach (before verification)

Each finished agent takes the verification lock, then runs the worktree path-breach check (`parallel-worktree-path-breach.md`) before the pytest subprocess. A breach parks that task and skips verification; siblings continue.

## Verification lock

`run_parallel_worktree_batch` (`parallel_schedule.py`) starts one thread per batch member. As each `wait()` returns, the thread takes one `threading.Lock` and verifies alone, in finish order.

The command string is the same orchestrator command. For that subprocess only:

- cwd is the worktree
- `PYTHONPATH` is `<worktree>/src` when that directory exists, then `<worktree>`, then the previous value (`prepend_worktree_pythonpath` / `worktree_subprocess_env`)

Logs stay under the main checkout `.cyclopsctl/logs/` as `verify-task-<id>-cycle-<N>.log`. A flake retry uses the `-flake` suffix; fix attempts use `-fix<N>`. Flake retry and `run_verify_fix` on that same agent use the same command, cwd, and env. `max_fix_attempts` comes from `[verification]`.

## Records

| Outcome | Parallel record |
|---------|-----------------|
| Passed, or verification not run (`run_by` not orchestrator, not due, or no command) | `phase` `ready-to-land` |
| Red and `on_failure = continue` | `ready-to-land` plus `skipCommit: true` (commit is skipped later; this step does not land) |
| Red and `on_failure = stop` | Every batch record reverted to `implementing`. Other agents are cancelled. Tasks stay `in-progress`. `VerificationFailedError` is raised. Apply is not called. |

A record that is already `ready-to-land` does not start another implementation agent.

## Ctrl+C during the batch

Operator interrupt while agents are in flight (or a verification subprocess is stopped) is handled in `parallel-batch-interrupt.md`. It is not the same as red-suite `on_failure = stop`.

## Tests

`tests/test_parallel_schedule.py` — verification cwd and `PYTHONPATH`, `ready-to-land` without an update or apply call, `on_failure = stop` cancelling the sibling, leaving both records `implementing` and both tasks `in-progress`, and Ctrl+C cancelling every agent without landing (`parallel-batch-interrupt.md`).
