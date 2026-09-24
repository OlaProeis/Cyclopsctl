# Graceful interrupt (Ctrl+C)

`cyclopsctl run` handles SIGINT cooperatively so operators can stop a long run without corrupting the terminal or mutating handover files.

## Behavior

On Ctrl+C during `cyclopsctl run`:

1. **`RunInterruptController`** sets `stop_requested` and runs registered cleanup callbacks.
2. The active **`CycleSession`** cancels the in-flight run (`cancel_active_run` → `run.cancel()`) and is then closed (agent disposed).
3. The runner's watchdog (`_wait_with_watchdog`, see `docs/runtime/run-budget.md`) observes `stop_requested` within one second and raises `AgentRunError(interrupted=True)`, which the retry path treats as non-retryable and converts to **`RunInterruptedError`**. Ctrl+C is therefore delivered promptly on Windows instead of after the bridge socket read returns.
4. **`run_cycles`** checks `stop_requested` at the start of every cycle, in the retry `except` branch, and before every retry sleep, and raises **`RunInterruptedError`** with `cycle_number`, `phase`, `agent_id`, and `run_id` when known. No new agent is ever spawned after a stop request.
5. **`managed_cycle_display`** marks the dashboard `interrupted`, stops Rich `Live` idempotently, and restores the terminal.
6. The CLI logs interrupt context and exits with code **130** (`INTERRUPT_EXIT_CODE`).

**Second Ctrl+C** (while the graceful path is still running): `RunInterruptController` hard-kills every managed SDK bridge process tree (`sdk_bridge.kill_active_bridges`) and calls `os._exit(130)`. Disable with `hard_exit_on_second_signal=False` (tests).

**Process-group isolation:** the bridge is spawned with `CREATE_NEW_PROCESS_GROUP` (Windows) / `start_new_session=True` (POSIX) via `sdk_bridge.bridge_spawn_kwargs`, so a console Ctrl+C reaches cyclopsctl first rather than racing node, and `killpg` / `taskkill /T` can reliably reap the whole tree including orphans.

Handover files and task queue state are not modified by the interrupt path itself; interruption is checked before verification and between phases where possible.

## Modules

| Module | Role |
|--------|------|
| `interrupt.py` | `RunInterruptController` (signal count, hard exit on second SIGINT), `RunInterruptedError`, `INTERRUPT_EXIT_CODE` |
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

`tests/test_interrupt.py` covers session cleanup, handover preservation, no follow-on cycles, CLI exit code 130, and Rich Live teardown. `tests/test_interrupt_hardening.py` covers cancel-before-close, second-SIGINT hard exit, process-group spawn kwargs, and the retry path refusing to spawn a fresh agent after a stop request. `tests/test_tui.py` verifies interrupted dashboard state.
