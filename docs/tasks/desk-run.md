# Desk run registration (run side)

When a Windows interactive `run` / `launch` opts into desk integration (`docs/archive/prd-pipeline-desk.md`), the orchestrator process registers under `.cyclopsctl/desk/runs/` and writes a terminal result under `results/`. `desk_run.py` implements eligibility, run id, the run lock, one-shot registration, outcome mapping for `cli._run_command`, write-once results, the stop-file watcher, the Windows console-close handler, and optional desk auto-start (`ensure_desk_running`). It does not import `cursor_sdk`, `loop`, `runner`, `session`, or `sdk_bridge` at module level (desk-local exit/interrupt mapping instead of `errors` / `interrupt`). Regression: `docs/testing/desk-import-boundary-tests.md`.

## Layout

```text
.cyclopsctl/desk/desk.lock   # desk process liveness (via tasks.lock on anchor desk_dir/desk)
.cyclopsctl/desk/runs/
  <run-id>.lock    # exclusive for the process lifetime (via tasks.lock)
  <run-id>.json    # registration, written once
.cyclopsctl/desk/results/
  <run-id>.json    # terminal outcome, written once (first writer wins)
.cyclopsctl/desk/stop/
  <run-id>         # presence asks the run to interrupt (polled by the watcher)
```

## Integration switch

`is_desk_integration_on(config, dry_run)` returns `True` only when **all** of the following hold:

| Condition | Notes |
|-----------|--------|
| `sys.platform == "win32"` | Non-Windows always off |
| `not dry_run` | Dry-run never registers |
| `CYCLOPSCTL_NO_DESK != "1"` | Opt-out for CI and pytest |
| `config.desk.auto_start` | `[desk]` in `docs/setup/desk-config.md` |
| stdin and stdout are TTY | Interactive console |

When `CYCLOPSCTL_DESK_RUN_ID` is set (desk-spawned child), the TTY requirement is skipped so a non-interactive child can register. Platform and `dry_run` are **not** overridden by that env var.

## Module API

`src/cyclopsctl/desk_run.py`:

| API | Purpose |
|-----|---------|
| `ENV_NO_DESK` / `ENV_DESK_RUN_ID` | Environment key names |
| `generate_run_id()` | `uuid.uuid4().hex` (32-char hex) |
| `run_lock_anchor` / `registration_path` | Paths under `desk_dir/runs/` |
| `result_path(desk_dir, run_id)` | `desk_dir/results/<run-id>.json` |
| `take_run_lock(desk_dir, run_id)` | Context manager; `task_store_lock` on `runs/<run-id>` → sidecar `runs/<run-id>.lock` |
| `write_registration(...)` | Atomic JSON via `state.write_atomic` (accepts optional `run_start_porcelain`, serialized only when non-empty) |
| `ResultOutcome` | `completed`, `needs_operator`, `stopped`, `failed`, `host_pressure` |
| `RunOutcomeReport` | Stdlib-only mutable report passed from `cli._dispatch_loaded_run` into `_execute_loaded_run` and `run_with_result` so returned exit codes still carry `exception`, `cycles_finished`, `task_id`, `reason`, and `internal_error_bundle` |
| `write_result_once(...)` | `O_CREAT|O_EXCL` write; returns `False` if the file already exists |
| `map_run_command_result(exit_code, exception)` | Maps `_run_command` exits to `(outcome, error_type, reason)` |
| `run_with_result(desk_dir, run_id, fn, **kwargs)` | Runs `fn`, reads `outcome_report` when `fn` returns an exit code, deduplicates any already-written crash bundle, writes result once; no write when `desk_dir` or `run_id` is `None` |
| `stop_request_path(desk_dir, run_id)` | `desk_dir/stop/<run-id>` |
| `start_stop_watcher(desk_dir, run_id, interrupt_fn=None)` | Daemon thread; polls the stop file every 1s; one interrupt, then the thread exits |
| `install_console_close_handler(desk_dir, run_id)` | Windows `SetConsoleCtrlHandler`; `CTRL_CLOSE_EVENT` writes `stopped` once. No-op off Windows |
| `ensure_desk_running(project_root, desk_dir, popen=None)` | Windows-only: probe desk liveness, spawn minimized `python -m cyclopsctl.desk` when idle |

Desk child lifecycle: `tasks/desk-process.md` (`desk.py`).

## Desk spawn (`ensure_desk_running`)

Used before a run registers (CLI wiring is a later task) and from the bare `cyclopsctl` entry path when the desk should start in the background (`docs/archive/prd-pipeline-desk.md`).

| Behavior | Detail |
|----------|--------|
| Platform | No-op when `sys.platform != "win32"` |
| Liveness | `try_lock(desk_dir / "desk")` → sidecar `.cyclopsctl/desk/desk.lock`. **Acquire means the desk is not running** (same semantics as `tasks.lock` for run anchors). The lock is released immediately before spawn; the desk child holds it for its lifetime. |
| Command | `[sys.executable, "-m", "cyclopsctl.desk", "--project-root", <root>]` with `cwd=project_root` |
| Console | `CREATE_NEW_CONSOLE \| CREATE_NEW_PROCESS_GROUP` plus `STARTUPINFO` with `STARTF_USESHOWWINDOW` and `SW_SHOWMINNOACTIVE` so the window is minimized and does not steal focus |
| Wait | Fire-and-forget; no `wait()` on the child |
| Errors | `OSError` from spawn is logged at warning and does not propagate |
| Tests | Injectable `popen` callable |

`_run_command` wiring is `docs/tasks/desk-run-cli.md`. Bare `cyclopsctl` entry (desk with no run) is `docs/cli/desk-bare-entry.md`.

## Registration JSON

