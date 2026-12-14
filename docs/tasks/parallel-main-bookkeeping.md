# Update, commit, and clear landed tasks on main

After `land_ready_worktrees` copies ready diffs onto the main checkout, `finish_landed_tasks` (`parallel_schedule.py`) runs the update phase and the per-task commit there, then clears each task that is allowed to finish. `loop._run_parallel_worktree_batch` calls it immediately after landing. Update, `memory add`, and `tasks set-status` run against the main checkout, not inside a worktree.

## Order

Ready records are handled in ascending task id. Parked records are skipped and remembered.

1. The update prompt is the on-disk update handover plus one line: the implementation is already on main, and the agent must not edit files outside `docs/`, `ai-context.md`, `CHANGELOG.md`, and `README.md`. `compose_parallel_main_update_prompt` then attaches ai-context and that task's stored topic bodies (`attach_ai_context=True`) and appends `## Topics for this task` (ids only). The agent is a new session on the main checkout (`CycleSession.start_update`). The worktree implementation session is already closed, so `run_update` is not used here. See `parallel-member-topics.md`.
2. The commit uses `plan_task_commit` and `commit_staged_plan` against the porcelain baseline `land_ready_worktrees` captured for that task before any apply (`ensure_commit_baseline` on main). Paths that belong to another batch member's `paths`, paths that belong to any other task that still has a parallel record, and paths left dirty because an earlier task skipped its commit, are absorbed into that baseline so they are neither staged nor a breach. A resume that finishes one member still leaves the other member's landed files alone.
3. A red task (`skipCommit` on the parallel record), missing git identity, `commit_per_task` off, or an empty stage list does not commit. A path breach, a non-zero `git commit`, or `TaskCommitError` (including `OSError` / WinError 206 from `git add` or `git commit`) leaves that task in progress, keeps its baseline, worktree, and parallel record, and continues with the other members.

## Allowed finish

Mark the task `done`, and when the record has `flakeRetry` (the worktree flake rerun passed) write the same flaky verification fact as a one-task cycle when `record_flake_facts` is on. Advance `current-handover-prompt.md` with `write_next_handover`, `git worktree remove --force` the worktree, and delete the parallel record and that task's baseline.

If any member was parked or a commit failed, the other ready members still finish, then `ParallelBatchIncompleteError` (exit 1) is raised.

## Phase hook

Optional `on_phase` on `finish_landed_tasks` emits `update` (empty) before the update agent, `done` (empty or `not committing`) when the member clears, and `update` with `failed` when the update step or commit fails for that id without stopping siblings. See `parallel-worktree-phases.md`.

## Tests

`tests/test_parallel_schedule.py` — two landed tasks produce two commits on main; a skipped red commit is not in the next task's commit; a successful finish removes both worktrees, records, and baselines and advances the handover; a parked sibling lets the ready task finish, then the call raises exit 1.
