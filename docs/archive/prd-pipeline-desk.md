# PRD: Pipeline desk

## Overview

Add a **pipeline desk**: one long-lived process per project that queues phases and watches them. The operator opens it with bare `cyclopsctl` and gets a Rich terminal UI (the same kind of console UI as the existing cycle dashboard, not a graphical app). From that screen they queue PRDs, choose routing for each one, and start the whole queue or a subset.

`cyclopsctl run`, and a `cyclopsctl launch` that reaches a run, also make sure the desk for that project is up so it can see the run finish, stop, or crash. The desk is a different process from the run. A phase that runs out of memory, aborts, or loses its bridge does not exit the desk.

This document is a **phase PRD**. It does not replace `docs/prd.md`. Implement it later with `cyclopsctl launch --prd docs/prd-pipeline-desk.md` on a new tag. Do not implement it as part of writing this file.

Two other phase PRDs change what happens **inside** a run: `docs/prd-math.md` (phase gates and replanning) and `docs/prd-cloud-executor.md` (tasks carried out by a remote executor). The desk does not implement either. It meets them only through a run's exit code and result file (see Run files and When a row's run ends), and this document works whether or not they are implemented.

## Problem

A multi-phase project is a sequence of PRDs. Today each phase is a separate manual `cyclopsctl launch --prd …`: pick a tag, pick Composer and Grok tiers, pick whether Fable is allowed, wait until that tag's queue is done, then start the next file. Nothing starts the next PRD, and nothing is still alive if the `cyclopsctl` process itself disappears.

Crashes of that process (access violation, abort, the Windows OOM killer, a kill that never reaches the Python interrupt handler) leave `.cyclopsctl/state.json` as `running` with a dead pid. The next `cyclopsctl run` already recovers that record and continues the `in-progress` task. What is missing is a process that is still there to start that next run.

The run loop already retries a dead bridge twice, waits for memory headroom, then exits on purpose. When a memory cap is configured, the SDK bridge and its `cargo` / `rustc` children also die inside a Windows Job Object without killing `cyclopsctl`. The desk must not treat that inner retry as its job. It watches the **cyclopsctl run process**.

## Goals

- Bare `cyclopsctl` (no arguments) opens the desk TUI for the project in the current directory.
- `cyclopsctl run`, and a `launch` that reaches a run, keep working as they do today, and also ensure the desk is running and watching that run.
- The desk survives a crash, a console-close, or a Ctrl+C in a phase window.
- The desk restarts a run only when it saw that run die without shutting itself down. It does not restart a stop the operator asked for.
- Several PRDs can be queued, each with its own phase name and routing, and run in order on this checkout, all of them or a chosen subset.
- One desk per project root. Two projects do not share a desk or a queue.
- At most one run per checkout is ever started by the desk.

## Non-goals

- Changing the flags, prompts, or exit codes of `run`, `launch`, `init`, `bootstrap`, `doctor`, `check`, `status`, `models`, `analyze-complexity`, `tasks`, or `memory`, beyond what this document states.
- A new user-facing subcommand. Two internal module entry points are added (`python -m cyclopsctl.desk`, `python -m cyclopsctl.desk_setup`). They do not appear in `cyclopsctl --help`.
- A second restart loop inside the phase window. The desk is the only process that starts a replacement run.
- Running two phases at once on the same checkout.
- A web UI, a system service, a headless supervisor, or a desk that starts an SDK bridge or an agent.
- Surviving a reboot or a logoff. Nothing starts the desk after a reboot; the next bare `cyclopsctl`, `run`, or `launch` does.
- A desk on Linux or macOS. This phase is Windows-only (see Platform and opt-out).
- A review gate between parsing a PRD and running its tasks. A row runs what the parse produced. An operator who wants to review first runs `cyclopsctl launch --prd …` by hand, then queues a row on that existing tag.
- Replacing model routing. Each task in a phase still gets its model from the complexity score. The queue only stores the tiers launch already asks for.
- Editing `docs/prd.md`, handover templates, or the task-store schema.
- Rows that are not a `cyclopsctl run`. Work for a remote executor is a task inside a queue (`docs/prd-cloud-executor.md`), not a desk row.
- Deciding a phase gate, reopening one, or fixing a held task. Those are operator commands (`docs/prd-math.md`, `docs/prd-cloud-executor.md`). The desk shows that a row needs them and waits.

## Users

The operator is the same person who already runs `cyclopsctl` on a Windows machine, often from an IDE terminal, and who stops a run by closing its console or pressing Ctrl+C. They have several phase PRDs for one repo and want those phases ordered and watched.

## Platform and opt-out

The desk exists on Windows only. On other platforms bare `cyclopsctl` is normalized to `launch`, which is what the documentation has always promised, and `run` and `launch` do nothing desk-related.

