# Gate evaluation and failure brake

Evaluates a pending gate once its phase is settled (`docs/archive/prd-math.md` gate evaluation). The phased run loop calls this from `_evaluate_settled_pending_gate` when the current phase is settled.

## Module

`src/cyclopsctl/phases/evaluate.py`

| API | Role |
|-----|------|
| `evaluate_gate` | Run the evaluation steps for one phase's gate |
| `apply_failure_brake` | Set every `pending` task in later phases to `deferred` |
| `GateEvaluation` | `outcome` (`passed`, `failed`, `waiting`, `error`, `unchanged`), `process_exit`, deferred ids, optional `GateRunResult` |

`evaluate_gate` mutates `PhaseTagState` and, on a mechanical failure, the task list. With `persist=True` (default) it writes `tasks.json` and `phase-state.json`. The failure path holds the tasks-store lock and writes tasks first, then phase-state, so a crash before the gate is marked `failed` can be retried. Passed and failed gates return `unchanged` and do not run the command again.

## Steps

1. **Protected files.** `check_gate_protected_files`. A violation sets `waiting` / `waitingFor: protected` and skips the mechanical command (`process_exit` 3).
2. **Mechanical command.** `run_gate_mechanical_command` with the phase's skipped task ids. Exit 0 continues. Any other exit runs optional **pre-brake recovery** (`pre_brake_recovery` callback; wired from the run loop when `[recovery]` is enabled). `resolved` / `widen_paths` re-run the command once; a pass continues evaluation. Otherwise the gate is marked `failed`, records `exitCode`, `logPath`, and `deferredTaskIds`, and applies the brake (`process_exit` 4). Timeout, launch failure, or interrupt is `error`: the gate stays `pending`, nothing is deferred, `process_exit` is 2. Details: `docs/tasks/phase-gate-recovery.md`.
3. **Skipped tasks, no command.** `waiting` / `waitingFor: decision`, reason `phase settled with skipped tasks <ids>; no mechanical check`.
4. **Human gate.** If `human` is true and no `decision` is stored, `waiting` / `waitingFor: decision`.
5. **Pass.** Otherwise `passed`. When `replan` is true and a later phase exists, gate `replan` becomes `pending`. The last phase does not set it.

The brake never sets `cancelled` and never changes tasks that are not `pending` in a later phase.

## Tests

`tests/test_gate_evaluate.py` — exit 0 pass with replan pending, exit 2 fail defers later `pending` tasks only, timeout leaves the gate pending, skipped task without a command waits, and a passing command receives `CYCLOPSCTL_SKIPPED_TASK_IDS`.

`tests/test_phase_gate_recovery.py` — pre-brake recovery and one mechanical re-run.
