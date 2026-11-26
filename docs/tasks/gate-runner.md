# Gate mechanical command runner

Runs a gate's `mechanical` shell command the same way orchestrator verification runs the full suite (`docs/archive/prd-math.md` gate evaluation step 2). The evaluation state machine that calls this runner is `docs/tasks/gate-evaluate.md`. Loop integration is still separate.

## Module

`src/cyclopsctl/phases/gate_runner.py` delegates to `verification.run_verification_command` (low priority, memory-capped job on Windows, hidden console).

| API | Role |
|-----|------|
| `run_gate_mechanical_command` | Run command from project root with gate env and bounded timeout |
| `build_gate_mechanical_env` | Sets `CYCLOPSCTL_GATE_ID`, `CYCLOPSCTL_PHASE`, `CYCLOPSCTL_SKIPPED_TASK_IDS` (comma-separated, may be empty) |
| `gate_log_path` | `.cyclopsctl/logs/gate-<id>-<n>.log` |
| `GateRunResult` / `GateMechanicalOutcome` | Classify result: `pass` (exit 0), `fail` (non-zero exit), `error` (timeout, launch failure, or interrupt) |

The `runner` keyword accepts a callable with the same signature as `run_verification_command` for tests.

## Outcomes

- **Pass:** exit code 0 — mechanical check succeeded.
- **Fail:** any other exit code — gate verdict failed. `evaluate_gate` applies the brake.
- **Error:** timeout, `launch_error`, or interrupt — not a verdict. `evaluate_gate` leaves the gate `pending` and returns process exit 2.

## Tests

`tests/test_gate_runner.py` — exit 0/2, timeout as error, env vars visible in command output, injected runner without network.