**Desk integration** is the run-side behavior in this document: ensuring the desk, registering, writing a result, and listening for a stop request. It is **on** for a `run` when all of these hold:

- The platform is Windows.
- The run is not `--dry-run`.
- The environment variable `CYCLOPSCTL_NO_DESK` is not `1`.
- `[desk] auto_start` in `cyclopsctl.toml` is not `false` (default `true`).
- stdin and stdout are both a TTY.

A run the desk spawned itself (it carries `CYCLOPSCTL_DESK_RUN_ID`) always has integration on; the last two conditions do not apply to it.

When integration is off, the run creates no file under `.cyclopsctl/desk/`, starts no thread, and spawns nothing. `tests/conftest.py` sets `CYCLOPSCTL_NO_DESK=1` for every test so the existing suite never opens a console window. Scripts and CI runs have no TTY and are therefore untouched.

```toml
[desk]
auto_start = true
```

Add that block, commented, to `cyclopsctl.toml.example`.

## Command contract

**Entry-point fix (in scope).** `cli._normalize_argv` is meant to rewrite an empty argument list to `launch`, and a first token that is not a known subcommand to `launch …`. Today that never happens from the shell: the console script calls `main()` with `argv=None`, `_normalize_argv(None)` returns `None`, and argparse reports "the following arguments are required: command" (exit 2). It only works when a caller passes a list, as the tests do. This phase makes `main` resolve `argv = sys.argv[1:]` when `argv` is `None`, **before** normalization, so the shell and `main([...])` behave the same. `memory` is added to `_KNOWN_COMMANDS`; without it the fix would turn `cyclopsctl memory add …`, which the handover templates tell agents to run, into `launch memory add …`.

The bare-argv check lives in `main`, after `argv` is resolved and before normalization. `_normalize_argv` itself keeps returning `["launch"]` for an empty list, so its existing test stays valid and non-Windows platforms keep the launcher default.

After this phase:

| Invocation | Behavior |
|---|---|
| `cyclopsctl` | On Windows, open the desk (rules below) instead of `launch`. Elsewhere, `launch`. |
| `cyclopsctl --help`, `--version`, `-V`, `-h` | Unchanged. |
| `cyclopsctl --cycles 3` and any other non-empty argv whose first token is not a known subcommand | Normalized to `launch …`, now also from the shell. |
| `cyclopsctl launch …` | Unchanged interactive or flagged launch. Desk integration happens inside the run it dispatches. |
| `cyclopsctl run …` | Unchanged run, plus desk integration when it is on. |
| `init`, `bootstrap`, `doctor`, `check`, `status`, `models`, `analyze-complexity`, `tasks`, `memory` | Unchanged. They do not start the desk and are not watched. |

Bare `cyclopsctl`, in this order:

1. Not Windows: continue as `launch`.
2. stdin or stdout is not a TTY: one line saying the desk needs a terminal, exit **2**. It does not start a run.
3. The project in the current directory is not initialized (`is_project_initialized_for_launch`): the existing init-required message, exit **1**.
4. That project's desk is already alive: print its pid, exit **0**. No second desk.
5. The terminal is an IDE terminal (`console.ide_terminal_name()` is not `None`): spawn the desk in its own console window, print its pid, exit **0**. A desk inside an IDE terminal would freeze with the IDE, which is the failure `console.py` already documents.
6. Otherwise: run the desk in this console.

If the desk process cannot be started from a `run`, the run logs a warning and continues. A desk failure must not turn a working run into a failed command.

## Process model

Three roles. Only the first and third are new.

1. **Desk**: one process per project root, in its own console and process group. It draws the queue, spawns children, and waits. It never starts an SDK bridge or an agent and never calls `run_cycles`. It is not a member of a phase's Job Object, and phases are not members of a job the desk owns. Closing the desk, or the desk crashing, does not kill phase processes. Closing a phase window does not kill the desk.
2. **Phase process**: today's `cyclopsctl run`, in the console that command already uses. IDE `launch --console auto` still opens the run's own window and still detaches on Ctrl+C in the IDE terminal. That window is the phase, not the desk.
3. **Setup child**: a short-lived, windowless child of the desk that prepares a tag for a row (see Running an orchestrator row).

Supervision ends when the desk exits (`q`, or its window is closed). Phases keep running. Nothing advances the pipeline or restarts a crash until a desk is started again.

### Import boundary

`desk.py`, `desk_queue.py`, `desk_tui.py`, and `desk_run.py` must not import `cursor_sdk`, `loop`, `runner`, `session`, or `sdk_bridge`, directly or through another module. If a helper they need lives in such a module, move the helper to a light module (for example the memory-headroom constants and wait move from `loop.py` to `host.py`, and `loop.py` imports them from there). A test imports `cyclopsctl.desk` in a fresh interpreter and asserts `cursor_sdk` is not in `sys.modules`.

