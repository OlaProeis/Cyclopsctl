# Optional cloud executor fields on task records

Task objects in `.cyclopsctl/tasks/tasks.json` may carry optional fields for the Cursor cloud executor described in `docs/archive/prd-cloud-executor.md`. Parser marking, CLI display, and run-loop execution wire these in later tasks; task 3 defines validation and store persistence only.

## Fields

| Key | Type | When present |
|-----|------|----------------|
| `executor` | string | Only `"cloud"` is allowed |
| `executorReason` | string | Required non-empty when `executor` is set |
| `needsRepo` | bool | Coerced to bool; default `false` when `executor` is set |
| `resultPath` | string | Project-relative path; optional when `executor` is set |

When `executor` is absent, `executorReason`, `needsRepo`, and `resultPath` are dropped during normalization (orphan keys from hand-edited JSON are stripped on load/save).

`TaskShowDetail` in `tasks/types.py` exposes `executor`, `executor_reason`, `needs_repo`, and `result_path` for typed backends. Plain `cyclopsctl tasks list` / `show` display is in `docs/tasks/cloud-cli-display.md` (`_task_show_detail`, conditional Executor column).

## Normalization API

`src/cyclopsctl/tasks/cloud_fields.py`:

| API | Role |
|-----|------|
| `normalize_cloud_fields(record, *, project_root)` | Validate rules and return a normalized dict copy |
| `apply_cloud_fields_in_place(record, *, project_root)` | Validate and merge into the live record |
| `default_result_path(tag, task_id)` | `.cyclopsctl/cloud/results/<tag>/<task-id>.md` |

`resultPath` must be relative (including rejecting POSIX `/…` paths on Windows), non-empty when set, and resolve inside `project_root` via `Path(root, resultPath).resolve().relative_to(root.resolve())`.

Re-exports for shared imports: `tasks/models.py` (`default_result_path`, `normalize_cloud_fields`).

## Store validation

`src/cyclopsctl/tasks/store.py`:

| API | Role |
|-----|------|
| `_project_root_from_tasks_path` | Infers repo root from `<root>/.cyclopsctl/tasks/tasks.json` |
| `validate_stored_task_optional_fields` | Phase checks plus `apply_cloud_fields_in_place` when `project_root` is set |
| `load_tasks_document` / `save_tasks_document` | Pass inferred `project_root` into document validation |

Invalid cloud fields raise `TaskStoreValidationError` on load and save.

## PRD parse

`parse_prd._normalize_task_record` copies the cloud quartet from the model JSON and calls `normalize_cloud_fields` using the parse run’s project root (`interpret_parse_response` → `parse_prd_with_cursor`). Violations become `ParsePrdError` and go through the one-shot repair retry. See `docs/tasks/parse-prd-cloud-fields.md`.

## Related

- On-disk briefs, results, and attempt JSON: `docs/tasks/cloud-executor-paths.md`
- Run-loop execution and SDK polling remain later tasks

## Out of scope (this module)

- Parser prompt / `cloudAssessment` marking policy
- `[cloud]` `mark_tasks` and `max_tasks` after parse

## Tests

`tests/test_cloud_fields.py` — normalization and `default_result_path`.

`tests/test_task_store.py` — `test_cloud_fields_round_trip_in_tasks_document` for four-field persistence.