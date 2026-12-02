# Optional `attempt` on task records

Planner-added iteration tasks may carry an optional **`attempt`** integer (`>= 1`) in `.cyclopsctl/tasks/tasks.json`. Parse-time scaffold tasks omit the key. The field is validated on load and save; it is not a list column and is not written by parse normalization until later iteration tasks.

## Store validation

`src/cyclopsctl/tasks/store.py`:

| API | Role |
|-----|------|
| `optional_task_attempt_from_raw` | When `attempt` is present: require a non-bool `int` with value `>= 1`; otherwise `TaskStoreValidationError` |
| `validate_stored_task_optional_fields` | Runs attempt validation when the key exists (alongside `phase`, `paths`, and cloud fields) |

Rejected values include `0`, negative integers, floats, strings, booleans, and `null` when the key is present.

## CLI

- `cyclopsctl tasks show --format json` returns the stored record unchanged (including `attempt` when set).
- Plain `show` adds a line `attempt: <n>` via `TaskShowDetail.attempt` and `format_show_plain` only when a valid attempt is present; otherwise the line is omitted.
- `cyclopsctl tasks list` does not add an attempt column.

## Out of scope (later tasks)

- Iteration planner patch writer setting `attempt` on new tasks
- Run-loop selection behavior keyed off `attempt`

## Tests

`tests/test_iteration_task_attempt.py` — valid/invalid `optional_task_attempt_from_raw`, document round-trip, reject invalid persisted values, and plain `show` line presence/absence.