# Loop recovery wiring

`_run_cycle_loop` calls `run_recovery` for reopen loops, recoverable exits 1, 2, and 5, and (via `evaluate_gate`) mechanical gate failures before the exit-4 brake. See `docs/tasks/phase-gate-recovery.md`.

## Counters

Each `run_cycles` call owns one `LoopGuard(config.recovery.loop_threshold)`, `incident_attempts`, and `run_recovery_attempts`. `RunLoopResult.recovery_attempts` increments when the action is `resolved`, `widen_paths`, or `retry_with_fallback_model`.

A successful dependency reopen records `record_reopen(caller, owner)`. A turn that does not complete the task records `record_non_advance`. The next turn that still involves that pair or task, once the count is at `loop_threshold`, does not reopen or retry. It calls `run_recovery` with `kind="loop_detected"` and incident key `loop:{caller}:{owner}` (pair wins over `loop:task:{id}`).

## Exit triage

| Exit | When recovery runs |
|------|--------------------|
| 1 | `PathBreachError`, other `TaskCommitError`, `DirtyMainCheckoutError`, `ParallelWorktreeError`, `ParallelBatchIncompleteError` |
| 2 | Verification, handover, alignment, ai-context, and implementation-handover errors; `TaskQueueBlockedError`; non-startup `AgentRunError` after transient retries; `ReopenUncommittedOwnerError`; phase-step limit |
| 5 | Stuck phase after the `stuckReplans` cap (`kind="stuck_phase"`) |
| 4 | Mechanical gate fail verdict before the brake (`kind="gate_mechanical_failed"`, incident `gate:{gate_id}`) |

`resolved` and `widen_paths` delete affected commit baselines, rewrite the handover, reset the matching guard counters, and retry the step. `retry_with_fallback_model` does the same refresh when a cross-provider fallback model remains; otherwise it logs and keeps the original exit (see `docs/tasks/recovery-loop-fallback-model.md`). `halt` and `capped` keep the original exit code. `_invoke_run_recovery` logs recovery start/finish through `CycleLogger`, suppresses `run_recovery` halt stderr during Live, and attaches `recovery_diagnosis` / `recovery_action` on the re-raised exception (see `docs/tasks/recovery-lifecycle-logging.md`). An exception from the recovery agent (other than `RunInterruptedError`) is logged and treated as not resumed, so the original error or phase stop still wins.

Task-scoped exception recovery fills `affected_task_ids`, suffixes plain `incident_key` values with the active task id, and forwards `failed_model_id` and `bridge_error_code` into `run_recovery`. See `docs/tasks/recovery-exception-scoping.md`.

Recovery is not called when `[recovery] enabled` is false, for startup/config/API-key/`ParseCancelled` (exit 1), human gate waiting (exit 3), cloud hold (exit 6), or `RunInterruptedError` (exit 130). `run_cycles` also skips the live agent when it was given neither an API key nor `run_recovery_fn`. `cyclopsctl run` passes the key.

## Tests

`tests/test_loop_recovery.py`, `tests/test_phase_gate_recovery.py`
