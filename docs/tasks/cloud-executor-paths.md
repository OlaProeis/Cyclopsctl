# Cloud executor paths and attempt records

On-disk layout for the Cursor cloud executor under `.cyclopsctl/cloud/`, plus JSON state for a single task attempt. Brief text, SDK calls, polling, and run-loop wiring are later tasks; see `docs/archive/prd-cloud-executor.md`.

## Layout

| Relative path | Role |
|---------------|------|
| `.cyclopsctl/cloud/briefs/<tag>/<task-id>.md` | Brief sent to the cloud agent |
| `.cyclopsctl/cloud/results/<tag>/<task-id>.md` | Default result file (matches `tasks/cloud_fields.default_result_path`) |
| `.cyclopsctl/cloud/tasks/<tag>/<task-id>.json` | Per-attempt record for reattach |

All writes use `state.write_atomic` (temp file + rename). Parent directories are created on write.

## Module

`src/cyclopsctl/cloud_executor.py`:

| API | Role |
|-----|------|
| `CloudPaths(project_root, tag)` | `brief_path`, `default_result_path`, `record_path` — project-relative path strings |
| `CloudTaskRecord` | Attempt fields: `idempotency_key`, `started_at`, optional `commit`, `agent_id`, `run_id`, `status`, `completed_at`, `last_error`, `branch` |
| `CloudTaskRecord.new_attempt(commit)` | Fresh `uuid4` idempotency key and UTC `started_at` |
| `CloudTaskRecord.is_open_attempt()` | True when `idempotency_key` is set and both `completed_at` and `last_error` are empty |
| `load_record(path)` | `None` if missing; else round-trip via JSON |
| `save_record(path, record)` | Atomic JSON persist |
| `write_result(path, text)` | Atomic markdown (or any text) result write |
| `build_brief` / `write_brief` | Assemble and persist the cloud agent prompt — see `cloud-executor-brief.md` |

`cursor_sdk` must only be imported inside functions that call the SDK; this module has no SDK imports yet so operator CLIs can load it without pulling the bridge.

### Relation to task store fields

Task-level `resultPath` in `tasks.json` may override the default result location (`tasks/cloud-fields.md`). `CloudPaths.default_result_path` matches `tasks/cloud_fields.default_result_path` for the same tag and id.

### Open attempts

A record with an `idempotency_key` and no terminal outcome (`completed_at` or `last_error`) is an in-flight attempt. A later run can load that JSON and reattach instead of starting a duplicate cloud run.

## Out of scope (later tasks)

- Preconditions — see `cloud-executor-preconditions.md`
- `Agent.create` / poll / cancel
- Run-loop cycle integration and exit code 6 holds

## Tests

`tests/test_cloud_executor.py` — path layout, record round-trip, `is_open_attempt`, `write_result` directories, precondition checks, `normalize_repo_url`, subprocess import guard for `cursor_sdk`.