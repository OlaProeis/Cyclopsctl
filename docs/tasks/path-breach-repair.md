# Path breach repair

A local cycle checks the commit allowlist after implementation, before verification. A breach is not committed and does not widen `paths`. Cyclopsctl makes one repair attempt, then either continues, reopens the task that owns the file, or aborts.

## Repair

Stray paths that no done dependency owns are sent back to the same implementation agent. The prompt lists the allowed paths and the extra paths. The agent moves the work into the allowed paths and deletes or reverts the rest. Cyclopsctl then plans the commit again.

When that second plan has no breach, the cycle continues to verification. The attempt is one line in `.cyclopsctl/logs/path-repair.jsonl` with `"action": "repaired"`.

## Reopen

A breach path that equals, or sits under, a path listed on a done dependency belongs to that dependency. The nearer dependency wins when more than one lists it. The repair prompt does not edit those files.

Cyclopsctl sets each owning task to `in-progress`, sets the current task back to `pending`, and writes a fresh commit baseline for each owner with those paths removed. The next cycle selects the owner, so the file is part of that task's commit instead of looking pre-existing. The log line uses `"action": "reopened"` and `reopened_task_ids`. No new task is inserted.

A done task that is not a dependency of the current task is not reopened, even when it lists the file. The repair has to move or revert that edit. In a multi-crate workspace that is common: the crate manifest can belong to an earlier task this task does not depend on. The repair then records `repaired` and the current task can finish without that edit.

## Abort

A stray path that is still outside the allowlist after the repair aborts the run with `PathBreachError` (exit 1). The task stays `in-progress` and the baseline is kept. The log line uses `"action": "aborted"`. The check immediately before commit does not repair again. A new breach there aborts the same way.

Worktree batches do not run this repair. A worktree breach still parks that member (`parallel-worktree-path-breach.md`).

## Tests

`tests/test_task_commit.py` — a repair that deletes the extra file commits the task; a repair that leaves the extra file exits 1 before verification; a done dependency's file reopens that task, and the following cycle commits the file as that task.