The desk a `run` spawns is started as `python -m cyclopsctl.desk --project-root <root>`, which never touches `cli.py`. Bare `cyclopsctl` in a standalone terminal reaches the desk through `cli.py`, whose own imports are already loaded; that is accepted, because the desk still starts no bridge.

### Run identity and liveness

Pids are not identity. They are reused, and a spawned pid can be a launcher shim rather than the Python process. Every run that has desk integration on gets a **run id** (a fresh UUID hex string):

- A run the desk spawns receives it in `CYCLOPSCTL_DESK_RUN_ID`, together with `CYCLOPSCTL_DESK_DIR` (the absolute path of `.cyclopsctl/desk`).
- A run the operator starts generates its own after its config has loaded.

All per-run files are keyed by run id. Liveness is an OS file lock, not a pid:

- The **desk** holds an exclusive lock on `.cyclopsctl/desk/desk.lock` for its whole life. "The desk is alive" means that lock cannot be acquired.
- A **run** holds an exclusive lock on `.cyclopsctl/desk/runs/<run-id>.lock` from registration until the process ends. "The run is live" means that lock cannot be acquired.

The OS releases both on any kind of death. Reuse the non-blocking lock primitives in `tasks/lock.py` (make them importable; do not copy them).

For a child it spawned, the desk also treats the run as live from spawn until the child's process handle signals exit. That covers the moment before the child takes its lock.

### How a run registers

Inside `cli._run_command` only. `launch` always reaches `_run_command`, either in-process or through the new-console child, so a second hook in `launch` would register the same run twice.

When integration is on, after the run config has loaded and before the bridge starts:

1. Take the run lock.
2. Write the registration file (see Run files).
3. If the desk lock is free, spawn the desk: `python -m cyclopsctl.desk --project-root <root>`, new console, new process group, window minimized and not activated. Do not wait for it. Registration is a file, and the desk reads it when it comes up.
4. Start the stop watcher and install the console-close handler (see Restart and stop policy).
5. Continue the command in the console it was already going to use. Do not re-exec the run under the desk, and do not move it to a different window beyond today's `--console` behavior.

A `launch` that exits before a run (operator cancels, doctor action, models action, non-TTY exit 2) never reaches `_run_command`, registers nothing, and starts no desk.

The desk is the only process that removes run files. It removes a run's registration, lock, result, and stop files after it has applied the outcome and logged it.

### Adoption at desk startup

On startup the desk reads `queue.json` and every registration under `runs/`. It **never spawns anything on its own at startup**.

- A run whose lock is held is live. The desk watches it. If it belongs to a row that is part of a pipeline, the pipeline continues when it completes.
- A run that is not live and has a result file: the desk applies the result to the row status, but does not advance the pipeline. The pipeline is cleared.
- A run that is not live and has no result: the desk did not see it die. Mark it `crashed`, do not restart it, clear the pipeline.
- A row left in `setup` or `waiting` becomes `stopped` with a `last_event` saying the desk restarted. The pipeline is cleared.

`doctor` and `status` stay read-only. Adoption is the desk's job.

### Checkout rule

The checkout is **busy** while any run is live, whether it is a row or a run the operator typed. The desk never spawns a run (start, advance, restart) while the checkout is busy. `s` and `g` refuse and say which run is live. A pending advance or restart puts the row in `waiting` until the checkout is free.

The desk does not block a `run` the operator starts by hand while a row is running; that would change `run`. It shows the second run with a warning.

## Desk TUI

Rich, in the desk's console, in the style of the existing dashboard. It shows one row per queued item, and one line per run that was started from `run` / `launch` and is not a queue row.

