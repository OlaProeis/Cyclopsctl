# Pre-planner diffstat capture

Before the worktree is restored on a non-winning measurement, the loop captures a concise view of attempt changes for the planner agent.

`capture_pre_planner_diffstat` in `iteration_plan.py` diffs the project worktree against the pre-measurement winning tree (`baseline_tree`, usually prior `best.tree`). When that is null, it compares to `HEAD` (or the empty tree when there is no commit). Paths use the same denylist as winning commits (`denied_iteration_path` in `iteration_tree.py`: `.cyclopsctl/**` and secret paths). `preserve_paths` are omitted from the code stat; touched preserved files are listed on a `Preserved artifacts updated:` footer (`docs/tasks/iteration-plan-hypothesis.md`).

## Output

- Uses `git diff --stat` on allowed paths; name-only and porcelain lists include untracked files, with `--no-index` stat lines for files that only exist in the worktree.
- Capped at 100 lines; a truncation line is appended when needed.
- When git is unavailable or a command fails: one warning (`iteration pre-planner diffstat skipped`) and an empty string.

The captured string is passed to `build_iteration_planner_prompt` as `pre_restore_diffstat` (see `iteration-planner-prompt.md`). SDK invocation and patch apply are later tasks.

## Call order

Capture runs while the attempt is still on disk, before `restore_winning_tree` when the measurement did not become best. The diffstat is not recomputed after restore.

## Tests

`tests/test_iteration_plan.py` — prompt includes diffstat content; baseline uses a prior winning tree; denylist omits `.env` and `.cyclopsctl`; a broken `run_git` stub yields empty diffstat and warning.