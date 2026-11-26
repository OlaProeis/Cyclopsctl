# Phased acceptance: stuck replan cap (scenario 4)

`tests/test_phase_acceptance_stuck_cap.py` implements **PRD acceptance scenario 4** from `docs/archive/prd-math.md`: a calibrate deadlock, three empty stuck replan patches, exit **5** with a reason that names the phase and blocked task, and a **`stuckReplans` counter that survives a second `run_cycles`** without extra agent calls.

## Fixture

Uses `install_phased_math_queue` with the same **#116 deferred / #50 blocked** mutation as scenario 1 (see `docs/testing/phased-acceptance-unattended.md`). Gate replan is off on **G0–G2** (`GateScriptHooks(g0_replan=False, …)`) so only stuck replan drives empty patches.

## Injections (no live SDK)

| Step | Injection |
|------|-----------|
| Gate mechanical | Instant pass for all gates (orient **G0** only in the first run) |
| Stuck replan agent | Wrap `run_stuck_replan`; always return empty `{"summary","ops":[]}` via `_AlwaysEmptyStuckReply` |
| Task cycles | `_FakeAgent` session factory completes orient and calibrate **42–49** |

After task **49** is `done`, task **50** and the rest of calibrate stay pending (linear chain blocked on the deferred dependency).

## Assertions

- First `run_cycles` (`cycles=200`, `verification_run_by=off`) → exit **5**, `phase_stop=stuck`, `empty_queue=false`
- Exactly **three** stuck replan agent calls; fourth cap stop does not call the agent
- `phase_run_stop` and `format_phase_run_stop_line` name phase **`calibrate`** and task **50**; `stuckReplans` **3** in phase state
- Three **`unchanged`** `kind: stuck` lines in `replan.jsonl`
- Second `run_cycles` → exit **5** immediately, `completed_cycles=0`, no additional stuck agent calls
- `cyclopsctl run --plain` prints stderr with `phase 'calibrate'`, `state stuck`, and task **50**

## Command

```bash
pytest tests/test_phase_acceptance_stuck_cap.py -q
```

## Related

- `docs/archive/prd-math.md` — acceptance scenarios
- `docs/testing/phased-math-fixtures.md` — queue factory
- `docs/tasks/replan-stuck.md`, `docs/tasks/phase-exit-codes.md` — cap and exit 5