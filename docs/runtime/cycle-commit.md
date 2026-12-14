# Cycle Commit, Consecutive-Restore Loop Breaker, and Run-Start Dirty Guard

`src/cyclopsctl/cycle_commit.py` holds the per-cycle commit-baseline, path-breach repair, dependency-reopen, and local task commit helpers extracted from `src/cyclopsctl/loop.py`. All extracted symbols are re-exported from `cyclopsctl.loop` for backward compatibility.

## Extracted Symbols

- `_ensure_commit_baseline_before_implementation`
- `_local_commit_baseline`, `_task_paths_for_commit`, `_effective_task_paths`, `_plan_local_task_commit`
- `_revert_done_to_in_progress`, `_done_dependency_owners_for`, `_raise_path_breach`
- `_reopen_breach_owners`, `_restore_other_breaches`, `_repair_path_breach_or_abort`
- `_commit_verified_local_task`
- `capture_run_start_porcelain`, `reset_unrestored_paths`, `REPEATED_RESTORE_THRESHOLD`

`_plan_local_task_commit` and `_commit_verified_local_task` resolve `_task_paths_for_commit`, `git_author_ident_configured`, and `commit_staged_plan` through `cyclopsctl.loop` so existing monkeypatches targeting `cyclopsctl.loop.*` continue to work.

## Consecutive-Restore Loop Breaker

`_run_cycle_loop` tracks `consecutive_restored_paths: dict[str, int]` across cycles and a per-cycle `cycle_restored_paths: set[str]`:

- When `_restore_other_breaches` restores an out-of-`paths` file in a cycle, it increments that path's count once for that cycle and records it in `cycle_restored_paths`.
- After each cycle finishes, `reset_unrestored_paths` drops any path not restored in that cycle so non-consecutive restores do not accumulate.
- When any path would reach `REPEATED_RESTORE_THRESHOLD` (`2`) consecutive cycles, `_restore_other_breaches` stops silently reverting it and raises `PathBreachError(task_id, repeated)` naming the conflicting file(s). The cycle loop then escalates that error once through `cycle_recovery.escalate_repeated_path_breach` (`docs/runtime/cycle-recovery.md`).

## Run-Start Dirty File Protection

`run_cycles` captures `run_start_porcelain` once at startup via `capture_run_start_porcelain(config.project_root, dry_run=config.dry_run)` and threads it into `_run_cycle_loop` → `_repair_path_breach_or_abort` → `_plan_local_task_commit` / `_restore_other_breaches` → `failure_recovery.restore_introduced_paths`, as well as `_commit_verified_local_task` → `_plan_local_task_commit` → `plan_task_commit`.

- In `plan_task_commit`, any out-of-`paths` file whose porcelain signature already matched `run_start_porcelain` is ignored (neither staged nor flagged as a path breach), preventing stale reused baselines from blaming a resumed task for files the operator changed between runs.
- Both `restore_introduced_paths` and `recover_failed_run` in `src/cyclopsctl/failure_recovery.py` accept `run_start_porcelain: str = ""` and treat any path present in `run_start_porcelain` as `unrestored`, never running `git checkout HEAD -- <path>` or deleting pre-existing uncommitted files.

## Tests

- `tests/test_cycle_recovery.py` covers `loop` re-exports, the 2-cycle consecutive-restore loop breaker, non-consecutive reset, and `run_start_porcelain` dirty-file protection in `failure_recovery.py` and `cycle_commit.py`.
- `tests/test_task_commit.py` covers `run_start_porcelain` ignoring pre-existing out-of-`paths` files alongside reused baselines and ignoring build/cache output directories (`target/`, `__pycache__/`, `node_modules/`, etc.).
