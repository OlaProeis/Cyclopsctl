# Graceful interrupt (Ctrl+C)

`cyclopsctl run` handles SIGINT cooperatively so operators can stop a long run without corrupting the terminal or mutating handover files.

## Behavior

On Ctrl+C during `cyclopsctl run`:

1. **Desk integration (when active):** On the **first** stop request only, `request_stop()` calls `desk_run.write_result_once` with `outcome=stopped` and exit code **130** **before** `cancel_active_run`, session close, or callbacks. State comes from `set_desk_run_result_context` in `interrupt.py` (wired by CLI desk integration) and is kept current via `update_desk_run_result_context` / `get_desk_run_result_context` as `loop._after_task_turn` completes cycles, so early Ctrl+C writes report accurate `cycles_finished` and `task_id`. If `desk_dir` or `run_id` is unset, the write is skipped. A second Ctrl+C hard-exits without calling `request_stop` again; the first write must land before cleanup so a forced exit still leaves a result (`docs/archive/prd-pipeline-desk.md`). `write_result_once` is imported lazily inside `interrupt.py` to avoid a cycle with `desk_run`.
2. **`RunInterruptController`** sets `stop_requested` and runs registered cleanup callbacks.
3. The active **`CycleSession`** cancels the in-flight run (`cancel_active_run` → `run.cancel()`) and is then closed (agent disposed).
4. The runner's watchdog (`_wait_with_watchdog`, see `docs/runtime/run-budget.md`) observes `stop_requested` within one second and raises `AgentRunError(interrupted=True)`, which the retry path treats as non-retryable and converts to **`RunInterruptedError`**. Ctrl+C is therefore delivered promptly on Windows instead of after the bridge socket read returns.
5. **`run_cycles`** checks `stop_requested` at the start of every cycle, in the retry `except` branch, and before every retry sleep, and raises **`RunInterruptedError`** with `cycle_number`, `phase`, `agent_id`, and `run_id` when known. No new agent is ever spawned after a stop request.
6. **`managed_cycle_display`** marks the dashboard `interrupted`, stops Rich `Live` idempotently, and restores the terminal.
7. The CLI logs interrupt context and exits with code **130** (`INTERRUPT_EXIT_CODE`).

**Second Ctrl+C** (while the graceful path is still running): `RunInterruptController` hard-kills every managed SDK bridge process tree (`sdk_bridge.kill_active_bridges`) and calls `os._exit(130)`. Disable with `hard_exit_on_second_signal=False` (tests).

**Process-group isolation:** the bridge is spawned with `CREATE_NEW_PROCESS_GROUP` (Windows) / `start_new_session=True` (POSIX) via `sdk_bridge.bridge_spawn_kwargs`, so a console Ctrl+C reaches cyclopsctl first rather than racing node, and `killpg` / `taskkill /T` can reliably reap the whole tree including orphans.

Handover files and task queue state are not modified by the interrupt path itself; interruption is checked before verification and between phases where possible.

## Desk stop file (Windows integration)

When a run registers with the pipeline desk, `desk_run.start_stop_watcher` runs a daemon thread that polls `.cyclopsctl/desk/stop/<run-id>` about once per second. Creating that file (desk key **`x`**, or the desk supervisor on stop) asks the run to shut down the same way as Ctrl+C: the watcher calls the wired `interrupt_fn` or `threading.interrupt_main(SIGINT)` once, then exits. The watcher does not write results or kill processes.

The first cooperative interrupt still records **`outcome=stopped`** via `write_result_once` in `request_stop()` before cancel/cleanup (see step 1 above). A second Ctrl+C hard-exits without repeating that path.

## Console close (`CTRL_CLOSE_EVENT`, Windows)

When desk integration is active, `desk_run.install_console_close_handler` registers `SetConsoleCtrlHandler` for the phase run console:

| Event | Behavior |
|-------|----------|
| `CTRL_CLOSE_EVENT` (2) | If no result file exists yet, `write_result_once` with `outcome=stopped` and exit **130** (empty cycle/tag fields in the handler). Returns true so Windows considers the event handled. An existing result, including `completed`, is left unchanged. |
| `CTRL_C_EVENT` | Returns false so the normal SIGINT / `request_stop` path runs. |

Closing the phase window is therefore equivalent to a stop request for desk bookkeeping: the desk does not restart the run and does not advance the pipeline. Off Windows this handler is a no-op.

See `docs/tasks/desk-run.md` and `docs/runtime/pipeline-desk.md`.

## Modules

| Module | Role |
|--------|------|
| `interrupt.py` | `RunInterruptController` (signal count, hard exit on second SIGINT), `RunInterruptedError`, `INTERRUPT_EXIT_CODE`, `set_desk_run_result_context` / `update_desk_run_result_context` / `get_desk_run_result_context` and early `stopped` via `desk_run.write_result_once` |
| `desk_run.py` | `write_result_once` for the first-stop `stopped` result; stop-file watcher; `CTRL_CLOSE_EVENT` handler (`docs/tasks/desk-run.md`) |
| `runner.py` | Watchdog `stop_requested` poll, `AgentRunError.interrupted`, `cancel_run` |
| `session.py` | `cancel_active_run`, tracks the in-flight `Run` |
| `sdk_bridge.py` | `bridge_spawn_kwargs`, `_killpg_tree`, `kill_active_bridges` |
| `loop.py` | Interrupt checkpoints in `run_cycles` and the retry path; tracks active session |
| `cli.py` | Registers/restores SIGINT handler around bridge + display + loop |
| `tui.py` | `RunDashboardState.mark_interrupted()`, Rich `Live.stop()` on interrupt |
| `errors.py` | Maps `RunInterruptedError` to exit code 130 |
| `logging.py` | `CycleLogger.log_interrupt()` structured event |

## Signal handler contract

The SIGINT handler only requests shutdown (`stop_requested`) and invokes lightweight cleanup callbacks. The main loop performs authoritative checks and raises `RunInterruptedError` so cleanup stays predictable in normal Python control flow.

## Tests

`tests/test_interrupt.py` covers session cleanup, handover preservation, no follow-on cycles, CLI exit code 130, and Rich Live teardown. `tests/test_interrupt_hardening.py` covers cancel-before-close, second-SIGINT hard exit, process-group spawn kwargs, the retry path refusing to spawn a fresh agent after a stop request, and desk `stopped` written before session cancel on the first SIGINT only. `tests/test_tui.py` verifies interrupted dashboard state.
