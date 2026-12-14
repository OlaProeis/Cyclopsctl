# Maintenance prompt and mechanical test-integrity gate

Template and post-agent gate in `maintenance.py` for bounded run-health maintenance (`docs/archive/prd-verification-health.md`). `run_maintenance` calls this gate (`docs/runtime/maintenance-runner.md`). Loop wiring is still a later task.

## Agent prompt (`templates/maintenance-prompt.md`)

`render_maintenance_prompt(packet)` substitutes `{{ maintenance_json }}` with pretty-printed JSON from `build_maintenance_prompt_payload`:

| Field | Role |
|-------|------|
| `anomaly_kind`, `trigger_key`, `summary`, `evidence` | From `HealthAnomaly` |
| `verification_command` | Orchestrator suite command |
| `before_metrics` | `total`, `passed`, `failed`, `skipped`, `filtered_out`, `failed_tests` |
| `pre_existing_dirty_paths` | Capped list of paths dirty before maintenance |
| `log_tail` | Last 150 lines of the latest verification log |

Prompt rules allow fixing tests, bugs, leaks, and flakes; forbid skip/ignore cheats, discovery narrowing, `.cyclopsctl/`, `.env`, handovers, and `cyclopsctl.toml`. Reply schema: `action` (`fixed` \| `no_safe_fix`) and `diagnosis` (1–500 chars).

## `evaluate_maintenance_gate`

After the maintenance agent:

1. **`no_safe_fix`** — restore `MaintenanceSnapshot`, status `no_safe_fix` (no re-verify).
2. **Path checks** — `diff_maintenance_changes`; reject `forbidden_path_modified` (forbidden roots, secrets, handovers, `cyclopsctl.toml`); `no_changes` when the diff is empty; `test_weakening_detected` via `detect_test_weakening_in_diff` on the tree diff.
3. **Re-verify** — once through `run_verification_command`, log `.cyclopsctl/logs/maintenance-verify-<n>.log`, parse `after_metrics`.
4. **Integrity** — `test_count_decreased`, `skipped_tests_increased` (includes `filtered_out`), and for `verify_slowdown` with unknown `before_metrics.runner`, `unverifiable_test_integrity` (no deleted test files, no test-definition line decrease).
5. **Improvement** — `anomaly_not_improved` unless the anomaly kind is satisfied (`persistent_red_suite` passes or strictly fewer failures with no new IDs; `verify_slowdown` passes and clears timeout or ≥20% faster; `chronic_flake` passes).
6. **Pass** — keep edits; optional `chore(cyclopsctl): …` commit with `Cyclopsctl-Maintenance:` trailer when `commit_per_task` is on, git author is configured, and `changed_paths` do not overlap `pre_existing_dirty_paths`.

On rejection, restore the snapshot. `RunInterruptedError` from verification propagates without restore.

Injectable `verify_runner` matches `run_verification_command` for tests.

## Tests

`tests/test_maintenance.py` — every rejection reason, pass paths for all three anomaly kinds, prompt rendering, and `no_safe_fix` restore behavior.

## Related

- Metrics and weakening detector: `docs/runtime/maintenance-metrics.md`
- Snapshot rollback: `docs/runtime/maintenance-snapshot.md`
- Anomaly triggers: `docs/runtime/run-health-monitor.md`