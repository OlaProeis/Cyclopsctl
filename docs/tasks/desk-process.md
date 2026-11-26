# Desk process bootstrap

The pipeline desk is a long-lived supervisor process started as `python -m cyclopsctl.desk --project-root <root>` (see `desk_run.ensure_desk_running` and `docs/archive/prd-pipeline-desk.md`). `desk.py` holds the lock for the desk lifetime, writes informational `desk.json`, loads the queue, adopts leftover runs, and leaves full supervision wiring and the TUI as placeholders.

## Layout

```text
.cyclopsctl/desk/
  desk          # anchor for tasks.lock → sidecar desk.lock (liveness; not desk.json)
  desk.json     # pid, project_root, started_at (informational only)
  queue.json    # loaded at startup; never deleted by the desk on shutdown
```

## Module

`src/cyclopsctl/desk.py` — import boundary: no `cursor_sdk`, `loop`, `runner`, `session`, or `sdk_bridge` at import time (local `task_status_is_runnable` instead of `task_selection`). Regression: `docs/testing/desk-import-boundary-tests.md`.

| API | Purpose |
|-----|---------|
| `desk_dir_for` / `desk_lock_anchor` | Resolve `.cyclopsctl/desk` and the `desk` lock anchor (same path as `desk_run._desk_liveness_anchor`) |
| `desk_json_path` / `write_desk_json` | Atomic `desk.json` with current pid and UTC `started_at` |
| `run_desk` | Acquire lock, bootstrap, call stubs, wait until shutdown, release lock |
| `main` | CLI: `--project-root` (required); hidden `--shutdown-when-missing` for tests |
| `adopt_runs` / `stub_run_adoption` | Classify `runs/*.json` and update the queue (see `tasks/desk-adoption.md`) |
| `start_supervision_thread` | Daemon thread watching live runs; enqueues `(run_id, result)` (see `tasks/desk-supervision.md`) |
| `stub_run_supervision` / `stub_run_tui` | `stub_run_supervision` is still a no-op until the TUI wires the thread; Rich TUI placeholder |

## Startup sequence

1. Non-blocking `try_lock(desk_dir / "desk")`. On failure: print `desk already running` to stderr and exit **1**.
2. Write `desk.json` via `state.write_atomic`.
3. `load_queue(desk_dir)`. On `DeskQueueCorruptError`: print the error (path in message) and exit **1**; lock is still released in `finally`.
4. Ensure `.cyclopsctl/logs/` exists.
5. Adopt runs (`adopt_runs`), then invoke the supervision and TUI stubs.
6. Block until shutdown: `stop_event` (in-process), `--shutdown-when-missing` (test harness), or indefinitely for a real desk (TUI in a later task).

## Shutdown

On exit, `release_lock` on the desk anchor only. The desk does not signal phase child processes and does not delete `queue.json`.

## Related

- `tasks/desk-adoption.md` — startup classification of `runs/` and queue updates
- `tasks/desk-queue.md` — `queue.json` schema and `load_queue`
- `tasks/desk-run.md` — run registration and `ensure_desk_running` spawn of this module
- `tasks/task-lock.md` — non-blocking lock primitives

## Tests

`tests/test_desk.py` — `desk.json` fields, stub calls, corrupt queue exit and lock release, shutdown releases lock, subprocess double-start blocked while lock held, logs directory creation, and `adopt_runs` (see `tasks/desk-adoption.md`).