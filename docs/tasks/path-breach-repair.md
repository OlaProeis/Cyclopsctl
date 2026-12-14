# Path breach repair

A local cycle checks the commit allowlist after implementation, before verification. A breach is not committed and does not widen `paths`. Cyclopsctl asks the agent to move the work once, restores paths that task introduced, or reopens the task that owns the file.

## Repair

Stray paths that no done dependency owns are sent back to the same implementation agent. The prompt lists the allowed paths and the extra paths. The agent moves the work into the allowed paths and deletes or reverts the rest. Cyclopsctl then plans the commit again.

When that second plan has no breach, the cycle continues to verification. The attempt is one line in `.cyclopsctl/logs/path-repair.jsonl` with `"action": "repaired"`.

## Reopen

A breach path that equals, or sits under, a path listed on a done dependency belongs to that dependency. The nearer dependency wins when more than one lists it. The repair prompt does not edit those files.

Cyclopsctl deletes the **caller** task's commit baseline before setting the caller back to `pending`, so the next caller cycle captures a fresh porcelain snapshot instead of reusing a stale baseline that can ping-pong reopen forever.

For each owner, cyclopsctl sets status to `in-progress`, writes a fresh commit baseline with the breached paths omitted from porcelain, and atomically writes `.cyclopsctl/reopen-note/<sanitized-tag>/<owner-id>.json` with `caller_task_id`, `caller_title`, `breach_paths`, and a capped `git diff --stat HEAD --` of those paths (max 4,000 characters). Before the owner's implementation prompt is sent, cyclopsctl appends a `## Reopen context` section naming the caller, paths, and diffstat and asking the agent to incorporate or cleanly resolve the caller's work. The sidecar is deleted once that owner finishes implementation (or when recovery widens paths and clears the owner's baseline).

The check after the update phase reopens the same way. That cycle does not commit and does not exit 1. The following cycle is the owner.

### Uncommitted owner

Within one `run_cycles` call, cyclopsctl tracks task IDs whose latest completion skipped a per-task git commit (for example red verification with `[verification] on_failure = "continue"`). If a breach would reopen only owners that are all in that set, cyclopsctl does **not** reopen; it logs `"action": "aborted"` to path-repair and raises `ReopenUncommittedOwnerError` with incident key `reopen_uncommitted_owner` (exit code 2). Recovery agent wiring for that incident is separate.

A done task that is not a dependency of the current task is not reopened, even when it lists the file. The repair has to move or revert that edit. In a multi-crate workspace that is common: the crate manifest can belong to an earlier task this task does not depend on. The repair then records `repaired` and the current task can finish without that edit.

## Abort

A stray path that this task introduced, and that the agent did not move, is restored without another agent. An untracked file is deleted. A tracked file is checked out from `HEAD`. The cycle then continues, and the same restore runs again on the check before commit. Each restore is one line in `.cyclopsctl/logs/failure-recovery.jsonl` with `"action": "restored"`.

A path that was already dirty in the task's commit baseline is ignored. Out-of-allowlist paths that were already dirty with the same porcelain signature at `run_start_porcelain` (for example files added or edited between a cancelled run and a resumed run with a reused baseline) and standard build/cache outputs (`target/` at repo root, `__pycache__/`, `node_modules/`, `.pytest_cache/`, etc.) are also ignored rather than flagged as breaches. If a breach path cannot be restored because it was already dirty when restore runs, that breach still aborts the run with `PathBreachError` (exit 1), leaving the task `in-progress`, keeping the baseline, and logging `"action": "aborted"`.

When the process does exit on a path breach, a worktree path breach, or a parallel batch that stopped early, the pipeline desk restores introduced paths when it can and restarts the run under the existing restart cap (`docs/tasks/desk-outcome.md`). It does not edit the task's `paths`.

Worktree batches do not run the agent repair. A worktree breach still parks that member (`parallel-worktree-path-breach.md`). The desk restarts that run; it does not edit the worktree from the main checkout.

## Tests

`tests/test_task_commit.py` — a repair that deletes the extra file commits the task; an introduced file the agent leaves behind is restored and the task still commits; a done dependency's file reopens that task, and the following cycle commits the file as that task. `tests/test_loop_reopen.py` — caller baseline deleted on reopen, `## Reopen context` injection and sidecar cleanup, and `reopen_uncommitted_owner` when every owner skipped commit in this run. `tests/test_failure_recovery.py` — restore rules and the desk restart.