Each row shows: position, phase name, PRD path, routing summary, status, and the latest short event (cycle and phase while a run is live, read from the run's state file).

The existing dashboard is output-only, so key handling is new. Keys are read without Enter using `msvcrt.kbhit()` / `msvcrt.getwch()`, polled by the UI loop. Supervision (watching runs, reading results, restarts, advancing) runs on its own thread and never waits on the UI. An add-row prompt left open overnight must not stall the pipeline.

| Key | Action |
|---|---|
| Up / Down, `k` / `j` | Move the cursor. |
| Space | Toggle whether the cursor row is in the selection. |
| `a` | Add an orchestrator row. |
| `d` | Delete the cursor row. Refuse when it is `setup`, `running`, or `waiting`. |
| `s` | Start every `queued` row, in list order. |
| `g` | Start the selection, in list order. Selected rows may be `queued`, `partial`, `needs_operator`, `stopped`, `failed`, or `crashed`. |
| `x` | Stop: the live run, or the row in `setup` or `waiting`. |
| `q` | Quit the desk. Leave phase processes running. |

`s` and `g` do nothing while the checkout is busy or a pipeline is active.

Adding a row suspends the live display, asks plain line prompts in the style of the launcher's prompts, and resumes. It asks, in order:

1. PRD path. It must exist. Stored relative to the project root when it is inside the project.
2. Phase name. This is the tag (`cyclopsctl tasks tags`). The default is `propose_tag_name` for that PRD. A name is valid when it is non-empty, `slugify_tag_name(name) == name`, and no other row uses it. If the tag already has tasks, say how many and how many are pending, and ask to confirm that the row will **continue that tag without parsing the PRD**.
3. Composer tier: `standard` or `fast`. Default from `[routing]`, the way launch's prompt picks its default.
4. Grok tier: `standard` or `fast`. Default from `[routing]`.
5. Fable on complexity 9–10: yes or no. Yes means "do not pass `--no-fable`"; the project's `[routing]` still applies.
6. Cycles: a positive integer, or **all**. **All** means every runnable task on that tag, not a new CLI flag.

The TUI is redrawn from the queue file. It does not keep a second copy of the truth in memory across a restart of the desk.

## Files

Everything lives under `.cyclopsctl/desk/`, which is gitignored with the rest of `.cyclopsctl/`. JSON files are written with `state.write_atomic`. Each file has exactly one writer.

### Queue (written by the desk)

Path: `.cyclopsctl/desk/queue.json`

```json
{
  "version": 1,
  "pipeline": ["01HZX…"],
  "rows": [
    {
      "id": "01HZX…",
      "kind": "orchestrator",
      "status": "queued",
      "title": "phase-2",
      "prd": "docs/prd-phase-2.md",
      "prd_sha256": null,
      "tag": "phase-2",
      "composer_tier": "standard",
      "grok_tier": "fast",
      "fable_enabled": true,
      "cycles": "all",
      "run_id": null,
      "done_at_start": null,
      "restarts_used": 0,
      "last_event": ""
    }
  ],
  "manual_runs": []
}
```

- `kind` is always `orchestrator` in this phase. A row with an unknown `kind` is shown and cannot be started.
- `status` is one of `queued`, `setup`, `running`, `waiting`, `completed`, `partial`, `needs_operator`, `stopped`, `failed`, `crashed`. `needs_operator` means the run ended on purpose with the queue unfinished and only the operator can move it on: a phase gate is waiting or failed, a phase is stuck, or a task is held.
- `cycles` is a positive integer or the string `"all"`.
- `pipeline` is the ordered list of row ids the last `s` or `g` started and has not yet finished. It is empty when nothing is in flight. It is what lets a restarted desk continue after it adopts a live row.
- `prd_sha256` is set when the full setup for the row has succeeded.
- `done_at_start` is the number of `done` tasks on the tag when the current start (press of `s` or `g`) first spawned a run.
- `manual_runs` holds the desk's own bookkeeping for runs the operator started: `run_id`, `argv`, `cwd`, `tag`, `cycles_requested`, `done_at_start`, `restarts_used`, `status`, `last_event`. They are not rows and cannot be selected. A registration whose run id is not on a row and not already listed here is a new operator run and gets an entry.

Do not put the queue into `state.json`. That file remains the single-run checkpoint `cyclopsctl status` already reads.

### Desk files (written by the desk)

- `.cyclopsctl/desk/desk.lock`: the liveness lock.
- `.cyclopsctl/desk/desk.json`: `pid`, `project_root`, `started_at`. Informational only; it is what bare `cyclopsctl` prints. It is never used to decide whether the desk is alive.
- `.cyclopsctl/desk/stop/<run-id>`: an empty file asking that run to stop.

### Run files (written by the run process)

Registration, written once: `.cyclopsctl/desk/runs/<run-id>.json`

```json
{
  "run_id": "9f2c…",
  "pid": 1234,
  "argv": ["run", "--cycles", "5", "--project-root", "G:/DEV/app"],
  "cwd": "G:/DEV/app",
  "project_root": "G:/DEV/app",
  "tag": "phase-2",
  "cycles_requested": 5,
  "done_at_start": 7,
  "state_file": "G:/DEV/app/.cyclopsctl/state.json",
  "started_at": "2026-11-15T18:00:00Z"
}
```

`argv` is the `run …` argument list as executed, not the `launch …` line that led to it. `pid` is `os.getpid()` and is for display. `state_file` is `null` under `--no-state`.

Result, written **once**: `.cyclopsctl/desk/results/<run-id>.json`

```json
{
  "run_id": "9f2c…",
  "outcome": "completed",
  "exit_code": 0,
  "cycles_finished": 2,
  "cycles_requested": 5,
  "tag": "phase-2",
  "task_id": 14,
  "error_type": "",
  "reason": ""
}
```

`outcome` is `completed`, `needs_operator`, `stopped`, `failed`, or `host_pressure`. `error_type` is the exception class name for `needs_operator`, `failed`, and `host_pressure`, and carries the `AgentRunError` kind when there is one, so a later phase can tell a network outage from a real failure. For `needs_operator`, `reason` is the one-line stop message of the run, which names the gate, phase, or task and the command that moves it on.

The first writer wins. A later write is a silent no-op, and a reader never sees a partial file. Two things write it:

1. **The first stop request** writes `stopped` immediately, before the agent is cancelled or anything is cleaned up. This covers Ctrl+C, a stop file, and the console close event. Because it is written first, the second-Ctrl+C hard exit (`os._exit(130)`) also leaves a `stopped` result.
2. **One wrapper around `cli._run_command`** writes on every other return path. `loop.py` does not write results. Its only change is that `_host_pressure_error` marks the error it builds so the wrapper can recognize it.

| How `_run_command` ends | Outcome |
|---|---|
| Returns 0 | `completed` |
| Returns 3, 4, 5, or 6 | `needs_operator` |
| `RunInterruptedError`, exit 130 | `stopped` |
| The "bridge died twice, host under memory pressure" stop | `host_pressure` |
| Anything else that returns or raises in Python: `ConfigError`, `EnvLoadError`, `PreflightError`, `SdkBridgeError`, `AgentRunError`, the other `KNOWN_RUN_ERRORS`, an unexpected exception | `failed` |

Exit codes 3, 4, and 5 are the gate-waiting, gate-failed, and stuck stops of `docs/prd-math.md`. Exit code 6 is the held-task stop of `docs/prd-cloud-executor.md`. They are not failures: the run did what it could and stopped where an operator has to decide. Until those PRDs are implemented, a run never returns these codes and the row is never used. The wrapper maps the codes; it does not import anything from those features.

A desk-spawned run knows its run id and desk directory from the environment, so the wrapper can write `failed` even when the config never loads. A run the operator typed that fails before registration writes nothing; the desk never knew about it.

A process that is killed, runs out of memory, or aborts writes no result. A missing result for a run that is no longer live is how the desk tells a crash from a stop.

**A result is terminal.** The desk acts on it as soon as it appears and does not wait for the process to exit. A run in a window `launch` opened pauses on "Press Enter to close this window" after it finishes; that pause must not hold up the pipeline, and closing that window afterwards must not turn `completed` into `stopped`. Write-once is what guarantees the second part.

## Running an orchestrator row

The desk never parses a PRD in-process. Setup and the run are child processes.

### Setup child

`launch --action bootstrap` cannot do this job: it reads `--from-prd`, ignores `--prd`, and never creates or switches a tag. The new-tag pipeline lives inside `project_setup.handle_launch_prd_change`, behind PRD-change detection that compares against a single project-wide `last-parsed-prd.json`. That comparison is wrong for a queue: after another row has run, an earlier row's PRD looks "changed" and would be parsed again over its own tag, resetting `done` statuses.

So the desk runs an internal entry point, with no window and its output appended to `.cyclopsctl/logs/desk-setup-<row-id>.log`:

```text
python -m cyclopsctl.desk_setup --project-root <root> --prd <path> --tag <name>
```

Extract the steps in the body of `handle_launch_prd_change` (add-tag, use-tag, parse-prd, analyze-complexity, non-forcing workflow refresh, handover sync, last-parsed record) into one function that both `launch` and `desk_setup` call. `launch` behavior does not change. `desk_setup` does not use `prd_source_changed`. It decides from the tag alone:

- **The tag has no tasks** (absent or empty): run the full sequence. The bootstrap model comes from `[tasks]` in `cyclopsctl.toml`, non-interactively. This mode starts an SDK bridge inside the setup child.
- **The tag has tasks**: never parse. Switch to the tag, run analyze-complexity only if the tag still has unscored tasks (`tag_has_unscored_tasks`), and sync the handover. This makes setup safe to repeat after it was interrupted between parse and analyze, and it is what points `current-handover-prompt.md` back at this tag after another row has run.

Setup runs once per start (press of `s` or `g`), before the first run child. It is not repeated for a restart.

Exit 0 means ready. After a full setup the desk records `prd_sha256` on the row. If the tag has tasks and the PRD file no longer matches a recorded `prd_sha256`, the row still runs; its `last_event` says the PRD changed after it was parsed and was not parsed again.

Non-zero: row `failed`, pipeline stops, desk stays up. The desk does not delete tags.

### Run child

After setup, in a new console:

```text
python -m cyclopsctl run --cycles <n> --tag <name> --resume --project-root <root>
  --composer-tier <standard|fast> --grok-tier <standard|fast>
  [--no-fable]
```

- `<n>` is the row's integer, or the number of runnable tasks (`pending` or `in-progress`) on the tag when the row says `all`. That count is taken when the child is spawned. A replan can add tasks while the run is going, so an `all` row may need a continuation (see When a row's run ends).
- `--resume` is always passed so tasks already `done` stay done. The desk does not pass `--fresh`.
- The working directory is the project root.
- The window opens without taking focus. A window that grabs the keyboard mid-typing could receive a Ctrl+C meant for something else.
- The child environment is the desk's, minus the variables `_run_in_new_console` already removes (the bridge endpoint variables), minus `console.IDE_ENV_VARIABLES`, minus `CYCLOPSCTL_NO_DESK`; plus `CYCLOPSCTL_DESK_RUN_ID` and `CYCLOPSCTL_DESK_DIR`. `CYCLOPSCTL_OWN_CONSOLE` is **not** set, so the window closes when the run ends instead of waiting for Enter. The summary is in `.cyclopsctl/logs/` and the outcome is on the row.

