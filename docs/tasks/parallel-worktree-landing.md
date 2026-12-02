# Land a ready worktree diff on main

After every member of a multi-task batch is `ready-to-land` or `parked`, copy each ready task's path-limited diff onto the main checkout. Update, the per-task commit, and `git worktree remove` run next in `finish_landed_tasks` (see `parallel-main-bookkeeping.md`).

## When it runs

`loop._run_parallel_worktree_batch` calls `land_ready_worktrees` only after `run_parallel_worktree_batch` returns. A verification failure with `on_failure = stop` raises before landing, so nothing is applied. The next batch does not start until this step finishes.

## What is applied

`land_ready_worktrees` (`parallel_schedule.py`) walks task ids in ascending order and skips records that are not `ready-to-land`. For each ready record it diffs the worktree from `baselineCommit` (`worktree_paths_changed_since`), then `paths_to_land` keeps paths that sit inside the task's `paths`, plus companion lockfiles of those manifests, and drops the per-task commit denylist (handover files, secrets, orchestrator state).

Tracked changes are applied with `git diff --binary --no-renames` and `git apply --ignore-whitespace` (check, then apply) on the main checkout. Ignoring whitespace lets a CRLF working tree take a patch whose context is LF. A patch that is already on main is a successful land, not a conflict, so a resume after a failed commit does not park the task. A real content mismatch still conflicts. Untracked files are copied. The worktree is left in place. The task stays `in-progress`. A clean apply leaves the parallel record at `ready-to-land`.

## Conflicts

If `git apply` fails, or an untracked copy would overwrite different bytes, the touched paths are restored to `HEAD` (checkout for paths in `HEAD`, delete for files `HEAD` does not contain). The record becomes `parked` with `reason` `conflict` and `conflictPaths` listing those paths. Stderr prints `Task <id>: apply conflict: <paths>`. Other ready tasks in the batch still land. Tasks have no `last_error` field.

## Phase hook

Optional `on_phase` on `land_ready_worktrees` reports a conflict park as `parked` with detail `conflict` plus newline-separated paths. A successful apply emits nothing. See `parallel-worktree-phases.md`.

## Tests

`tests/test_parallel_schedule.py` — a clean apply writes only the task paths on main (including a deletion and an untracked file, and not a sibling path or a denylist file); a conflict parks the worktree, restores those paths to `HEAD`, records `conflictPaths`, leaves the task `in-progress`, and still lands a later ready task.
