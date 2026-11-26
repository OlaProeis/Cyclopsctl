# Phased acceptance: human G0 and decide continue (scenario 3)

`tests/test_phase_acceptance_human.py` implements **PRD acceptance scenario 3** from `docs/archive/prd-math.md`: orient finishes with a **human** **G0** that mechanically passes, the run exits **3** in `waiting`, **`phases decide --decision continue`** passes **G0**, a second run completes **calibrate** and does not select **discover** until **G1** clears.

## Fixture

`install_phased_math_queue` with `GateScriptHooks(g0_human=True, g0_replan=False, g1_replan=False, g2_replan=False)`. Replan is off on all gates so the test does not need a live Cursor API for gate replan agents. Mechanical checks use injected pass behavior, not the on-disk gate script exit codes alone.

Run scaffold under `tmp_path` matches other phased acceptance tests (handovers, complexity report, `tasks/state.json`).

## Injections (no live SDK)

| Step | Injection |
|------|-----------|
| Gate mechanical | `_mechanical_pass` on `run_gate_mechanical_command`; wrap `evaluate_gate` to refresh a `gate_cleared` set on pass |
| Task cycles | `_FakeAgent` session factory |
| Ordering | Wrap `_run_single_cycle` so discover tasks cannot run before **G1** is cleared |

## Two-run flow

1. **`run_cycles` (115)** — Completes 41 orient tasks, runs **G0** mechanical (pass), human gate → **waiting** → exit **3**, `empty_queue=false`, no calibrate/discover cycles.
2. **`cyclopsctl phases decide --id G0 --decision continue`** — **G0** → `passed`.
3. **Second `run_cycles` (200)** — All 36 calibrate tasks (ids 42–77), **G1** mechanical pass, gate-cleared checks; no discover task before **G1** clears.

## Assertions

- First run: `completed_cycles == 41`, `gate_calls == ["G0"]`, `g0.waiting_for == "decision"`.
- After decide: calibrate and discover task counts still fully `pending` in the store.
- Second run: `len(calibrate_ran) == 36`, first calibrate id **42**, **G1** in `gate_calls` and `gate_cleared`, `discover_ran_before_g1 == []`.

## Command

```bash
pytest tests/test_phase_acceptance_human.py -q
```

## Related

- `docs/archive/prd-math.md` — acceptance scenarios
- `docs/testing/phased-math-fixtures.md` — queue factory and `g0_human`
- `docs/tasks/phases-cli.md` — `phases decide`
- `docs/tasks/phase-exit-codes.md` — exit **3** (waiting gate)