The desk stores the run id on the row, sets the row to `running`, and watches.

### When a row's run ends

The desk reads the task store for the tag (read-only) and applies:

| What the desk observes | Row status | Then |
|---|---|---|
| Result `completed`, every task on the tag is `done` or `cancelled` | `completed` | Start the next row in the pipeline. |
| Result `completed`, no runnable task left, but tasks remain in another status (`deferred`, `blocked`, `review`) | `partial` | Stop the pipeline. `last_event` gives the count per status. |
| Result `completed`, runnable tasks remain, the row says `all`, and the tag's `done` count grew during this run | `running` | Continue: spawn the run child again with the new runnable count. No setup. Not counted as a restart. |
| Result `completed`, runnable tasks remain, any other case | `partial` | Stop the pipeline. `last_event` says how many tasks remain. |
| Result `needs_operator` | `needs_operator` | Stop the pipeline. `last_event` is the result's `reason`. Never restarted. |
| Result `stopped` | `stopped` | Stop the pipeline. |
| Result `failed` | `failed` | Stop the pipeline. |
| Result `host_pressure` | `waiting` | Restart under the policy below. |
| Run no longer live, no result, and the desk saw it live | `waiting` | Crash. Restart under the policy below. |
| Result file unreadable | | Treat as no result, once, and log that the file was unreadable. |

