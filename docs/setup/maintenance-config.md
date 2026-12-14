# Run-health maintenance TOML configuration

Optional `[maintenance]` settings in `cyclopsctl.toml` configure bounded between-cycle maintenance from `docs/archive/prd-verification-health.md`. `MaintenanceConfig` is parsed at config time; `RunHealthMonitor` reads these thresholds (`docs/runtime/run-health-monitor.md`). Disable at runtime with `[maintenance] enabled = false` or CLI `--no-maintenance` on `run` / `launch` (`docs/cli/run-task-budget-flags.md`); that opt-out does not turn off verification waste cuts or in-cycle regression prevention.

## Configuration

`cyclopsctl.toml.example` documents the commented `[maintenance]` table and the `[verification]` keys `flake_retry` and `escalate_new_regressions` (parsed in `verification.py`; see `docs/runtime/verification-failure-signatures.md`).

| Key | Default | Validation |
|-----|---------|------------|
| `enabled` | `true` | Strict TOML boolean (not `1` / `"true"` strings) |
| `max_runs_per_invocation` | `2` | Integer `1`–`10` |
| `cooldown_tasks` | `5` | Integer `0`–`50` |
| `persistent_red_threshold` | `2` | Integer `2`–`10` |
| `slowdown_ratio` | `2.0` | Finite float `1.25`–`10.0` (bools rejected) |
| `slowdown_min_delta_seconds` | `120` | Integer `>= 0` |
| `slowdown_consecutive` | `2` | Integer `2`–`10` |
| `chronic_flake_count` | `3` | Integer `2`–`4` |
| `model` | `""` | String when set (blank allowed; runtime preset wiring is later) |
| `timeout_seconds` | `900` | Integer `>= 30` |

`parse_maintenance_config()` in `config.py` reads the `[maintenance]` section from merged file config. A missing section returns `MaintenanceConfig()` defaults. Unknown keys or a non-table `[maintenance]` raise `ConfigError`.

`MaintenanceConfig` is attached to `CyclopsctlConfig.maintenance` when `build_run_config` / `load_run_config` run.

## Wiring

| Consumer | Status |
|----------|--------|
| `parse_maintenance_config` / `MaintenanceConfig` on `CyclopsctlConfig` | Implemented in `config.py` |
| `RunHealthMonitor` (`maintenance.py`) | Implemented — `docs/runtime/run-health-monitor.md` |
| `run_maintenance`, loop between-cycle hook | Implemented — `docs/runtime/maintenance-loop-wiring.md` |
| CLI `--no-maintenance` on `run` / `launch` | Implemented — `docs/cli/run-task-budget-flags.md` |

## Tests

`tests/test_config.py` — default `MaintenanceConfig`, valid overrides, unknown keys, strict `enabled`, bounds on numeric fields, non-finite `slowdown_ratio`, `build_run_config` defaults when the section is omitted, and `--no-maintenance` on `run` / `launch`. `tests/test_maintenance_loop.py` — post-run banner `maintenance_runs` suffix.