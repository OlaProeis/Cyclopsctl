# Phase runtime state (`phase-state.json`)

Tag-keyed **runtime** persistence for phase gates and per-phase counters (`docs/archive/prd-math.md`). Cyclopsctl owns writes; agents must not edit this file during a cycle — the run loop restores cycle-start snapshots after implementation and update (`docs/tasks/phase-agent-guard.md`).

## Layout

```text
.cyclopsctl/tasks/phase-state.json   # tag-keyed, same top-level keys as tasks.json
```

Example (one tag, one gate, one phase counter):

```json
{
  "master": {
    "gates": {
      "G0": {
        "state": "waiting",
        "reason": "human gate",
        "waitingFor": "decision",
        "replan": "pending"
      }
    },
    "phases": {
      "orient": { "stuckReplans": 2 }
    }
  }
}
```

Per-gate field semantics match `docs/archive/prd-math.md` (`state`, `reason`, `waitingFor`, evaluation metadata, operator `decision`/`note`, `deferredTaskIds`, `protectedHashes`, gate `replan`). A gate id with **no** entry is treated as `state: pending` via `PhaseTagState.gate_state`.

Per-phase entries hold `stuckReplans` (stuck replan cap counter).

## Module

`src/cyclopsctl/phases/state.py`:

| API | Purpose |
|-----|---------|
| `resolve_phase_state_path` | Project-root path to `phase-state.json` |
| `load_phase_state(path, tag)` | Load one tag; missing file or tag → empty defaults |
| `save_phase_state(path, state, merge=True)` | Read-modify-write under `task_store_lock`, then `write_atomic` |
| `GateRuntimeState` / `PhaseCounterState` / `PhaseTagState` | Dataclasses with JSON camelCase (`waitingFor`, `stuckReplans`, …) |
| `PhaseStateError` / `PhaseStateCorruptError` | Invalid JSON or schema |

Locking reuses `cyclopsctl.tasks.lock.task_store_lock` on the phase-state path (sidecar `phase-state.json.lock`), the same advisory pattern as `tasks.json`.

## Related

- Definitions (read-only): `docs/tasks/phases-definitions.md` — `phases.json`
- Predicates (pure): `docs/tasks/phase-predicates.md` — `predicates.py` over definitions + this state + tasks
- Product behavior: `docs/archive/prd-math.md` — gate evaluation, replanning, operator commands (not implemented in the store alone)

## Tests

`tests/test_phase_state.py` — round-trip save/load, default `pending` for unknown gate ids, atomic write leaves no temp file, missing-file defaults.