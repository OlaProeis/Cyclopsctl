# Desk integration in `cyclopsctl run`

`cli._run_command` is the only registration point for a pipeline-desk run. `launch` reaches it in-process or through the new-console child, so `launch` itself does not register. Bare `cyclopsctl` (opening the desk with no run) is separate.

Primitives live in `desk_run.py` (`docs/tasks/desk-run.md`). This page is the CLI wiring only.

## When it runs

After `load_run_config` succeeds, `_dispatch_loaded_run` calls `_open_desk_integration`. `is_desk_integration_on(config, config.dry_run)` decides. When it returns false, the command clears any leftover interrupt desk context and calls `_execute_loaded_run` directly: no directories, no lock, no registration, no desk process, no `run_with_result`.

A `ConfigError` during load happens before this step, so a run that never loads config writes no desk files.

## When integration is on

Order inside `_open_desk_integration`:

1. Run id: `CYCLOPSCTL_DESK_RUN_ID` when set (desk-spawned child), otherwise `generate_run_id()`.
2. `desk_dir` is `<project-root>/.cyclopsctl/desk`. Create `runs/`, `results/`, and `stop/`.
3. `done_at_start`: count of tasks with status `done` on the resolved tag. **0** when `--no-state` is set, `config.state_file` is unset, native `tasks.json` is missing, or the store cannot be read.
4. `take_run_lock(desk_dir, run_id)` for the rest of the process. On any exception, log a warning and continue with integration off (lock released if it was entered).
5. `write_registration` with argv from `sys.argv` starting at the `run` token, `os.getcwd()`, project root, tag (empty string when unset), `config.cycles`, `done_at_start`, `state_file` (`null` when `--no-state` or state is disabled), and `run_start_porcelain` (captured from git at startup; omitted from JSON when empty so `failure_recovery.recover_failed_run` can protect pre-existing dirty files on Desk restarts). A write failure logs a warning, releases the lock, and continues with integration off.
6. `ensure_desk_running(project_root, desk_dir)`.
7. `start_stop_watcher` and `install_console_close_handler`.
8. `set_desk_run_result_context` so `interrupt.request_stop` can write `stopped` before cleanup (`docs/runtime/graceful-interrupt.md`).

`_DeskIntegration.close()` runs in a `finally`: `clear_desk_run_result_context`, then the lock's `__exit__`.

## Result wrapper

When integration stays on, `_dispatch_loaded_run` creates a `RunOutcomeReport` and passes it into both `_execute_loaded_run(..., outcome_report=report)` and `run_with_result(desk_dir, run_id, ..., outcome_report=report)`. Every CLI exit path (`EnvLoadError`, `PreflightError`, `PhasesDefinitionError`, `TaskSelectionError`, `require_clean_start`, `RunInterruptedError`, `SdkBridgeError`, `AgentRunError`, `KNOWN_RUN_ERRORS`, `_exit_orchestrator_internal`, phase/cloud exits, and normal completion) populates `exception`, `reason`, `task_id`, `cycles_finished`, and `internal_error_bundle` on that report so `run_with_result` writes accurate failure metadata and reuses any already-written crash bundle. Keyword defaults passed in are `cycles_finished=0`, `cycles_requested=config.cycles`, `tag`, and `task_id=config.pinned_task_id`. Exit-code mapping is `map_run_command_result` in `desk_run.py`.

When integration is off, `_execute_loaded_run` is called directly so exceptions still propagate as they did before desk wiring.

## Tests

`tests/conftest.py` sets `CYCLOPSCTL_NO_DESK=1` for the suite. `tests/test_cli.py` mocks `is_desk_integration_on` and the desk helpers: call order when integration is on, full skip when it is off, and a lock failure that still runs the command without spawning the desk.
