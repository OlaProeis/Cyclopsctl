# Run-health monitor (pure anomaly state machine)

`RunHealthMonitor` in `maintenance.py` detects multi-cycle verification anomalies using samples from the orchestrator suite. It has no I/O, git, or agent calls. `_run_cycle_loop` calls `record` after each eligible local cycle and `mark_attempted` after `run_maintenance` (`docs/runtime/maintenance-loop-wiring.md`). Thresholds come from `[maintenance]` via `MaintenanceConfig` (`docs/setup/maintenance-config.md`).

## Types

### `CycleVerificationSample`

Frozen per-cycle input (built by `loop.py` when wired):

| Field | Role |
|-------|------|
| `cycle_number`, `task_id` | Identity for evidence |
| `passed`, `timed_out` | Outcome |
| `initial_duration_seconds`, `suite_runs` | Slowdown and timeout rules |
| `flake_recovered` | Chronic flake rule |
| `commit_skipped_red` | Persistent red when tasks skip commit on red suites |
| `metrics` | `VerificationMetrics` (`docs/runtime/maintenance-metrics.md`) |
| `log_path` | Optional path surfaced in slowdown evidence |

### `HealthAnomaly`

Frozen trigger payload: `kind` (`persistent_red_suite` | `verify_slowdown` | `chronic_flake`), `trigger_key`, `summary`, and `evidence` (durations, baseline median, overlapping failures, log paths).

## `RunHealthMonitor`

Constructed with `MaintenanceConfig`. Mutable state: rolling `CycleVerificationSample` history, `runs_used`, `cycles_since_last_run`, and `suppressed_keys`.

### `record(sample) -> HealthAnomaly | None`

1. Always appends the sample and increments `cycles_since_last_run`.
2. Returns `None` when maintenance is disabled, `runs_used >= max_runs_per_invocation`, or (after a prior maintenance attempt) `cycles_since_last_run < cooldown_tasks`.
3. Otherwise evaluates triggers in priority order, skipping keys in `suppressed_keys`:
   - **`persistent_red_suite`** — Last `persistent_red_threshold` cycles all failed; overlapping `metrics.failed_tests`, identical non-empty `failure_signature`, or all `commit_skipped_red`. Key: `persistent_red:<shared_sig>` (signature prefix or overlapping test id).
   - **`verify_slowdown`** — Last `slowdown_consecutive` cycles all timed out; or at least three earlier non-timed-out samples form a baseline median and each of the last `slowdown_consecutive` durations is `>= baseline_median * slowdown_ratio` and at least `slowdown_min_delta_seconds` above baseline. Steady slow baselines (ratio ~1×) do not fire.
   - **`chronic_flake`** — At least `chronic_flake_count` of the last four samples have `flake_recovered=True` (requires four samples).

### `mark_attempted(trigger_key, *, resolved: bool)`

Increments `runs_used`, resets `cycles_since_last_run` to zero, and adds `trigger_key` to `suppressed_keys` when `not resolved` so the same condition is not retried in one invocation.

## Tests

`tests/test_maintenance.py` — steady slow suites, relative slowdown and consecutive timeouts, overlapping persistent red, unrelated failures, chronic flake, cooldown, `max_runs_per_invocation`, suppression, and `enabled=false`.

## Related

- Product design: `docs/archive/prd-verification-health.md` (Part 3)
- Metrics parsing: `docs/runtime/maintenance-metrics.md`