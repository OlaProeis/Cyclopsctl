# Phase-aware task eligibility

Single predicate for dependency satisfaction plus open-phase rules (`docs/archive/prd-math.md` task selection). Predicate helpers have no file I/O; `get_next_task` loads phase context when `phases.json` exists.

## Module

`src/cyclopsctl/phases/selection.py`:

| API | Purpose |
|-----|---------|
| `PhasesContext` | Optional `PhasesConfig` and `PhaseTagState` for a tag |
| `task_eligible` | Dependencies `done`/`cancelled` and (if `phase` set) phase ∈ `open_phase_names` |
| `dependencies_satisfied` | Dependency check only (shared `DEPENDENCY_SATISFIED_STATUSES` from `tasks/cli.py`) |
| `phase_is_open` | Phase open check only; unphased tasks always open |
| `eligibility_block_reason` | `None` when eligible; dependency list or e.g. `phase 'calibrate' waits on gate G0 (waiting)` |

`EligibilityCandidate` bundles `task`, `tasks_by_id`, and optional `phases_ctx` for diagnostics.

## Rules

- **No `phase`:** same as legacy — gates never block the task.
- **`phases_ctx.config is None`:** legacy eligibility (dependencies only).
- **Phased task not open:** block reason names the **current** phase’s uncleared gate (from `current_phase_name`), not the task’s own phase gate.

Status filtering (`pending` / `in-progress`, in-progress-first ordering) stays in `get_next_task` and related callers; eligibility does not check status.

## `get_next_task` and `tasks next`

`src/cyclopsctl/tasks/cli.py`:

| Piece | Behavior |
|-------|----------|
| `_load_phases_context_for_selection` | Returns `PhasesContext(config=None)` when `phases.json` is missing (no reads). Otherwise loads validated definitions for the tag and gate state from `phase-state.json`. |
| `get_next_task` | Same ordering as before; candidates must pass `task_eligible`. |
| `_explain_empty_next` | Dependency blocks keep the legacy `task N waits on …` text; phase-only blocks append `eligibility_block_reason` (e.g. gate id and state). Plain/json `tasks next` surfaces `lookup.reason`. |

**Lazy imports:** `phases/selection.py` imports `DEPENDENCY_SATISFIED_STATUSES` from `tasks/cli.py`, so `get_next_task` imports selection symbols inside the function body to avoid a circular import at module load.

## Store-backed eligibility check

`task_selection_eligibility_reason(project_root, task_id, *, tag)` in `tasks/cli.py` loads the task record, `_load_phases_context_for_selection`, and returns `eligibility_block_reason` when `task_eligible` is false (missing store or unknown id → `None` so legacy callers keep prior behavior).

## Handover and `--task-id`

| Path | Behavior |
|------|----------|
| `handover_selection_fallback_reason` (`task_selection.py`) | After dependency checks, calls `task_selection_eligibility_reason`; non-eligible handover ids defer to `get_next_task` with reason `handover Task ID N is not eligible (…)`. |
| `validate_pinned_task_for_cycle` | Shared pin validation (exists, runnable status, `task_selection_eligibility_reason`); used by `_resolve_pinned_task` and by `cli._run_command` before the bridge when `pinned_task_id` is set — fails the run with gate id/state in the message. |

See `docs/tasks/task-selection.md` for mode overview.

## Out of scope (later tasks)

List/show eligibility display, run-loop gate steps (task 23 handover sentinel).

## Inputs

- **Tasks:** mappings with `id`, optional `dependencies`, optional `phase` (see `docs/tasks/task-phase-field.md`).
- **`tasks_by_id`:** dependency lookup keyed by string id (same as `tasks/cli.py`).
- **Open set:** `open_phase_names` from `phases/predicates.py` (`docs/tasks/phase-predicates.md`).

## Related

- Product terms: `docs/archive/prd-math.md` (Task selection)
- Native `next`: `docs/tasks/tasks-cli.md`
- Tests: `tests/test_phase_selection.py`, phased `next` cases in `tests/test_tasks_cli.py` — `pytest tests/test_phase_selection.py tests/test_tasks_cli.py -k "phase or next" -q`