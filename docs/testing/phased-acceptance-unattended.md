# Phased acceptance: unattended multi-phase run (scenario 1)

`tests/test_phase_acceptance_unattended.py` implements **PRD acceptance scenario 1** from `docs/archive/prd-math.md`: one `cyclopsctl run` walks all four Math-shaped phases with passing gates, a **G0 gate replan** that adds a calibrate task, and a **stuck replan** that removes a bad dependency on a deferred task.

## Fixture

Uses `install_phased_math_queue` from `tests/fixtures/phased_math_queue/` (see `docs/testing/phased-math-fixtures.md`). Before install:

- A **deferred** calibrate task **#116** (leaf blocker, not on the orient chain).
- Calibrate task **#50** also depends on **#116** so the phase becomes stuck until replan.

Run scaffold under `tmp_path` adds handover files, complexity report, and `tasks/state.json` like other loop integration tests.

## Injections (no live SDK)

| Step | Injection |
|------|-----------|
| Gate mechanical | `monkeypatch` on `cyclopsctl.phases.evaluate.run_gate_mechanical_command` — instant exit 0, records `G0` / `G1` / `G2` |
| Gate replan agent | Wrap `run_pending_gate_replan` with scripted JSON patches; mock `resolve_replan_model` |
| Stuck replan agent | Wrap `run_stuck_replan` with a patch that edits task 50 dependencies to `["49"]` only |
| Task cycles | `_FakeAgent` session factory; cyclopsctl reconciles tasks to `done` after update |

Scripted **G0** patch uses `op: add` with a `ref` and depends on task **41** (last orient). **G1** / **G2** replans return empty `ops`.

## Assertions

- `run_cycles` with `task_source=sequential`, `cycles=200`, `verification_run_by=off` → exit **0**, `empty_queue`, no `phase_stop`
- Three gate mechanical calls; three gate replans; at least one stuck replan with exactly one **`applied`** line in `replan.jsonl`
- Per-cycle check: calibrate / discover / close tasks run only after the corresponding gate (`G0` / `G1` / `G2`) is **cleared** (passed + replan not `pending`)
- Added task title `gate-replan calibrate extra` is `done`; task 50 `done`; blocker 116 stays `deferred`
- Handover mentions queue complete; `get_next_task` finds nothing runnable

## Run loop interaction

When the last task of a settled phase finishes, `write_next_handover` may return `next_task_id=None` while later phases still have **pending** work held by the current gate. In that case `loop.py` must **not** call `_raise_if_queue_blocked`; the next resolve runs gate evaluation and replan (`load_phase_queue_hold` active). See `docs/tasks/phase-loop.md`.

## Command

```bash
pytest tests/test_phase_acceptance_unattended.py -q
```

Scenario 2 is documented in `docs/testing/phased-acceptance-negative.md`. Scenario 3 is in `docs/testing/phased-acceptance-human.md`. Scenario 4 is in `docs/testing/phased-acceptance-stuck-cap.md`.

## Related

- `docs/archive/prd-math.md` — acceptance scenarios
- `docs/testing/phased-math-fixtures.md` — queue factory
- `docs/tasks/replan-gate.md`, `docs/tasks/replan-stuck.md` — patch agents under test