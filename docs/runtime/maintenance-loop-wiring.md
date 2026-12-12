# Between-cycle run-health maintenance in the run loop

`_run_cycle_loop` in `loop.py` feeds orchestrator verification into `RunHealthMonitor` and may invoke `run_maintenance` between local task cycles. It does not consume the `--tasks` budget or change `result.completed_tasks`. See `docs/runtime/run-health-monitor.md`, `docs/runtime/maintenance-runner.md`, and `docs/setup/maintenance-config.md`.

## Telemetry per cycle

`_run_orchestrator_verification` optionally fills `_OrchestratorVerificationCapture` (suite run count, initial duration, flake recovery, final `VerificationResult`). After update and commit bookkeeping, `_run_single_cycle` builds a `CycleVerificationSample` on `CycleOutcome.health_sample`, including `commit_skipped_red` when verification stayed red and no task commit ran.

Samples are **not** recorded for dry-run turns, cloud cycles, iteration attempt cycles (`verification_result == "skipped"`), or reopened tasks.

## Monitor and maintenance hook

At loop start: `health_monitor = RunHealthMonitor(config.maintenance)`.

After each normal local cycle completes its task turn, `_maybe_run_between_cycle_maintenance`:

1. Calls `monitor.record(health_sample)` when `health_sample` is present.
2. When an anomaly fires and `_maintenance_should_invoke` is true (`[maintenance] enabled`, not dry-run, and `api_key` present or `run_maintenance_fn` injected), logs a warning, persists `phase="maintenance"` on `RunStateTracker`, optionally opens the Rich maintenance dashboard, and calls `run_maintenance` (or the injectable runner).
3. Calls `monitor.mark_attempted(trigger_key, resolved=(status == "applied"))`, increments `RunLoopResult.maintenance_runs`, refreshes `verification_baseline["prior_red_signature"]` and `known_baseline_failures` when status is `applied`, and logs the outcome.

`RunInterruptedError` from maintenance propagates without suppressing the trigger.

## Tests and injection

- `run_cycles(..., run_maintenance_fn=...)` mirrors `run_recovery_fn` for API-key-free tests.
- `tests/test_maintenance_loop.py` — persistent red across two cycles triggers one maintenance run without extra task-budget charge; steady slow green suites do not trigger maintenance.