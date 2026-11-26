# Crash recovery state file

The cyclopsctl persists minimal run progress to disk during `cyclopsctl run` so operators can inspect where a run stopped after a crash, kill, or unexpected failure.

## Default location

- **Path:** `.cyclopsctl/state.json` under `project_root` (gitignored)
- **Config:** `state_file` in `cyclopsctl.toml`, or `--state-file PATH` / `--no-state` on `cyclopsctl run`

Set `state_file = ""` in TOML or pass `--no-state` to disable persistence entirely.

## State schema

Each write stores:

| Field | Purpose |
|-------|---------|
| `cycle_number` / `total_cycles` | Progress within the configured run |
| `phase` | Current step (`idle`, `resolve`, `implementation`, `update`, `verify`, `complete`, `gate`, `replan`, …) |
| `gate_id` | Gate id when the run stopped on a gate or gate replan (`phase` is `gate` or `replan` with `replan_kind` `gate`) |
| `replan_kind` | `gate` or `stuck` when `phase` is `replan` |
| `task_id` / `task_title` | Selected parent task when known |
| `agent_id` / `run_id` | Active Cursor agent run when known |
| `last_event` | Human-readable milestone (e.g. `implementation finished`, `implementation failed`) |
| `status` | `running`, `interrupted`, `failed`, or `completed` |
| `updated_at` | UTC ISO timestamp |
| `project_root` | Absolute project path for status display |
| `pid` | Process id of the `cyclopsctl run` that wrote the file (distinguishes "still running" from "killed / rebooted") |
| `tag` | Phase tag of the recorded task |

Writes use a temp file and atomic rename (`write_atomic`).

## Lifecycle

| Event | State file behavior |
|-------|---------------------|
| During run | Updated after meaningful loop steps (`RunStateTracker.persist`) |
| Successful finish (all cycles or empty queue) | File **cleared** |
| Gate or replan idle stop (waiting/failed gate, stuck cap, pending replan, dry-run at gate) | `phase` is `gate` or `replan` with `gate_id` / `replan_kind`; file is **not** cleared (`empty_queue` is false) |
| Gate replan or stuck replan agent running | `phase` `replan`, `replan_kind` set, optional `gate_id` for gate replan |
| Replan agent failure (`AgentRunError`) | `phase` `replan`, `status=failed`, agent/run ids when known |
| Graceful Ctrl+C | Marked `interrupted` with final context (no auto-resume) |
| Agent run failure (`AgentRunError`) | Marked `failed` with the failing phase and the `agent_id` / `run_id` from the exception |
| Nothing runnable but pending tasks remain (`TaskQueueBlockedError`) | Left as is — **not** cleared, the phase is not complete |
| Verification / other failure | Left at its last `running` checkpoint for post-crash inspection |
| Next launch finds `running` and the recorded pid is gone | Rewritten as `interrupted` with `last_event="recovered after unclean exit (process N is gone) during <phase>"` (`state.recover_stale_running_state`, called from `loop._recover_unclean_exit`) |

On `AgentRunError` during the implementation or update phase, `loop.py` persists `status=failed` (`last_event="<phase> failed"`) with the agent/run ids before re-raising, so `cyclopsctl status` and the failure report can point at the transcript.

## Unclean exit and task continuation

A reboot or hard kill never reaches the Python interrupt handler, so the file keeps saying `running`. At the start of the next `run`, `recover_stale_running_state` checks the recorded `pid` (`process_is_alive`: `OpenProcess`/`GetExitCodeProcess` on Windows, signal 0 elsewhere). If the process is gone (or the file predates pid tracking) the record becomes `interrupted` and a warning names the previous phase/task. A live pid is left alone.

The task itself is continued through the task store, not through the state file: `loop._mark_task_in_progress` sets the selected task to `in-progress` at cycle start, and only the update phase (or cyclopsctl's reconcile step) sets it to `done`. After an unclean exit the task is still `in-progress`, so `tasks next` selects it first and handover selection accepts it (`task_status_is_runnable`). A matching handover Task ID never turns on "skip everything in the history list" by itself — see `docs/runtime/run-history.md`.

## `cyclopsctl status`

Read-only inspection command:

```bash
cyclopsctl status --project-root /path/to/project
```

Always exits **0**:

- **Missing file** — reports no state found
- **Corrupt JSON** — reports parse/schema error and path
- **Valid file** — prints a human-readable summary (cycle, phase, task, agent, pid, tag, gate, replan kind, last event). A `running` status whose pid is gone says the next launch will record it as interrupted; otherwise it notes the process may still be active. A `failed` status notes the phase that failed and to inspect the agent transcript

Supports `--config`, `--project-root`, and `--state-file` like other path-aware subcommands.

## Modules

| Module | Role |
|--------|------|
| `state.py` | `RunState` (`pid`, `tag`, `gate_id`, `replan_kind`), `RunStateTracker`, atomic I/O, `read_state`, `format_state_summary`, `process_is_alive`, `recover_stale_running_state` |
| `loop.py` | `_recover_unclean_exit` at startup; `_mark_task_in_progress` at cycle start; persists state at cycle checkpoints; marks `failed` on `AgentRunError` (`_persist_phase_failure`); `_persist_gate_or_replan_idle_stop` and `_persist_replan_agent_failure` on phased idle stops; clears on normal completion |
| `cli.py` | `status` subcommand; marks interrupted on SIGINT exit path |
| `config.py` | `state_file` resolution, disable via empty string |

## Tests

`tests/test_state.py` — write/read/clear, corrupt handling, config paths.  
`tests/test_status_cli.py` — CLI with present, absent, corrupt, and disabled state.  
`tests/test_loop.py` — clear on success, `failed` status on agent failure, disabled mode.  
`tests/test_failure_report.py` — `failed` round-trip, summary note, and `_persist_phase_failure`.  
`tests/test_queue_recovery.py` — pid/tag round-trip, stale `running` recovery, in-progress marking and continuation after a failed implementation.  
`tests/test_run_observability.py` — gate mechanical failure leaves `phase` `gate` and `gate_id` in `state.json`.
