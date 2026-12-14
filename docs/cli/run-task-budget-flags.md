# Run and launch task budget flags

`cyclopsctl run` and `cyclopsctl launch` expose the distinct-task run budget on the CLI. Implementation lives in `src/cyclopsctl/cli.py`; targeted tests in `tests/test_cli_tasks_flag.py`, `tests/test_config.py` (`--no-maintenance`), and `tests/test_maintenance_loop.py` (banner `maintenance_runs`).

## `--tasks` and `--cycles`

| Flag | Role |
|------|------|
| `--tasks N` | Primary: number of **distinct tasks** to complete in this run (maps to `CyclopsctlConfig.cycles` and the loop budget in `docs/runtime/distinct-task-budget.md`). |
| `--cycles N` | Compatibility alias with the same meaning. |

If both are passed with **different** values, the CLI exits **2** before config load with a clear stderr message (`_resolve_cli_task_budget`).

TOML uses the same semantics: scalar `tasks = N` or `cycles = N` at the top level (not the `[tasks]` table). See `docs/setup/recovery-config.md`.

## `--no-recovery`

On **`run`**, `--no-recovery` sets `config.recovery.enabled = False` after `load_run_config` (`_apply_no_recovery`). The reopen-baseline fix and distinct-task budget stay active; only the recovery agent is disabled (`docs/setup/recovery-config.md`, `docs/archive/prd-run-recovery.md`).

On **`launch`**, the flag is appended to the assembled `run` argv when `run_launch` returns a non-empty argv, so non-interactive `launch --action run` and in-process dispatch forward it without changes to `launcher.py`.

## `--no-maintenance`

On **`run`**, `--no-maintenance` sets `config.maintenance.enabled = False` after `load_run_config` (`_apply_no_maintenance`). Verification waste cuts (`flake_retry`, unchanged-tree skip) and in-cycle regression prevention (`escalate_new_regressions`, `known_baseline_failures`) stay active; only between-cycle `run_maintenance` is disabled. Equivalent to `[maintenance] enabled = false` in TOML (`docs/setup/maintenance-config.md`).

On **`launch`**, the flag is forwarded on the assembled `run` argv the same way as `--no-recovery`.

## Post-run completion banner

After a successful non-dry run, stderr prints one line from `format_post_run_completion_message`:

- Normal stop (no remaining runnable tasks): `Completed N task(s) at <project-root>.`
- Partial stop (cycle/task budget reached with runnable tasks still pending): `PARTIAL: Completed N task(s) at <project-root> — R runnable task(s) remain (#id1, #id2, ...).` (caps displayed IDs at 10 with `+{extra} more`).
- Empty queue: `Task queue empty (...). Completed N task(s) in this run at <project-root>.`
- Optional ` Skipped M completed task(s).` when `--resume` skipped work.
- When `RunLoopResult.reopen_attempts` or `recovery_attempts` is non-zero: append ` (R reopen(s), A recovery attempt(s))` with both counts shown.
- When `maintenance_runs` is non-zero: append `, M maintenance run(s)` to that parenthetical (or ` (0 reopen(s), 0 recovery attempt(s), M maintenance run(s))` when only maintenance ran).

`N` uses `completed_tasks`, falling back to `completed_cycles` for older result shapes. The Rich **Run summary** table is unchanged (`print_run_summary` in `tui.py`).

## Related

- `docs/runtime/distinct-task-budget.md` — what the budget means inside `loop.py`
- `docs/setup/recovery-config.md` — `[recovery]` TOML and CLI opt-out
- `docs/setup/maintenance-config.md` — `[maintenance]` TOML and CLI opt-out
- `docs/cli/cli-entrypoint.md` — bare `cyclopsctl --cycles N` still normalizes to `launch`