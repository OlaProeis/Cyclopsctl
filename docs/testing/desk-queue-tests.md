# Desk queue unit tests

`tests/test_desk_queue.py` exercises the `desk_queue.py` contract with plain pytest: no subprocesses, no network, and a `tmp_path` desk directory fixture.

## Coverage

| Area | Tests |
|------|--------|
| `Row` JSON | Full-field round-trip; optional `None` (`prd_sha256`, `run_id`, `done_at_start`); `cycles` as positive int and `"all"` |
| `ManualRun` JSON | Round-trip; `cycles_requested` int and `"all"` |
| `QueueFile` | Round-trip with `pipeline`, `rows`, and `manual_runs` |
| `load_queue` | Missing file → empty v1 (`version=1`, empty lists); corrupt JSON → `DeskQueueCorruptError` with queue path in the message |
| `save_queue` | Save then load returns an equal `QueueFile`; on-disk JSON is valid v1 |
| Helpers | `set_row_status` updates `status` and `last_event`; `set_row_run_id`; `clear_pipeline` empties `pipeline` without mutating `rows`; `is_in_pipeline` membership |

Shared samples `_sample_row` and `_sample_manual_run` keep field shapes consistent across tests. See `docs/tasks/desk-queue.md` for schema and API detail.