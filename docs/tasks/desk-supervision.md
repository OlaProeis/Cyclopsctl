# Desk supervision thread

The pipeline desk watches each live run in a background daemon thread and enqueues an outcome when the run ends. `apply_outcome` (`docs/tasks/desk-outcome.md`) applies that event. Restart spawning and wiring into `run_desk` stay separate until the TUI event loop lands.

## API

`start_supervision_thread(desk_dir, live_runs, event_queue, process_watcher=None) -> threading.Thread`

| Argument | Role |
|----------|------|
| `desk_dir` | `.cyclopsctl/desk` |
| `live_runs` | `run_id` → registration dict (same shape as `adopt_runs` returns) |
| `event_queue` | `queue.Queue` receiving `(run_id, DeskRunResult \| None)` |
| `process_watcher` | Optional `(argv: list[str]) -> handle` for tests and desk-spawned children |

The thread is `daemon=True` and named `cyclopsctl-desk-supervision`.

## Watch modes

Each tracked run uses one path at startup:

1. **Process handle** — registration includes `process_handle`, or `process_watcher` is called with `argv` and returns a handle. The loop polls `handle.poll()` until it is non-`None` (desk-spawned children, including the gap before the run lock is taken).
2. **Run lock** — no handle. Non-blocking `try_lock` on `runs/<run-id>` every **2 s**. If the lock can be acquired, the run is dead; the lock is released immediately.

Handle polling uses a short sleep (~50 ms) between passes when any handle watch is active. Lock-only watches sleep up to 2 s between passes.

## End of run

When a run is considered ended:

1. Read `results/<run-id>.json` if present into `DeskRunResult` (typed dict mirroring the result file).
2. Missing file → enqueue `None`.
3. Unreadable or non-object JSON → log once to `.cyclopsctl/logs/desk.log` and enqueue `None`.
4. Put `(run_id, result_or_none)` on `event_queue` and remove the run from the tracked set.

Per-run exceptions during watch, read, or enqueue are logged to `desk.log` with a stack trace; other runs keep being watched.

## Logging

Supervision uses a dedicated logger `cyclopsctl.desk.supervision:<desk_dir>` with a single `FileHandler` on `.cyclopsctl/logs/desk.log` (created under `.cyclopsctl/logs/`).

## Related

- `tasks/desk-outcome.md` — applies the enqueued `(run_id, result)` event
- `tasks/desk-adoption.md` — builds `live_runs` at startup
- `tasks/desk-process.md` — `run_desk` bootstrap; `stub_run_supervision` placeholder until full wiring
- `tasks/desk-run.md` — registration, run lock, and result files

## Tests

`tests/test_desk.py` — injected `process_watcher` whose handle’s `poll()` returns `0` immediately; events asserted with `threading.Event` and queue polling (no wall-clock sleep in assertions). Cases: parsed result, no result file, and an exception on one run’s `poll()` does not block the second run. Full matrix and supervision→`apply_outcome` integration: `testing/desk-outcome-supervision-tests.md`.