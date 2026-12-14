# In-cycle regression split and verify-fix path allowance

`_run_cycle_loop` keeps `known_baseline_failures: set[str]` for the whole invocation, next to `verification_baseline["prior_red_signature"]`. `_run_orchestrator_verification` updates the set from the cycle's final suite result.

## Baseline failures

Failure IDs come from `extract_failure_signature` on the verification log (or output tail).

| Suite result | `known_baseline_failures` |
|--------------|---------------------------|
| Passed | Cleared |
| Still red and `[verification] on_failure` is `continue` | Replaced with the remaining failure IDs |
| Still red and `on_failure` is `stop` | Left unchanged (the run raises) |

On the **initial** red run, when `failed_tests` is non-empty and every ID is already in the set, the cycle logs `Verification failed with N pre-existing baseline failure(s) and 0 new regressions; skipping verify-fix.` and skips both the flake repeat and `verify-fix`.

When `new_failures = sorted(set(failed_tests) - known_baseline_failures)` is non-empty, those IDs and the overlapping pre-existing IDs are passed to `build_verification_fix_prompt`.

## Preserved verify-fix test edits

Single-task local cycles pass a `verify_fix_allowed_paths` list into verification. Parallel worktree batches do not.

Before `run_verify_fix`, the loop stores porcelain and `parse_verification_metrics` for the red result. After the post-fix re-run, paths whose porcelain changed are kept when all of the following hold:

- The re-run passed, or `failed` strictly decreased with no new failing test IDs.
- `total` did not drop, and `skipped` / `filtered_out` did not rise.
- `detect_test_weakening_in_diff` finds nothing in the verify-fix diff (tracked `git diff HEAD` plus untracked files as added lines).
- `is_test_or_fixture_path` matches the path.

That list is `extra_allowed_paths` for the **post-update** `_repair_path_breach_or_abort` and `_commit_verified_local_task` only. Production files outside `task.paths` stay breaches.

## Escalation

After `verify-fix`, if new failure IDs remain, `escalate_new_regressions` is true, `on_failure` is `continue`, and `_recovery_should_invoke` is true, the loop calls `run_recovery` once:

- `kind="new_verification_regression"`
- `exit_code=2`
- `incident_key=f"regression:{task_id}"`
- `affected_task_ids=(task_id,)`
- `failure_log_path` from the red result

`resolved` and `widen_paths` re-run verification once and may add the same kind of test/fixture paths. `halt`, `capped`, and a recovery error log a warning and fall through to the existing continue path. They do not raise. Between-cycles maintenance is not part of this path.
