# Desk queue unit tests

`tests/test_desk_queue.py` exercises the `desk_queue.py` contract with plain pytest: no subprocesses, no network, and a `tmp_path` desk directory fixture.

## Coverage

| Area | Tests |
|------|--------|
| `Row` JSON | Full-field round-trip including restart supervision fields; optional `None` (`prd_sha256`, `run_id`, `done_at_start`, `restart_done_seen`, `last_spawn_at`, `last_exit_code`); `cycles` as positive int and `"all"`; `skipped` status |
| `ManualRun` JSON | Round-trip with restart fields; `cycles_requested` int and `"all"`; v1 minimal dict defaults |
| v1 backward compat | On-disk `queue.json` rows without restart keys load with defaults; invalid `status` → `DeskQueueCorruptError` |
| `QueueFile` | Round-trip with `pipeline`, `rows`, and `manual_runs` |
| `load_queue` | Missing file → empty v1 (`version=1`, empty lists); corrupt JSON → `DeskQueueCorruptError` with queue path in the message |
| `save_queue` | Save then load returns an equal `QueueFile`; on-disk JSON is valid v1 |
| Helpers | `set_row_status` updates `status` and `last_event`; `set_row_run_id`; `clear_pipeline` empties `pipeline` without mutating `rows`; `is_in_pipeline` membership |

Shared samples `_sample_row` and `_sample_manual_run` keep field shapes consistent across tests. See `docs/tasks/desk-queue.md` for schema and API detail.