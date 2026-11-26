# Phase ordering and predicates

Pure functions over loaded `PhasesConfig`, in-memory task records, and `PhaseTagState` (`docs/archive/prd-math.md` terms: cleared gate, current/open phase, settled/complete, skipped task ids). No file I/O.

## Module

`src/cyclopsctl/phases/predicates.py`:

| API | Purpose |
|-----|---------|
| `ordered_phase_names` | Phase names in definition order |
| `gate_is_cleared` | `state == passed` and `replan != pending` |
| `phase_gate_is_cleared` | Phase has no gate, or its gate is cleared |
| `current_phase_name` | First phase with a gate that is not cleared; `None` when every gated phase is cleared |
| `open_phase_names` | Current phase and all earlier; all phases when there is no current phase |
| `tasks_in_phase` | Filter tasks by optional `phase` string (see `docs/tasks/task-phase-field.md`) |
| `phase_settled` | No `pending` or `in-progress` task in the phase |
| `phase_complete` | Every task in the phase is `done` or `cancelled` |
| `skipped_task_ids` | Ids in a settled phase that are not `done`/`cancelled` (`deferred`, `blocked`, `review`, …); empty when the phase is not settled |

Phases without a gate do not block `current_phase_name` (only phases that define a gate can be “current”). A phase without a gate is treated as gate-cleared for `phase_gate_is_cleared`.

## Inputs

- **Definitions:** `PhasesConfig` from `load_phases_definitions` (`docs/tasks/phases-definitions.md`).
- **Runtime:** `PhaseTagState` / `GateRuntimeState` — missing gate ids default to `pending` via `PhaseTagState.gate_state` (`docs/tasks/phase-state.md`).
- **Tasks:** sequence of mappings with `id`, `status`, and optional `phase`.

## Out of scope (later tasks)

Stuck detection, gate evaluation, operator CLI, run-loop wiring; eligibility predicate lives in `docs/tasks/phase-selection.md`.

## Related

- Product terms and selection examples: `docs/archive/prd-math.md`
- Tests: `tests/test_phase_predicates.py` — `pytest tests/test_phase_predicates.py -q`