Advancing only on a finished queue keeps the next PRD from starting on top of an unfinished phase. A queue is finished when every task is `done` or `cancelled`. A `deferred` task is parked, not finished: today a run on such a tag exits 0 and says the queue is empty, and the desk must not take that as completion. An operator who has decided a parked task will never run cancels it.

The continuation exists because `all` is a count taken at spawn time. A run that used every cycle it was given, finished tasks, and still has runnable tasks is healthy; the queue grew under it. Requiring that the `done` count grew stops a run that finishes nothing from being respawned forever.

A `needs_operator` row is started again with `g` after the operator has acted, for example after `cyclopsctl phases decide` or after pushing the commit a held task needs. The desk does not run those commands and does not know whether they were run. If nothing changed, the new run stops the same way and the row returns to `needs_operator`.

When the pipeline stops, the remaining rows stay `queued` and the desk shows why it stopped.

A run the operator typed has no pipeline. Its `completed`, `needs_operator`, `stopped`, and `failed` results are logged and shown; only `host_pressure` and a witnessed crash lead to a restart.

## Restart and stop policy

The desk is the only restarter. It restarts by spawning the run child again. It does not repeat setup.

**Remaining cycles.** Computed from the task store at the moment of the restart, not from `state.json`:

- Row with `all`: the number of runnable tasks on the tag now.
- Integer rows and operator runs: `cycles_requested - (done_now - done_at_start)`.

If the result is zero or less, there is nothing left to do: do not restart, and resolve the row as `completed` or `partial` from the table above.

**Replacement argv.** For a row, the run child command above with the new cycle count. For an operator run, the registered `argv` with exactly these changes, executed with the registered `cwd`:

- `--cycles` set to the remaining count.
- `--fresh` removed. It conflicts with `--resume` and would restart the project.
- `--task-id N` removed. The pinned task may already be done.
- `--resume` added when absent.

The desk makes no other change to it.

**Limits**, per row or operator run:

- At most **3** restarts without progress. `restarts_used` resets to 0 on a new `s` or `g`, and whenever the tag's `done` count has grown since the previous restart. A phase that keeps finishing tasks can be restarted indefinitely; one that keeps dying on the same task stops after three.
- A replacement that dies within **15 seconds** of being spawned counts. After the second such immediate death in a row, stop restarting even if restarts remain. Mark it `crashed`.
- Before a `host_pressure` restart, wait until free physical RAM is back above the fraction the run loop uses (`MEMORY_HEADROOM_MIN_FRACTION`, read through `host.memory_status()`). If that wait exceeds **10 minutes**, mark the row `crashed` and stop the pipeline.
- A restart waits while the checkout is busy.

