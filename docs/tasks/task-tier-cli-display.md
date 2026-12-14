# Model tier display in `cyclopsctl tasks`

Plain and JSON output for `tasks show`, `tasks next`, and `tasks list --format json` surface `modelTier` and `oversized` from the stored task record (not hydrated from the complexity report).

## Data flow

| Layer | Fields |
|-------|--------|
| `tasks.json` | `modelTier`, `oversized` (camelCase) |
| `NextTaskResult` / `TaskShowDetail` | `model_tier`, `oversized` |
| List JSON summaries (`_summary_task_dict`) | `model_tier`, `oversized` |

`task_to_next_result` and `_task_show_detail` in `tasks/cli.py` copy values directly from the task dict.

## Plain `tasks show`

`format_show_text` (alias `format_show_plain`) prints one classification line:

| Condition | Line |
|-----------|------|
| `model_tier` set | `Model Tier: <tier>`; append ` (oversized)` when `oversized` is true |
| `model_tier` absent, legacy `complexity` set | `Complexity: <n>` |
| Neither set | `Model Tier: unknown` |

When `model_tier` is present, the legacy complexity line is not shown even if `complexity` is also stored.

## JSON `tasks next`

When a task is found, the `task` object includes `oversized` (boolean) and `model_tier` when the stored task has a non-null tier (omitted when unset).

## Table and plain `tasks list`

`format_list_table` and `format_list_plain` display a `Tier` column formatted by `_tier_or_complexity_display`:

| Condition | Cell |
|-----------|------|
| `model_tier` set | `<tier>`; append ` (oversized)` when `oversized` is true |
| `model_tier` absent, legacy `complexity` set | `<n>` |
| Neither set | `—` |

## JSON `tasks list`

Each summary entry in `_summary_task_dict` includes `model_tier` (may be null) and `oversized`.

## Tests

`tests/test_tasks_cli.py` — `test_format_show_text_*`, `test_format_next_json_includes_tier`, `test_task_to_next_result_populates_tier`, `test_format_list_table_shows_model_tier_column`, `test_format_list_plain_shows_model_tier`.

## Related

- Persisted keys and store merge: `docs/tasks/task-tier-fields.md`
- Command overview: `docs/tasks/tasks-cli.md`