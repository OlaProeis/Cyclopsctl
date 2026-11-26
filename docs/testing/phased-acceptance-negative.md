# Phased acceptance: failed G1 brake and reopen (scenario 2)

`tests/test_phase_acceptance_negative.py` implements **PRD acceptance scenario 2** from `docs/archive/prd-math.md`: orient and calibrate complete, **G1** mechanical check fails, later phases brake, a stuck re-run stays failed, and **`phases reopen`** plus a passing check lets a subsequent run enter **discover**.

## Fixture

Uses the default `install_phased_math_queue` layout (no stuck-dep mutation from scenario 1). `GateScriptHooks(g1_exit_code=1)` only affects the on-disk fake scripts; the test still injects mechanical outcomes via monkeypatch.

Run scaffold under `tmp_path` matches other phased loop tests (handovers, complexity report, `tasks/state.json`).

## Injections (no live SDK)

| Step | Injection |
|------|-----------|
| Gate mechanical | `_StatefulGateMechanical` on `run_gate_mechanical_command` — `G0` exit 0, `G1` exit 1 until reopen, then 0; records call order |
| Gate replan agent | Wrap `run_pending_gate_replan` with empty JSON patches (G0 replan after orient); tracks gate ids; **G1** must not replan while failed |
| Task cycles | `_FakeAgent` session factory |

## Three-run flow

1. **`run_cycles` (200)** — Finishes 77 orient+calibrate tasks, evaluates `G0` then `G1`, brake defers all discover/close pending tasks → exit **4**, `phase_stop=failed`, no extra cycles.
2. **Second `run_cycles`** — Exit **4**, **0** cycles; mechanical calls unchanged (failed gate not re-run).
3. **`cyclopsctl phases reopen --id G1`** — Restores deferred discover/close tasks to `pending`, gate back to `pending`.
4. **Third `run_cycles` (1)** — Re-pass `G1`, first selected task is discover **#78**, exit **0**.

## Assertions

- `g1.replan` is `None` after failure; discover+close counts match `MATH_PHASE_COUNTS` as `deferred`, then `pending` after reopen
- `gate_calls == ["G0", "G1"]` through the failed stop and immediate re-run
- Third run: `outcomes[0].task_id == 78`, `G1` state `passed`

## Command

```bash
pytest tests/test_phase_acceptance_negative.py -q
```

## Related

- `docs/archive/prd-math.md` — acceptance scenarios
- `docs/testing/phased-math-fixtures.md` — queue factory
- `docs/testing/phased-acceptance-unattended.md` — scenario 1
- `docs/tasks/phases-cli.md` — `phases reopen`
- `docs/tasks/phase-exit-codes.md` — exit **4** (failed gate)