Fields match the PRD sample (`docs/archive/prd-pipeline-desk.md`): `run_id`, `pid` (`os.getpid()`), `argv`, `cwd`, `project_root`, `tag`, `cycles_requested`, `done_at_start`, `state_file` (`null` when `--no-state`), `started_at` (UTC ISO-8601 with `Z` suffix), and optional `run_start_porcelain` (omitted when empty; consumed by `failure_recovery.recover_failed_run` so Desk restarts never revert operator edits that predated the run).

## Result JSON

Written once to `desk_dir/results/<run-id>.json` (`docs/archive/prd-pipeline-desk.md`): `run_id`, `outcome`, `exit_code`, `cycles_finished`, `cycles_requested`, `tag`, `task_id` (`null` when unset), `error_type`, `reason`. Failure class, fingerprint, `RunOutcomeReport` propagation, and the internal-error bundle filename are `docs/tasks/desk-result-failure.md`.

### Outcome mapping (`map_run_command_result`)

| Condition | Outcome |
|-----------|---------|
| Exit code `0` | `completed` |
| Exit codes `3`, `4`, `5`, or `6` | `needs_operator` (`reason` = `str(exception)`) |
| `RunInterruptedError` or exit `130` | `stopped` |
| `getattr(exc, "is_host_pressure", False)` | `host_pressure` |
| Other non-zero exit or exception | `failed` (`error_type` = exception class name) |

`run_with_result` pops `cycles_finished`, `cycles_requested`, `tag`, `task_id`, and optional `outcome_report` from `**kwargs` before calling `fn`; remaining kwargs are passed through to `fn`. When `fn` returns an exit code rather than raising, `run_with_result` overlays non-empty `outcome_report` fields (`exception`, `cycles_finished`, `task_id`, `reason`, `internal_error_bundle`) before writing the result. CLI wiring: `docs/tasks/desk-run-cli.md`.

### Stop-file watcher

`start_stop_watcher` starts a daemon thread named `cyclopsctl-desk-stop-<run-id>`. Each second it checks `desk_dir/stop/<run-id>`. When the file exists it calls `interrupt_fn` if one was passed, otherwise `_thread.interrupt_main(signal.SIGINT)`, then the thread returns. It does not write a result and does not kill processes. Callers wire `interrupt_fn` to the run's stop path (for example `interrupt.request_stop`).

### Console close (Windows)

`install_console_close_handler` is a no-op when `sys.platform != "win32"`. On Windows, ctypes code registers a `SetConsoleCtrlHandler` callback and keeps the `WINFUNCTYPE` object alive. `CTRL_CLOSE_EVENT` (2) calls `write_result_once` with `outcome=stopped` and exit code **130** (cycles, tag, and task id are empty because the handler only has `desk_dir` and `run_id`) and returns true. An existing result file, including `completed`, is left unchanged. `CTRL_C_EVENT` does not write a result and returns false so the normal interrupt handler still runs. The handler does not kill processes.

### Early `stopped` on first interrupt

When desk integration is active, `interrupt.request_stop` writes `results/<run-id>.json` with `outcome=stopped` and exit code **130** before any agent cancel or cleanup (`docs/runtime/graceful-interrupt.md`). Paths and run metadata are registered with `set_desk_run_result_context` and updated as cycles complete via `update_desk_run_result_context` in `interrupt.py` (wired from `cli.py` and `loop.py`). The write is skipped when `desk_dir` or `run_id` is unset. `write_result_once` ensures at most one file; a second stop path does not call `request_stop` again when the handler hard-exits.

## Test isolation

`tests/conftest.py` sets `CYCLOPSCTL_NO_DESK=1` in a session-scoped autouse fixture so the existing suite never touches desk registration. `tests/test_desk_run.py` asserts that fixture is session-scoped and autouse via the pytest fixture manager.

## Tests (`tests/test_desk_run.py`)

| Area | Coverage |
|------|----------|
| `is_desk_integration_on` | Each opt-out alone (non-Windows, `dry_run`, `CYCLOPSCTL_NO_DESK`, `desk.auto_start`, non-TTY); all conditions met on mocked Windows; `CYCLOPSCTL_DESK_RUN_ID` skips TTY only (not platform or `dry_run`) |
| Run lock | `take_run_lock` held in-process; subprocess `try_lock` on the same anchor fails until the context exits (real temp dir, real file locks) |
| Registration | `write_registration` JSON fields; `cli._desk_done_at_start` counts `done` on the run tag; `_open_desk_integration` writes `done_at_start` from the store when integration is on, and returns `None` with no desk dir when off |
| Results / outcomes | `write_result_once` first write (`True`) and idempotent second write (`False`, JSON unchanged); completed-then-`stopped` lingering window; `map_run_command_result` for exit `0`, `3`, `5`, `130` / `RunInterruptedError`, `is_host_pressure`, and `ConfigError`; `run_with_result` for success, interrupt, config failure, and `desk_dir` / `run_id` unset (no `results/` file) |
| Watcher / console | `start_stop_watcher`: stop file for this `run_id` sets an injected `threading.Event` within 2s; no stop file leaves the event unset over ~1s; a stop file for another `run_id` does not signal the watcher. `install_console_close_handler` (Windows `skipif`): mocked `ctypes.windll.kernel32.SetConsoleCtrlHandler` captures the callback; `CTRL_CLOSE_EVENT` (2) invokes `write_result_once` with `stopped`; existing `completed` result bytes unchanged (write-once); `CTRL_C_EVENT` (0) does not call `write_result_once`. Assertions use `Event.wait`, not sleep in the assert path. |
| `ensure_desk_running` | Injectable `popen`, held `desk.lock` skip, spawn flags, off-Windows no-op |

CLI `_run_command` ordering and skip paths: `tests/test_cli.py`.