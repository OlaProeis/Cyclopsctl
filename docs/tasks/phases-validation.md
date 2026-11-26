# Phased task queue validation

When a tag has an entry in `phases.json`, cyclopsctl checks that every task’s optional `phase` field and dependency edges respect phase order (PRD rules in `docs/archive/prd-math.md`).

## Module

`src/cyclopsctl/phases/validation.py`:

| API | Purpose |
|-----|---------|
| `validate_phased_tasks(phases_config, tasks)` | Returns a list of error strings (empty when valid). No I/O. |
| `cross_phase_dependencies(phases_config, tasks)` | Structured later-phase dependency violations (`CrossPhaseDependency`); messages match `validate_phased_tasks` cross-phase lines. |

Rules:

- Any non-empty `phase` on a task must appear in `PhasesConfig` phase order (`ordered_phase_names` from `phases/predicates.py`).
- A task must not depend on another task whose phase comes **later** in that order. Tasks without `phase` are treated as before all named phases (`source_idx = -1`), so they cannot depend on a phased task.
- Missing dependency targets are not reported here (queue consistency is handled elsewhere).

Error text uses the same `tag {tag!r}: …` style as `PhasesDefinitionError` from `phases/definitions.py`.

## Startup

`_validate_phases_at_startup` in `cli.py` (run path, before the SDK bridge):

1. Skip when `phases.json` is missing or there is no run tag.
2. `load_phases_definitions` — fail on invalid definitions.
3. When the tag has phases, load tasks via `TaskStore.load_tag_tasks` and run `validate_phased_tasks`.
4. On any task errors, raise `PhasesDefinitionError` with messages joined by newlines (same exit handling as definition errors).

Tags without a `phases.json` entry are unchanged (non-phased).

## Related

- Definitions load: `docs/tasks/phases-definitions.md`
- Optional `phase` on tasks: `docs/tasks/task-phase-field.md`
- Parse-time validation (later): `docs/tasks/parse-prd.md` / `docs/archive/prd-math.md`

## Tests

`tests/test_phases_validation.py` — Math-shaped four-phase fixture, unknown phase, cross-phase dependency `24 → 41`. Run: `pytest tests/test_phases_validation.py -q`.