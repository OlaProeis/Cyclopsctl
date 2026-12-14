# Local task commit

When `[git] commit_per_task` is true, a local cycle in `loop.py` turns that task's new files into one git commit and, on an allowed finish, marks the task done and advances the handover. Cloud cycles, dry-run, and `commit_per_task` false skip the step and keep the normal finish path. A missing commit baseline (not a git work tree) skips the commit and still finishes; the baseline warning was already logged.

The stage list, denylist, and path breaches come from `plan_task_commit` (`local-task-stage-plan.md`). The baseline file is the one `ensure_commit_baseline` wrote before implementation (`commit-baseline.md`).

## Order

1. Implementation.
2. Path-breach check, before verification and before the update phase.
3. Verification, including the flake retry.
4. Update phase.
5. Path-breach check again. A file a done dependency owns reopens that dependency and ends this cycle with no commit and no exit 1. The next cycle is that dependency.
6. Commit, or skip it, as below. Only when verification passed or was not run (`run_by` off, not due, or no command) does a commit happen.
7. On an allowed finish: reconcile the task to `done`, `write_next_handover`, then `verify_handover_advanced`. A failed `git commit` never reaches this step.

## Commit

`commit_staged_plan` stages the planner's paths with `git add --`, splitting the list so each command line stays under the Windows 32767-character limit, then one `git commit -m <subject> -m <body>`. There is no `--no-verify` and no git-config change. The subject and body are the planner's `task <id>: <title>` line and `Cyclopsctl-Task: <id>` trailer. After a successful commit the baseline file is deleted. `OSError` from `git add` or `git commit`, including WinError 206, is `TaskCommitError`.

## Path breach

A path this task introduced is restored before the run exits: a new file is deleted, and a tracked file is checked out from `HEAD`. The cycle then continues, including on the check before commit. A path that was already dirty in the commit baseline is not restored. That breach does not commit and does not advance the handover. If the task was marked `done`, it is set back to `in-progress`. The baseline stays. Stderr gets one line listing the paths (`Task <id>: path breach: …`). The run raises `PathBreachError` (`TaskCommitError`), which exits **1**.

A lockfile whose manifest is already in the task's `paths` is not a breach. It is staged with the other allowed paths. The manifest-to-lockfile map is in `local-task-stage-plan.md`. A lockfile whose manifest is outside `paths` is still a breach, including a `Cargo.lock` rewrite on a source-only task.

Before that restore, cyclopsctl makes one repair attempt (`path-breach-repair.md`). The same agent is asked to move stray files back into `paths`. A file owned by a done dependency is not edited by that repair. That dependency is set back to `in-progress`, the current task returns to `pending`, and the next cycle resumes the dependency. Restores are logged in `.cyclopsctl/logs/failure-recovery.jsonl`.

## Skip or hold

Still only when `commit_per_task` is true.

| Situation | Log | Finish | Baseline | Exit |
|-----------|-----|--------|----------|------|
| `git var GIT_AUTHOR_IDENT` is non-zero | `Task <id>: git has no user.name or user.email; not committing.` | done, handover advances | deleted | 0 |
| Nothing left to stage | `Task <id>: no file changes to commit.` | done, handover advances | deleted | 0 |
| Verification still red (`on_failure = continue`) | `Task <id>: verification failed; not committing.` | done, handover advances | deleted | 0 |
| `git commit` exits non-zero, including a hook | git's output on stderr | stays in-progress, handover unchanged | kept | 1 |
| `git add` or `git commit` raises `OSError`, including WinError 206 | the exception text on stderr | stays in-progress, handover unchanged | kept | 1 |

Git config is never changed. An empty stage list does not become an empty commit. `on_failure = stop` raises before the update phase, so the red-suite row is not reached. Deleting the baseline after a red suite lets the next task's new baseline treat those dirty files as pre-existing, so they are not staged. A later run of a task whose commit failed reuses the kept baseline and can commit the same file.

Denylist paths (orchestrator state, secrets, handover files) are not staged. Parallel apply and cloud publish commits are out of scope.
