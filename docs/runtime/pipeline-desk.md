# Pipeline desk (operator surface)

On **Windows**, bare `cyclopsctl` (no subcommand) opens the **pipeline desk**: a Rich TUI that supervises one or more phase pipelines (PRD/tag rows), adopts in-flight `run` / `launch` children, and can stop or restart work without editing the task queue by hand. Elsewhere, or whenever argv is non-empty, behavior is unchanged (`cyclopsctl` → `launch`). See `docs/cli/desk-bare-entry.md` for dispatch order.

Product background: `docs/archive/prd-pipeline-desk.md`. Implementation details: `docs/tasks/desk-queue.md`, `docs/tasks/desk-tui.md`, `docs/tasks/desk-run.md`, `docs/tasks/desk-restart.md`.

## When the desk is used

| Path | Behavior |
|------|----------|
| `cyclopsctl` with empty argv (Windows, TTY, initialized project) | Open or attach to the desk (`run_desk` / `ensure_desk_running`) |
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
| `failed` | Non-operator failure |
| `crashed` | Restart limit or rapid replacement death |

Colours and TUI columns: `docs/tasks/desk-tui.md`.

## TUI keys (Windows)

| Key | Action |
|-----|--------|
| Up / Down / `k` / `j` | Move cursor |
| Space | Toggle multi-select when status allows |
| `a` | Add row (prompts for PRD, tag, routing, cycles) |
| `d` | Delete row (refused while `setup` / `running` / `waiting`) |
| `s` | Start all `queued` rows |
| `g` | Start selected rows |
| `x` | Stop current row’s run (stop file + interrupt path) |
| `q` | Quit desk |

Footer reminder: stop via `x`, Ctrl+C in the phase console, or closing that window.

## Restart policy (summary)

When a row ends with a restartable outcome and cycles remain:

- **Remaining cycles:** integer rows use `cycles_requested - (done_now - done_at_start)`; `"all"` rows use runnable task count on the tag.
- **Argv tweaks:** drop `--fresh` and `--task-id`, set `--cycles` to remaining, add `--resume` if missing.
- **Caps:** at most **3** restarts without growth in `done` count on the tag; two replacement deaths within **15s** of spawn → `crashed`.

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
| Bare `cyclopsctl` | Pipeline desk when TTY + initialized | `launch` |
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
# Windows interactive desk (same as bare cyclopsctl when initialized)
cyclopsctl
python -m cyclopsctl.desk --project-root /path/to/project
```

Launch and routing still use `cyclopsctl launch` on every platform when you pass subcommands or flags (`cyclopsctl --cycles 3` normalizes to `cyclopsctl launch --cycles 3`).