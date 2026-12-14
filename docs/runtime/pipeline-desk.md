# Pipeline desk (operator surface)

On **Windows**, bare `cyclopsctl` (no subcommand) opens the **pipeline desk**: a Rich TUI that supervises one or more phase pipelines (PRD/tag rows), adopts in-flight `run` / `launch` children, and can stop or restart work without editing the task queue by hand. Elsewhere, or whenever argv is non-empty, behavior is unchanged (`cyclopsctl` → `launch`). See `docs/cli/desk-bare-entry.md` for dispatch order.

Product background: `docs/archive/prd-pipeline-desk.md`. Implementation details: `docs/tasks/desk-queue.md`, `docs/tasks/desk-tui.md`, `docs/tasks/desk-run.md`, `docs/tasks/desk-restart.md`.

## When the desk is used

| Path | Behavior |
|------|----------|
| `cyclopsctl` with empty argv (Windows, TTY) | Open or attach to the desk (`run_desk` / `ensure_desk_running`), including an empty queue. No `cyclopsctl.toml`: ask, then write init files without a PRD parse |
| Interactive `cyclopsctl run` / `launch` (Windows, desk integration on) | Run registers under `.cyclopsctl/desk/runs/`, writes a terminal result, optional auto-start of the desk process |
| CI, scripts, `--dry-run`, non-Windows | No desk files, no spawn (see **Opt-out** below) |

Runs started from the desk TUI (`s` / `g`) spawn phase windows; the desk watches crashes and applies restart policy.

## On-disk layout

```text
.cyclopsctl/desk/
  desk.lock          # desk process liveness (via tasks.lock on anchor "desk")
  desk.json          # informational pid (not used for liveness)
  queue.json         # orchestrator rows + manual_runs (schema version 1)
  runs/
    <run-id>.lock
    <run-id>.json    # one-shot registration
  results/
    <run-id>.json    # terminal outcome (write-once)
  stop/
    <run-id>         # presence requests cooperative interrupt (polled ~1s)
```

The desk is the only component that removes a run’s registration, lock, result, and stop files after it applies the outcome.

## Queue file (`queue.json`)

Single file, atomic writes. When missing, loaders treat the queue as empty version **1**.

| Top-level field | Role |
|-----------------|------|
| `version` | Must be `1` |
| `pipeline` | Ordered row ids currently in flight |
| `rows` | Orchestrator queue rows (selectable in the TUI) |
| `manual_runs` | Operator-started runs (bookkeeping lines, not cursor rows) |

Each **row** includes: `id`, `kind`, `status`, `title` (phase tag), `prd`, `prd_sha256`, `tag`, `composer_tier`, `grok_tier`, `fable_enabled`, `cycles` (positive integer or `"all"`), `run_id`, `done_at_start`, `restarts_used`, `last_event`.

## Row statuses

| Status | Typical meaning |
|--------|------------------|
| `queued` | Ready to start; selectable for `g` |
| `setup` | Windowless tag preparation before first `run` |
| `running` | Child `run` active |
| `waiting` | Outcome received; desk may restart or complete |
| `completed` | No remaining cycles / tag drained |
| `partial` | Stopped with runnable tasks still on the tag |
| `needs_operator` | Exit 3–6 style stop; human remediation |
| `stopped` | Cooperative stop (Ctrl+C, stop file, or close window) |
| `skipped` | Operator skipped (`k`); excluded from `start-all` until restored |
| `failed` | Non-operator failure |
| `crashed` | Restart limit or rapid replacement death |

Colours and TUI columns: `docs/tasks/desk-tui.md`.

### Upgrade-available banner

On initialized repositories (native `tasks.json` and/or `.cyclopsctl/project.json` present), the desk renders a **yellow** line directly under the header when `assess_project_upgrade` reports a newer layout than this install, pending file migrations, or a metadata-only stamp (`Project metadata needs stamp …`). Uninitialized desks and fully current projects show no banner. The helper lazy-imports `cyclopsctl.upgrade` so minimal desk fixtures stay unchanged. See `docs/tasks/desk-upgrade-notice.md` and `docs/cli/upgrade-cli.md`.

## TUI keys (Windows)

| Key | Action |
|-----|--------|
| Up / Down / `j` | Move cursor |
| Space | Toggle multi-select when status allows |
| `a` | Add row (prompts for PRD, tag, routing, cycles) |
| `d` | Delete row (refused while `setup` / `running` / `waiting`) |
| `s` | **Start-all:** first unfinished orchestrator row through the rest of the queue (strict sequential; see below) |
| `g` | Start selected rows |
| `k` | Skip or restore the cursor row (`skipped` ↔ `queued`) |
| `x` | Stop current row’s run (stop file + interrupt path) |
| `R` | Reload desk code from disk when the checkout is idle |
| `q` | Quit desk |

Footer reminder: stop via `x`, Ctrl+C in the phase console, or closing that window.

Detail: `docs/tasks/desk-tui.md`, `docs/tasks/desk-start-all.md`.

## Strict sequential `start-all` and skip

`s` (`enqueue_start_all` in `desk_session.py`) does **not** start arbitrary selected rows. It finds the first orchestrator row whose status is not `completed` or `skipped`:

