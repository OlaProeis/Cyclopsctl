# Desk queue persistence

Pipeline desk state for orchestrator rows lives in `.cyclopsctl/desk/queue.json` (`docs/archive/prd-pipeline-desk.md`). `desk_queue.py` is the single writer schema and must stay free of `cursor_sdk`, `loop`, `runner`, `session`, and `sdk_bridge` imports.

## Layout

```text
.cyclopsctl/desk/
  queue.json    # version 1 document (atomic write via state.write_atomic)
```

## Module

`src/cyclopsctl/desk_queue.py` provides:

| API | Purpose |
|-----|---------|
| `resolve_queue_path` / `QUEUE_JSON_NAME` | Path to `queue.json` under a desk directory |
| `empty_queue_file` | Default v1 document when no file exists |
| `load_queue` | Read queue; missing file → empty v1; corrupt JSON → `DeskQueueCorruptError` (path in message) |
| `save_queue` | Serialize and `write_atomic` |
| `get_row` | Lookup row by id |
| `set_row_status` | In-place `status` and `last_event` |
| `set_row_run_id` | In-place `run_id` |
| `clear_pipeline` | Empty `pipeline` list |
| `is_in_pipeline` | Whether a row id is in the in-flight pipeline |

## Schema (version 1)

Top-level keys use snake_case matching the PRD sample:

| Field | Type |
|-------|------|
| `version` | `1` |
| `pipeline` | ordered row ids currently in flight |
| `rows` | orchestrator queue rows |
| `manual_runs` | operator-started run bookkeeping (not selectable rows) |

**Row** fields: `id`, `kind`, `status`, `title`, `prd`, `prd_sha256`, `tag`, `composer_tier`, `grok_tier`, `fable_enabled`, `cycles` (positive integer or `"all"`), `run_id`, `done_at_start`, `restarts_used`, `last_event`, plus restart supervision (serialized on both row types; omitted keys load with safe v1 defaults):

| Field | Type / default |
|-------|----------------|
| `restart_done_seen` | int or `null` — tag `done` count at last restart decision (`null`) |
| `last_spawn_at` | UTC ISO-8601 `Z` string or `null` (`null`) |
| `immediate_deaths` | int (`0`) |
| `last_error_type` | string (`""`) |
| `last_exit_code` | int or `null` (`null`) |
| `last_failure_fingerprint` | string (`""`) |

**Row status** values: `queued`, `setup`, `running`, `waiting`, `completed`, `partial`, `needs_operator`, `stopped`, `skipped`, `failed`, `crashed`.

**ManualRun** fields: `run_id`, `argv`, `cwd`, `tag`, `cycles_requested`, `done_at_start`, `restarts_used`, `status`, `last_event`, and the same restart supervision columns as **Row**.

Dataclasses expose `to_dict` / `from_dict` for JSON round-trip; `QueueFile.from_dict` validates shape and version.

## Errors

| Exception | When |
|-----------|------|
| `DeskQueueCorruptError` | Invalid JSON, wrong version, or schema validation failure |
| `DeskQueueError` | Missing row on status/run_id helpers |

## Tests

`tests/test_desk_queue.py` — schema round-trip, load/save, and helper contracts (see `docs/testing/desk-queue-tests.md`).