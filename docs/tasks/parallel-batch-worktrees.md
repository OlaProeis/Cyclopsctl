# Detached worktrees and parallel records for multi-task batches

When a cycle runs more than one local task at once, each member gets a **sibling** detached worktree and a JSON record under the main checkout. Implementation agents (later tasks) run in those worktrees; bookkeeping stays on main.

## When it runs

After `ensure_clean_main_for_multi_task_batch` and before `in-progress` marks, `loop._plan_and_mark_local_batch` calls `ensure_parallel_worktrees_for_batch` when `len(plan.task_ids) >= 2`. Batches of one skip worktree setup entirely.

Full order for a multi-task batch:

1. `plan_local_batch`
2. Log batch lines
3. `ensure_clean_main_for_multi_task_batch` (cleanup agent once when dirty, then the porcelain check)
4. `ensure_parallel_worktrees_for_batch`
5. Mark every member `in-progress`

`--dry-run` skips steps 3–5.

## Worktree paths

For task id `N`, the path is:

```text
<parent-of-project>/<project-dir-name>.cyclopsctl-worktrees/<N>
```

Example: project root `G:\DEV\Cyclopsctl` → `G:\DEV\cyclopsctl.cyclopsctl-worktrees\18`.

Paths must not lie inside the project root or under `.cyclopsctl/` on main.

Creation:

```bash
git worktree add --detach <path> HEAD
```

If Git already lists that path as a worktree for this repo, it is **reused** (no second `worktree add`).

## Foreign repository guard

Before `worktree add`, cyclopsctl walks parents of the target path and compares `git rev-parse --git-common-dir` to the main checkout’s common dir. If the sibling path would sit inside **another** repository’s working tree (for example a nested repo whose parent is a separate Git root), setup fails with `ParallelWorktreeError` (exit **1**) and no agents start.

## Parallel records

On the **main** checkout, each batch member gets:

```text
.cyclopsctl/parallel/<sanitized-tag>/<task-id>.json
```

Tag directory names use `sanitize_tag_filename` (same as parse-warnings). The file is written atomically via `write_atomic`.

Initial payload:

| Field | Value |
|-------|--------|
| `worktreePath` | Absolute path to the worktree (posix in JSON) |
| `taskId` | Integer task id |
| `phase` | `"implementing"` |

Parallel records also store `baselineCommit` (HEAD when the worktree is registered) for the path-breach diff before verification (`parallel-worktree-path-breach.md`). Later tasks may set `ready-to-land` or `parked` with reasons `breach` or `conflict`. This task only creates the initial `implementing` record plus `baselineCommit`.

## Errors

| Error | When |
|-------|------|
| `ParallelWorktreeError` | Git missing, `worktree add` failure, path inside project, foreign repo sibling, main not a Git repo |
| `DirtyMainCheckoutError` | Dirty main after the one cleanup agent (runs before worktrees) |

Both map to exit **1** through `errors.exit_code_for`.

## API

| Symbol | Role |
|--------|------|
| `parallel_worktree_path(project_root, task_id)` | Compute sibling worktree path |
| `parallel_record_path(project_root, tag, task_id)` | Compute record JSON path on main |
| `ensure_parallel_worktrees_for_batch(project_root, task_ids, *, tag, run_fn)` | Ensure worktrees + records for a batch |

Injectable `run_fn` matches `git_summary.RunFn` for tests.

## Tests

`tests/test_parallel_schedule.py` — worktree paths outside the project; JSON starts as `implementing`; second `ensure_parallel_worktrees_for_batch` reuses worktrees; nested parent repo blocks the batch (`pending`, single main worktree); integration with `_plan_and_mark_local_batch` after a clean main.

## Out of scope (later tasks)

Per-task prompts, verification in worktrees, apply/land, resume policy, and record phase transitions beyond the initial `implementing` state.