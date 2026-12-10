# Recovery lifecycle logging in the run loop

During a Rich Live run, recovery must not print directly to stderr mid-dashboard. Loop-owned recovery also needs visible start/finish lines in the activity stream and durable diagnosis on the exception that ultimately halts the run.

## `run_recovery` and `print_on_halt`

`run_recovery(..., print_on_halt=True)` is the default. When the agent returns `halt`, cyclopsctl prints `cyclopsctl recovery halted: <diagnosis>` to stderr so standalone or test callers see the outcome without reading `recovery.jsonl`.

The loop passes `print_on_halt=False` so that message does not corrupt Live output.

## `_invoke_run_recovery`

`loop._invoke_run_recovery` is the main hook from `_offer_exception_recovery` (recoverable exits 1, 2, and 5). It:

1. Emits `CycleLogger.log_warning` **Starting recovery agent** (`kind`, `exit_code`, `incident_key`) before calling `run_recovery`.
2. Calls `run_recovery` with `print_on_halt=False`.
3. Emits **Recovery finished** with `action` and `diagnosis` after a successful return.
4. When `action` is `halt` or `capped` and the loop passed the original exception as `exc`, sets `exc.recovery_action` and `exc.recovery_diagnosis` via `setattr` before returning `False` (the caller re-raises `exc`).

Recovery agent failures (other than `RunInterruptedError`) still log a warning and return `False` without attaching metadata.

Mechanical gate pre-brake recovery (`_run_gate_mechanical_pre_brake_recovery`) calls `run_recovery` on its own path; it does not use `_invoke_run_recovery` or the exception attributes above.

## Tests

`tests/test_recovery.py` — `print_on_halt=False` leaves stderr empty on `halt`.

`tests/test_loop_recovery.py` — start/finish warnings on `_invoke_run_recovery`, `recovery_*` attributes on `halt`/`capped`, and integration re-raise on `AgentRunError`.

See also `docs/tasks/recovery-loop-wiring.md` and `docs/runtime/structured-logging.md`.