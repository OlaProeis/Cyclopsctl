# Clean main checkout before a multi-task batch

Parallel batches that run more than one local task at once need a clean main checkout so later worktree landing does not mix operator dirt with task diffs. A batch of one task does not run this check (`max_agents = 1` and similar paths still allow a dirty tree).

## When it runs

`loop._plan_and_mark_local_batch` plans the batch with `plan_local_batch`, logs the planner lines, then—on a real run when `len(plan.task_ids) >= 2`—calls `ensure_clean_main_for_multi_task_batch` before any `in-progress` marks and before `ensure_parallel_worktrees_for_batch`.

Order for a multi-task batch:

1. `plan_local_batch`
2. Log batch lines
3. `ensure_clean_main_for_multi_task_batch` (one cleanup agent when the tree is dirty, then the same porcelain check)
4. `ensure_parallel_worktrees_for_batch` (sibling detached worktrees and `.cyclopsctl/parallel/` records; see `parallel-batch-worktrees.md`)
5. Mark every member `in-progress`

`--dry-run` skips steps 3–5. It does not start the cleanup agent.

## Dirty paths

`ensure_clean_main_for_multi_task_batch` reads `git status --porcelain --untracked-files=all` via `capture_porcelain` and collects paths with `porcelain_paths_outside_denylist` in `task_commit.py`. That uses the same denylist as per-task commits: orchestrator state under `.cyclopsctl/`, secret paths, and both handover prompts. Denylist-only dirt does not block.

If any non-denylist path is present, cyclopsctl does not exit yet. `loop._recover_dirty_main_checkout` starts one local agent on the anchor task's model. While that agent runs, the Rich dashboard stays on the single-column **clean-main** phase (`begin_clean_main_dashboard`); see `docs/runtime/parallel-clean-main-dashboard.md`. The prompt lists the blocking paths and allows that agent to commit real outstanding work or delete untracked junk. It forbids push, history rewrite, secrets, handover edits, and `.cyclopsctl/` edits. The agent uses the update-phase time budget. An agent failure is logged and does not raise on its own.

Cyclopsctl then reads porcelain again. The agent's reply is not the decision.

If the tree is clean, the batch continues to worktrees. If any blocking path remains:

- One stderr line: `multi-task batch requires a clean main checkout: <paths>` (sorted, comma-separated)
- Raises `DirtyMainCheckoutError` (exit **1** via `errors.exit_code_for`)
- No worktree hook, no batch agents, no `in-progress` marks for batch members

The desk does not restart that exit. The cleanup agent already had its one attempt; another run would ask again only on the next launch.

## Tests

`tests/test_parallel_schedule.py` — dirty file outside the denylist blocks a batch of two when nothing cleans it (no worktree, tasks stay `pending`); a recover callback that deletes the file lets the batch continue; a recover callback that leaves the file still blocks, and runs once; denylist-only dirt allows the batch; a batch of one skips the clean-main call. The cleanup prompt names the paths and forbids push. A failed cleanup agent is logged and closed, and does not raise.