# Optional `paths` on task records

Task objects in `.cyclopsctl/tasks/tasks.json` may carry an optional **`paths`** array of strings naming repo-relative files or directories the task may touch. Missing `paths` means the task is **exclusive** in the parallel-PRD model (no path list yet). Parse-time normalization and strict path rules live in `docs/tasks/parse-prd-warnings-validation.md` and `tasks/paths.py`; this doc covers persistence and CLI display only.

## Store validation

`src/cyclopsctl/tasks/store.py`:

| Input | Result |
|-------|--------|
| Key absent | Allowed; task treated as exclusive |
| List of strings | Accepted as stored (no rewrite of existing queues) |
| Non-list | `TaskStoreValidationError` (`paths must be a list`) |
| List entry not a string | `TaskStoreValidationError` (`paths[n] must be a string`) |

| API | Role |
|-----|------|
| `validate_stored_task_paths` | Type check only (list of strings) |
| `validate_stored_task_optional_fields` | Calls `validate_stored_task_paths` when `paths` key is present |
| `_validate_tasks_document` | Runs optional-field validation on every task in every tag on load and save |

Hand-edited queues and parse output share the same validation path through `load_tasks_document` / `save_tasks_document`.

## CLI

- `cyclopsctl tasks list` — **no** `paths` column (unchanged layout).
- `cyclopsctl tasks show` (plain) — prints `Paths: a, b, …` when the stored list is **non-empty**; omits the line when `paths` is missing or `[]`.
- `cyclopsctl tasks show --format json` — full record via `_show_task_record` (includes `paths` when set).

`TaskShowDetail.paths` in `tasks/types.py` is filled by `_task_show_detail` in `tasks/cli.py`.

## Related

- Path overlap and exclusivity — `docs/tasks/task-paths-overlap.md` (`paths_overlap`, `task_paths_overlap_any`, `is_exclusive` in `tasks/paths.py`).

## Out of scope (later tasks)

- Parallel batch scheduling that consumes overlap helpers
- Per-task commit staging and path-breach checks
- Requiring `paths` on every stored task (parse already requires it on new parses)

## Tests

`tests/test_task_store.py` — round-trip with and without `paths`, validation errors, and plain `show` output (`pytest tests/test_task_store.py -k paths`).