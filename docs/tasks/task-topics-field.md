# Optional `topics` on task records

Task objects in `.cyclopsctl/tasks/tasks.json` may carry an optional **`topics`** array of string ids referring to `ai-context/topics/<id>.md` files. Missing `topics` means the field has not been set yet. An empty list means resolve ran and nothing matched. The run loop is the writer (`assign_task_topics`); see `docs/workflow/handover-attached-topics.md`. Parse and replan model output must not persist topic ids — see stripping below.

## Model

`src/cyclopsctl/tasks/models.py`:

| Symbol | Role |
|--------|------|
| `KNOWN_OPTIONAL_FIELDS` | Includes `topics` alongside phase, cloud fields, `paths`, etc. |
| `TaskRecord` / `load_task_record` | Load optional fields from a dict; absent key → `topics=None` |

## Store validation and LLM output

`src/cyclopsctl/tasks/store.py`:

| Input | Result |
|-------|--------|
| Key absent | Allowed |
| List of strings | Accepted on load/save |
| Non-list or non-string entries | `TaskStoreValidationError` via `validate_stored_task_topics` |

| API | Role |
|-----|------|
| `validate_stored_task_topics` | Type check (list of strings) |
| `validate_stored_task_optional_fields` | Calls `validate_stored_task_topics` when `topics` is present |
| `strip_llm_authored_task_fields` / `construct_task_from_llm_response` | Remove `topics` from a task dict produced by parse/replan JSON before persistence |
| `assign_task_topics` | Write the resolved id list onto one task (false when the task is absent) |

`save_tag_tasks` does **not** strip `topics` — only the LLM sanitizer drops them so a later resolve step can write ids without losing them on every save.

## CLI

- `cyclopsctl tasks list` — no `topics` column.
- `cyclopsctl tasks show` (plain) — prints `topics: id1, id2` when the stored list is **non-empty**; omits the line when `topics` is missing or `[]`.
- `cyclopsctl tasks show --format json` — full record via `_show_task_record`; missing `topics` is serialized as `null`.

Plain show reads `topics` from the stored task dict passed into `format_show_plain` (`tasks/cli.py`).

## Related

- Topic files and `resolve_topics` — `docs/workflow/topic-files.md`, `docs/workflow/topic-selection.md`
- Handover section and loop wiring — `docs/workflow/handover-attached-topics.md`
- Product rules for when ids are written — `docs/archive/prd-context.md` (Attached topics)

## Tests

`tests/test_tasks_models.py` (`KNOWN_OPTIONAL_FIELDS`, `load_task_record`), `tests/test_task_store.py` (validation, LLM strip, round-trip), `tests/test_tasks_cli.py` (plain/json show).