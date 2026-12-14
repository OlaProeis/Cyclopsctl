# Mechanical phase-gate recovery (exit 4)

Before a failed mechanical check applies the failure brake, cyclopsctl may run one bounded `run_recovery` attempt and re-run the gate command once.

## Flow

1. `run_gate_mechanical_command` returns a **fail** verdict (non-zero exit).
2. When `[recovery]` is enabled and the run has an API key or injected `run_recovery_fn`, `evaluate_gate` calls an optional **pre-brake** hook with the `GateRunResult` and mechanical command string.
3. `run_recovery` runs with `kind="gate_mechanical_failed"`, exit code 4, incident key `gate:{gate_id}`, and the gate log path in the diagnostic packet.
4. **`resolved` or `widen_paths`:** cyclopsctl re-runs the mechanical command once. A pass continues normal evaluation (gate can pass). A second fail applies the brake and exits 4.
5. **`halt`, `capped`, or a recovery agent that cannot start:** the first fail stands; the brake runs immediately with exit 4.

Human gates (exit 3) and protected-file **waiting** paths never invoke the hook. Exit **2** (timeout/launch error) leaves the gate `pending` with no recovery.

## Wiring

| Piece | Role |
|-------|------|
| `phases/evaluate.py` | `evaluate_gate(..., pre_brake_recovery=)`; `MechanicalGatePreBrakeRecovery` callback |
| `loop.py` | `_mechanical_gate_pre_brake_recovery_for_evaluate` builds the callback from `_RecoveryRun` (`incident_attempts`, `run_recovery_attempts` shared with other recovery) |
| `loop.py` | `_evaluate_settled_pending_gate` passes the hook during phased idle steps |

On resume actions, the loop refreshes the handover and increments `RunLoopResult.recovery_attempts`, same as exits 1, 2, and 5.

## Tests

`tests/test_phase_gate_recovery.py` — recovery then pass, recovery then still fail, capped/halt/no hook, human gate skips recovery, loop wiring to `run_recovery`.

See also `docs/tasks/recovery-loop-wiring.md` and `docs/tasks/gate-evaluate.md`.