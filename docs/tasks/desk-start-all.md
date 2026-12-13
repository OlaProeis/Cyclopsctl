# Desk start-all gating, skip, and idle reload

`DeskSession` in `desk_session.py` starts the queue in order, toggles skip, and notices when editable desk modules change on disk. Keybindings and the reload banner stay in the TUI.

## Start-all

`s` (`enqueue_start_all`) looks at the first orchestrator row whose status is not `completed` or `skipped`.

| Leading row | Result |
|-------------|--------|
| None | `last_notice` is `All queued phases are completed or skipped.` The pipeline is unchanged. |
| `queued`, `failed`, `crashed`, or `partial` | `queue.pipeline` is that row plus every later orchestrator row that is not `completed` or `skipped`. Chosen rows reset `restarts_used`, `restart_done_seen`, `immediate_deaths`, and `last_failure_fingerprint`. |
| `stopped` or `needs_operator` | No pipeline change. `last_notice` is `Row #<index> (<tag>) is <status>; press g on it to resume, or k to skip it.` Index is 1-based in `queue.rows`. |

A busy checkout still ignores the command before that decision. Selection start (`g`) is unchanged.

## Skip

`enqueue_toggle_skip` refuses `setup`, `running`, `waiting`, and `completed` (`last_notice`: `cannot skip row while <status>`). `queued`, `failed`, `crashed`, `partial`, `stopped`, and `needs_operator` become `skipped` with `last_event` `skipped by operator`. `skipped` returns to `queued` with `last_event` `restored to queue`.

## Stale code and reload

`__init__` snapshots `(path, mtime_ns, size)` for `desk.py`, `desk_queue.py`, `desk_run.py`, `desk_session.py`, `desk_tui.py`, and `failure_recovery.py`. `code_changed_on_disk()` re-stats at most once every 5 seconds.

`reload_if_idle()` returns `checkout is busy` while the session is busy. When idle it releases `desk.lock` and calls the injected `reload_fn`, or re-execs `python -m cyclopsctl.desk --project-root <root>`.

Pipeline setup callbacks return `SetupOutcome` (`ok`, `deferred`, `failed`). They do not attach extra attributes to queue records. Restart request lists created by `desk.py` are cleared in place.

## Tests

`tests/test_desk_session.py` covers sequential start-all, skip transitions and refusals, the 5-second mtime throttle, and idle versus busy reload.