Exhausting the limits marks the row `crashed` and stops the pipeline.

**Stopping.** `x` writes `.cyclopsctl/desk/stop/<run-id>`. The run process polls for that file once a second on a daemon thread. When it appears, the thread delivers the stop through the same handler Ctrl+C uses, on the main thread (`_thread.interrupt_main(signal.SIGINT)`), so the run cancels the agent, exits 130, and has already written `stopped`. The desk does not call `TerminateProcess` and does not kill the Job Object. A hard kill looks like a crash and would bring the bridge tree down without a `stopped` result.

`x` in other states:

- Row in `setup`: the setup child is left to finish, the run is not started, the row becomes `stopped`. Killing a parse midway would orphan its bridge.
- Row in `waiting`: the pending restart or advance is cancelled, the row becomes `stopped`.
- An operator run: the same stop file, by its run id.

In every case the pipeline is cleared.

**Closing the phase window** is a stop. The console-close handler (`SetConsoleCtrlHandler`, `CTRL_CLOSE_EVENT`) writes `stopped` if no result exists yet and returns. It does not start work, and it does not touch the task queue or the handover. The desk then does not restart the run and does not advance the pipeline.

Ctrl+Z is not a stop on Windows. The desk does not interpret it. Say so in the TUI help line: stop with `x`, Ctrl+C in the phase window, or by closing the phase window.

Each restart appends one line to `.cyclopsctl/logs/desk.log`: time, row id or run id, outcome, restart number, next cycles. Every applied outcome is logged the same way. The TUI shows the same sentence as the row's `last_event`.

## Modules

Follow the existing one-feature-per-file layout under `src/cyclopsctl/`.

| Module | Role |
|---|---|
| `desk.py` | Desk lock and `desk.json`, `python -m cyclopsctl.desk` entry, adoption, supervision thread, restart policy, pipeline advance, checkout rule |
| `desk_queue.py` | `queue.json` schema, atomic load/save, row status transitions |
| `desk_tui.py` | Rich queue view, key reading, add-row prompts |
| `desk_run.py` | Run side: integration switch, run id, run lock, registration, write-once result, stop watcher, console-close handler, ensure-desk spawn |
| `desk_setup.py` | `python -m cyclopsctl.desk_setup` entry: full setup or tag switch |
| `project_setup.py` | Extract the new-tag pipeline steps into a function shared by `launch` and `desk_setup` |
| `cli.py` | `argv` resolved from `sys.argv` before normalization; `memory` in `_KNOWN_COMMANDS`; bare argv opens the desk; `_run_command` wrapped for registration and results |
| `interrupt.py` | `stopped` result written on the first stop request, before cleanup |
| `loop.py` | `_host_pressure_error` marks its error; headroom constants and wait imported from `host.py` |
| `host.py` | Memory-headroom constants and wait, moved from `loop.py` |
| `tasks/lock.py` | Non-blocking lock primitives made importable |
| `config.py` | `[desk] auto_start` |

Documentation to update in the same phase: the README command table and a short desk section; `docs/cli/launch-cli.md`, `docs/guides/technical-brief.md`, and `docs/runtime/model-routing.md`, which all say bare `cyclopsctl` is `launch`; `docs/runtime/graceful-interrupt.md` (stop file, console close); `docs/setup/cli-configuration.md` (`[desk]`, `CYCLOPSCTL_NO_DESK`); a new `docs/runtime/pipeline-desk.md` with its line in `docs/index.md`; and both copies of the operator skill (`src/cyclopsctl/templates/skills/cyclopsctl/SKILL.md`, `.cursor/skills/cyclopsctl/SKILL.md`). The README and TOML-example content tests keep passing.

## Error handling

- A corrupt `queue.json` makes the desk refuse to start and print the path. It does not delete the file.
- A corrupt registration file is skipped and logged. A corrupt result file is treated as "no result" as described above.
- Spawn failure (`OSError` opening a console) marks that row `failed` with the OS message and stops the pipeline. The desk stays up.
- The supervision thread catches exceptions around watch, read, and save, logs them to `desk.log`, and keeps going. The UI loop does the same around drawing and key handling. An exception in one row does not exit the process.
- Setup child non-zero: row `failed`, pipeline stops, desk stays up.
- A run that cannot take its lock or write its registration logs a warning and runs without desk integration.

## Success criteria