| Leading row | Behaviour |
|-------------|-----------|
| `queued`, `failed`, `crashed`, or `partial` | `queue.pipeline` becomes that row plus every later orchestrator row that is not `completed` or `skipped`; restart counters on chosen rows reset |
| `stopped` or `needs_operator` | **No start.** `last_notice` tells you to resume with `g` on that row or skip it with `k` |
| none (all done or skipped) | `last_notice`: all phases completed or skipped |

`k` (`enqueue_toggle_skip`) toggles skip on restartable rows; it refuses `setup`, `running`, `waiting`, and `completed`.

## Stale code and idle reload

The session snapshots mtimes for editable desk modules (`desk.py`, `desk_queue.py`, `desk_run.py`, `desk_session.py`, `desk_tui.py`, `failure_recovery.py`) at most every **5s**. When they change, the TUI shows a yellow notice to press **`R`** once idle. `reload_if_idle` re-execs `python -m cyclopsctl.desk` or calls an injected reload function; while a run is active it returns `checkout is busy` and does not reload.

## Restart policy (summary)

When a row ends with a restartable outcome and cycles remain:

- **Remaining cycles:** integer rows use `cycles_requested - (done_now - done_at_start)`; `"all"` rows use runnable task count on the tag.
- **Argv tweaks:** drop `--fresh` and `--task-id`, set `--cycles` to remaining, add `--resume` if missing, and preserve the row's routing flags (`--composer-tier`, `--grok-tier`, `--no-fable`) via shared `build_row_run_argv`.
- **Persisted state:** `restarts_used`, `restart_done_seen`, `immediate_deaths`, `last_failure_fingerprint`, and `last_spawn_at` live on each `Row` / `ManualRun` in `queue.json` and survive desk reloads (`docs/tasks/desk-restart.md`).
- **Circuit breakers:** at most **`[desk] max_restarts_without_progress`** (default **3**) restarts without growth in `done` on the tag; **two** replacement deaths within **15s** of spawn → `crashed`; **two consecutive identical non-empty `failure_fingerprint` values** without `done` growth → `failed` (`repeated failure fingerprint`).
- **Recoverable failures:** `failure_recovery.recover_failed_run` restarts path breaches (after restoring paths the task introduced while respecting `run_start_porcelain` recorded in `desk_dir/runs/<run-id>.json` so pre-existing dirty files are never reverted), worktree path breaches, and parallel batches that stopped early. Other failures stay `failed`. The task `paths` list is not edited. See `docs/tasks/path-breach-repair.md`.
- **Native crash → plain:** missing-result crashes with Windows exit `0xC0000005` / `0xC0000409` or a fresh `.cyclopsctl/logs/crash.log` append after spawn cause the replacement argv to include `--plain` when `[desk] plain_on_native_crash = true`.
- **Restart context:** before spawning a replacement child, the desk writes `.cyclopsctl/desk/restart-context/<new-run-id>.json` (`previous_run_id`, `attempt`, `failure_class`, `task_id`, `native_crash`, …). The child run prints a resume banner and deletes the file after load (`docs/runtime/cycle-recovery.md`).

Full rules: `docs/tasks/desk-restart.md`.

## Stopping a phase run

Three paths converge on the same cooperative interrupt (exit **130**, `outcome=stopped` when desk integration is on):

1. **Ctrl+C** in the phase window — first signal writes `results/<run-id>.json` before cancel/cleanup (`docs/runtime/graceful-interrupt.md`).
2. **Stop file** — desk or operator creates `.cyclopsctl/desk/stop/<run-id>`; `start_stop_watcher` polls and raises SIGINT once.
3. **Close console (Windows)** — `CTRL_CLOSE_EVENT` writes `stopped` via `write_result_once` if no result exists yet; does not replace an existing `completed` result.

Desk key **`x`** creates the stop file for the row’s `run_id`.

## Platform notes

| Topic | Windows | macOS / Linux |
|-------|---------|----------------|
| Bare `cyclopsctl` | Pipeline desk when TTY. New folder asks to initialize first | `launch` |
| Desk TUI key input | `msvcrt` polling | Stub (no keys until wired) |
| Run ↔ desk registration | When integration switch is on | Always off |
| `ensure_desk_running` | Minimized `python -m cyclopsctl.desk` | No-op |

## Opt-out (no desk files, no desk spawn)

Desk integration for **`run` / `launch`** is off when **any** of:

- Not `win32`
- `--dry-run`
- `CYCLOPSCTL_NO_DESK=1`
- `[desk] auto_start = false` in `cyclopsctl.toml`
- stdin or stdout not a TTY (unless `CYCLOPSCTL_DESK_RUN_ID` is set for a desk child)

`tests/conftest.py` sets `CYCLOPSCTL_NO_DESK=1` so pytest never opens desk consoles.

Configuration reference: `docs/setup/desk-config.md`, `docs/setup/cli-configuration.md` (**Pipeline desk** section).

## Related CLI

```bash
# Windows interactive desk (same as bare cyclopsctl)
cyclopsctl
python -m cyclopsctl.desk --project-root /path/to/project
```

Launch and routing still use `cyclopsctl launch` on every platform when you pass subcommands or flags (`cyclopsctl --cycles 3` normalizes to `cyclopsctl launch --cycles 3`).