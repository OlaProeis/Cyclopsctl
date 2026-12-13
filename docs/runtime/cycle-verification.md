# Cycle Verification (`cycle_verification.py`)

`src/cyclopsctl/cycle_verification.py` owns per-cycle orchestrator verification and the end-of-tag full verification gate. All extracted helpers (`_run_orchestrator_verification`, `_run_tag_final_verification`, `_OrchestratorVerificationCapture`, `_sync_known_baseline_failures`, `_sync_prior_red_signature`, `_split_baseline_failures`, `_failure_ids`, `_describe_verify_fix_failure`, `_resolve_verification_command`, `_collect_verify_fix_allowed_paths`, `_verify_fix_keeps_tests`, `_escalate_new_verification_regression`) are re-exported in `src/cyclopsctl/loop.py` so existing callers and monkeypatches continue to work.

## Two-tier cycle execution

`_run_orchestrator_verification` resolves each cycle's command through `resolve_verification_plan` (`src/cyclopsctl/verification.py`) using `verification_tier_state["completed_since_full"]`, declared task paths, and changed worktree paths:

- **Targeted (`tier="targeted"`):** runs the narrowed command and increments `completed_since_full`.
- **Full (`tier="full"`):** runs the full verification command (when `mode == "full"`, `completed_since_full + 1 >= full_every_n_cycles`, or no targeted tests match) and resets `completed_since_full` to `0`.
- **Docs-only skip (`tier="skip"`):** skips verification when only bookkeeping docs changed and increments `completed_since_full`.

Tier metadata (`tier`, `target_count` for `CycleLogger`, `targeted_files` for `RichCycleLogger`) is forwarded on `log_suite_start` and `log_suite_result`.

## End-of-tag full verification gate

Before `_run_cycle_loop` sets `result.empty_queue = True` (in `_finish_idle_run` or on iteration completion), `_run_tag_final_verification` runs when:

- `not config.dry_run`
- `verification.orchestrator_runs`
- `verification.mode == "targeted"`
- `verification.full_on_tag_complete` is `True`
- `completed_since_full > 0`

It executes the full verification command with `run_kind="tag_full"` and logs to `.cyclopsctl/logs/verify-tag-final-<tag>.log` (with `-rN` collision suffix if needed), resetting `completed_since_full` to `0`. On failure:

1. If recovery is active, invokes one bounded recovery attempt with `kind="tag_final_verification_failed"` and re-runs once if recovery returns `resolved` or `widen_paths`.
2. If still failing and `on_failure == "stop"`, raises `VerificationFailedError`.
3. If `on_failure == "continue"`, records a runtime fact (tags `verification`, `failing`, `tag-final`) and logs a warning with `failing_tests` and `log_path`.

## Tests

See `tests/test_verification_tiers.py`.
