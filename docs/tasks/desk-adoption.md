# Desk run adoption

On startup the desk classifies every registration under `.cyclopsctl/desk/runs/` and updates `queue.json`. It does not spawn runs, delete registration or result files, or advance the pipeline. Supervision (watching a live run until it exits) is separate.

`run_desk` calls `stub_run_adoption`, which calls `adopt_runs`.

## Classification

`adopt_runs(desk_dir, queue) -> tuple[QueueFile, dict]` iterates `runs/*.json` in sorted order. A file that is not valid JSON, or whose top-level value is not an object, is logged and skipped. The run id is the registration's `run_id` when that field is a non-empty string; otherwise it is the file stem.

Liveness uses the same anchor as the run side: `try_lock` on `runs/<run-id>` (sidecar `runs/<run-id>.lock`).

| Lock | Result file | Action |
|------|-------------|--------|
| Held by another process | — | Live. Stored in the returned `live_runs` dict (`run_id` → registration object). The row is not changed. |
| Acquired (run is dead) | `results/<run-id>.json` readable, known `outcome` | `_apply_result_to_row` updates the matching row (`row.run_id`) and any `manual_runs` entry. The lock is released. |
| Acquired | Missing, unreadable, or unknown `outcome` | Matching row and manual run become `crashed` with `last_event` `desk restarted: no result found`. |

Known outcomes map to status as: `completed`, `needs_operator`, `stopped`, and `failed` keep that name; `host_pressure` becomes `waiting`. `last_event` is the result `reason` when it is a non-empty string, otherwise `result <outcome>`.

Rows that were already `setup` or `waiting` at the start of adoption, and that this pass did not update from a registration, become `stopped` with `last_event` `desk restarted`. A result that sets `waiting` (`host_pressure`) is left as `waiting`.

## Pipeline

`queue.pipeline` is cleared unless one of its entries equals a live run id. A dead run with a result does not advance the pipeline. The updated queue is saved with `save_queue`.

`live_runs` is the set of run ids whose locks were still held. Callers use it to decide whether the checkout is busy and as the initial input to `start_supervision_thread` (see `tasks/desk-supervision.md`). This module does not start that thread itself.

## Tests

`tests/test_desk.py` exercises adoption with real temp files under a fake `desk_dir`:

| Test | What it covers |
|------|----------------|
| `test_adopt_runs_classifies_live_result_and_crash` | Live registration with run lock held in a **background thread** (`_hold_run_lock_thread`); dead run with `outcome=completed` result → row `completed`; dead run with no result → `crashed` (`no result` in `last_event`); corrupt registration JSON logged and skipped (`caplog`); untouched `setup`/`waiting` → `stopped`; pipeline cleared when no live id is listed. |
| `test_adopt_runs_keeps_pipeline_when_live_run_is_listed` | Pipeline preserved when the live run id is an entry in `queue.pipeline`. |

Checkout and subprocess lock coverage uses `_hold_run_lock` (separate process) elsewhere in the same module; adoption tests use the thread helper so liveness is “held by another thread” within one process.
