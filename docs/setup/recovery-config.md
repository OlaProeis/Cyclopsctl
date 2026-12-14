# Run recovery TOML configuration

Optional `[recovery]` settings in `cyclopsctl.toml` configure the bounded diagnostic/repair agent described in `docs/archive/prd-run-recovery.md`. This task only loads and validates the table at config time; loop hooks and `cyclopsctl recovery` land in later tasks.

## Configuration

`cyclopsctl.toml.example` documents the `[recovery]` table (commented keys, same style as `[verification]` and `[memory]`):

| Key | Default | Validation |
|-----|---------|------------|
| `enabled` | `true` | Strict TOML boolean (not `1` / `"true"` strings) |
| `loop_threshold` | `3` | Integer `1`–`10` |
| `max_attempts_per_incident` | `2` | Integer `1`–`5` |
| `max_attempts_per_run` | `6` | Integer `1`–`20` |
| `max_total_attempts_factor` | `4` | Integer `2`–`20` |
| `model` | `""` | String when set (blank allowed; runtime preset wiring is later) |
| `timeout_seconds` | `900` | Integer `>= 30` |

`parse_recovery_config()` in `config.py` reads the `[recovery]` section from merged file config. A missing section returns `RecoveryConfig()` defaults. Unknown keys or a non-table `[recovery]` raise `ConfigError`.

`RecoveryConfig` is attached to `CyclopsctlConfig.recovery` when `build_run_config` / `load_run_config` run.

## Tasks budget alias (`tasks` vs `cycles`)

At the top level of `cyclopsctl.toml`, scalar `tasks = N` is an alias for `cycles = N` (implemented in `_resolve_tasks_cycles_file_alias` during `_merge_run_section`). The alias applies only when `tasks` is an integer, not when `tasks` is the `[tasks]` backend table — TOML cannot hold both a scalar and a table under `tasks`, so repos with `[tasks]` keep using `cycles` for the run budget.

If both `tasks` and `cycles` are set to different integers, config load raises `ConfigError`. On the CLI, `--tasks` and `--cycles` follow the same rule (exit 2 when both are set and differ). `--no-recovery` on `run` and `launch` disables the recovery agent at run start — see `docs/cli/run-task-budget-flags.md`.

`max_total_attempts_factor` is enforced in `_run_cycle_loop`: total loop attempts are capped at `max(cycles * max_total_attempts_factor, cycles + 20)` with exit **2** when exceeded (`docs/runtime/distinct-task-budget.md`).

## Wiring

| Consumer | Status |
|----------|--------|
| `parse_recovery_config` / `RecoveryConfig` on `CyclopsctlConfig` | Implemented in `config.py` |
| `LoopGuard`, `RecoveryResult`, `recovery.jsonl` | Implemented in `recovery.py` — see `docs/tasks/recovery-loop-guard.md` |
| `run_recovery`, recovery agent, loop hooks in `loop.py` | Implemented — see `docs/tasks/recovery-loop-wiring.md` |
| CLI `--tasks` / `--cycles` / `--no-recovery` on `run` and `launch` | Implemented in `cli.py` — see `docs/cli/run-task-budget-flags.md` |

## Tests

`tests/test_config.py` — default `RecoveryConfig`, valid overrides, unknown keys, strict `enabled`, bounds on every numeric field, TOML `tasks` / `cycles` equivalence and conflict.