- From the shell, bare `cyclopsctl` in a standalone Windows terminal opens the TUI; in an IDE terminal it opens the TUI in its own window and returns. On another platform it enters launch. `cyclopsctl --cycles 3` enters launch. `cyclopsctl memory add …` still reaches `memory`. `cyclopsctl tasks list` does not start a desk.
- `cyclopsctl run --cycles 1 --project-root <proj>` from a terminal still runs one cycle the way it does today. A desk process for `<proj>` is alive afterward and is not the run process.
- With `CYCLOPSCTL_NO_DESK=1`, with `[desk] auto_start = false`, with `--dry-run`, or without a TTY, a run creates nothing under `.cyclopsctl/desk/` and spawns nothing.
- Killing a watched run process causes the desk to start one replacement, and only one, with the remaining cycle count and `--resume`. A replacement for an operator run that was started with `--fresh --task-id 3` carries neither flag.
- Ctrl+C in the run, a second Ctrl+C, and closing the run's console each leave a `stopped` result. The desk does not spawn a replacement.
- A run that finishes in a window waiting on "Press Enter" is applied as `completed` while that window is still open, and closing the window afterwards leaves the result `completed`.
- A config error in a desk-spawned run ends the row as `failed`, not as a crash.
- A `failed` result does not restart. A `host_pressure` result restarts. Three deaths with no newly finished task end the row as `crashed`; a row that finishes a task between deaths is restarted again.
- A run that returns 3, 4, 5, or 6 writes `needs_operator` with its stop message as `reason`. The row becomes `needs_operator`, the next row does not start, and no replacement is spawned. `g` starts that row again.
- Two PRD rows run one after the other on the same checkout, the second starting only after every task of the first is `done` or `cancelled`. Starting a selection of two out of four does not start the other two. An integer-cycles row that leaves tasks pending ends `partial` and the next row does not start.
- A row whose run exits 0 with no runnable task but with `deferred` tasks left ends `partial`, and the next row does not start.
- An `all` row whose tag gains tasks during the run, so that the run exits 0 with runnable tasks left after finishing others, is continued with the new count, without setup and without using a restart. The same situation with no newly finished task ends `partial`.
- Stopping row A partway, running row B, then starting row A again does not parse A's PRD again, leaves A's `done` tasks done, and leaves the handover pointing at A's next task.
- `s` and `g` are refused while a run the operator typed is live.
- Restarting the desk while a row is running adopts it; when that run completes, the next pipeline row starts. Restarting the desk when nothing is live spawns nothing.
- Killing a phase process does not end the desk. Killing the desk does not end the phase process.

## Scope

**In scope**

- The entry-point normalization fix and `memory` in `_KNOWN_COMMANDS`.
- Desk process, queue file, run registration, run and desk locks, write-once result file, Rich TUI with key input, add/delete/start/stop/quit.
- Ensure-desk and registration from `_run_command`, with the integration switch and both opt-outs.
- The setup entry point and the shared new-tag pipeline function.
- Restart policy, remaining cycles from the task store, memory-headroom wait, checkout rule, desk log.
- Console-close and stop-file mapped onto the existing interrupt path.
- The documentation updates listed under Modules.
- Tests that drive the desk with fakes: no real Cursor agent, no extra console required for the assertions.

**Out of scope**

- Rows that are not a `cyclopsctl run`, including remote-executor work (`docs/prd-cloud-executor.md`).
- Running `cyclopsctl phases` commands, or anything else that resolves a `needs_operator` row.
- Parallel phases, git worktrees, a global desk for all projects.
- Graphical UI, tray icon, Windows service, headless supervisor, start at logon.
- Linux and macOS desks.
- Changing cycle orchestration, handover verification, routing bands, or task JSON.
- Restarting a `failed` run automatically, whatever its cause.
- Restarting `bootstrap`, `init`, `doctor`, or `tasks`.

## Testing

Pytest, targeted, with injected process spawners (the same pattern as `cli._run_in_new_console`'s `popen` argument) and an injected clock. Assert argv and environment of spawned children, result-file decisions, queue transitions, the restart counters, and that the supervision step returns while a fake child "dies".

Lock behavior is tested with real files and a real second process. The write-once result is tested by writing twice and by a simulated close after completion. Windows-only tests are skipped on other platforms. The existing suite must pass unchanged with `CYCLOPSCTL_NO_DESK=1` set by `conftest.py`, and a test asserts that fixture is in place.

Because the entry-point bug was invisible to tests that call `main([...])`, add one test that runs `python -m cyclopsctl` with no arguments in a subprocess without a TTY and asserts, on Windows, the desk's "needs a terminal" message and exit 2 (elsewhere, the launcher's non-TTY message), and one that runs `python -m cyclopsctl memory --help` and asserts the `memory` usage line.

Manual, later, on Windows: bare `cyclopsctl` beside a real `cyclopsctl run`; close the run window and confirm the desk row says stopped; kill the run from Task Manager and confirm one replacement window that does not take focus; let a `launch`-opened window sit on "Press Enter" and confirm the next row starts; confirm `cyclopsctl tasks list` starts nothing.
