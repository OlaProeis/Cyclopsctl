# Run history and resume-aware startup

The cyclopsctl persists cross-invocation run history so a new `cyclopsctl run` can warn when the handover disagrees with the last successful run. **Cycle-1 prompt selection is separate:** when `current-handover-prompt.md` is ready, cycle 1 always uses it — not `first_prompt` / `setup-ai-workflow.md`.

Complements crash-recovery state (task 9) and handover alignment (task 6); it does not replace them.

## Default location

- **Path:** `.cyclopsctl/run-history.json` under `project_root` (gitignored with `.cyclopsctl/`)
- **Config:** `history_file` in `cyclopsctl.toml`, or `--history-file PATH` / `--no-history` on `cyclopsctl run`

Set `history_file = ""` in TOML or pass `--no-history` to disable persistence.

## History schema

| Field | Purpose |
|-------|---------|
| `completed_cycle_task_ids` | Task IDs from verified cycles, **for the phase in `tag`** |
| `tag` | Phase tag the ids belong to. Task ids restart at 1 on every PRD, so a record tagged for another phase never skips work. Missing on files written before tag scoping (see reconciliation below). |
| `last_handover_task_id` | `# Task ID:` in handover after that run |
| `last_handover_content_hash` | Content hash of handover after verification |
| `last_run_at` | UTC ISO timestamp of last successful run |
| `bootstrap_complete` | `true` after at least one verified cycle has completed |
| `project_root` | Absolute project path |

Writes use atomic rename via `state.write_atomic`.

## The task queue is authoritative

`completed_cycle_task_ids` is a cache of "which tasks did a verified cycle finish", not a second source of truth. `tasks.json` status wins whenever they disagree:

1. **Startup reconciliation** (`loop._reconcile_history_at_startup` → `history.reconcile_history_with_queue`), before the first task is selected:
   - a record whose `tag` is another phase is cleared and re-stamped with the active tag;
   - an untagged legacy record is intersected with the tasks that are `done` on the active tag and then stamped — ids from earlier phases are dropped, not merged into later writes;
   - a tagged record for this phase is intersected the same way (covers a crash that persisted history before `set-status` ran);
   - the file is rewritten only when something changed, and a warning lists the dropped ids;
   - if the store cannot be read (handover-only project) nothing is written and history is treated as unverifiable.
2. **Per-task check** (`loop._resolve_runnable_task`): with `--resume`, an id is skipped only when `tasks show` says that task is `done` on the active tag. If the queue says `pending` / `in-progress`, the task runs, the id is removed from the file (`history.drop_completed_task_id`) and from the in-memory prior list so no later write re-adds it.
3. **Write after done**: history is persisted after every verified cycle (following `_reconcile_task_status_after_update`, which guarantees the store says `done`), with the active tag on the same record — not only at the end of the run.

Nothing in this path asks the operator to edit `run-history.json`.

**Launch inference**: `cyclopsctl launch` turns `--resume` on by itself only when the handover Task ID matches `last_handover_task_id` **and** the record is tagged for the active phase (`launcher.history_resume_applies`). Untagged or foreign-phase records never enable resume on their own.

## Startup resolution

At the start of `run_cycles`, `history.resolve_startup` decides cycle-1 prompt source:

| Condition | Cycle 1 implementation prompt |
|-----------|-------------------------------|
| Usable `current-handover-prompt.md` (file exists with `# Task ID: <n>`) or idle queue (`# Task ID: 0` when `tasks.json` already has tasks, via `handover_is_idle_queue`) | `current_handover` |
| Handover missing or no Task ID marker (or `# Task ID: 0` with no tasks in `tasks.json`) | `first_prompt` (greenfield bootstrap only) |
| `--fresh` | `first_prompt` (history ignored; use only when intentionally re-bootstrapping) |

Run history affects **resume warnings** only—it no longer selects the cycle-1 prompt. If a handover file is ready, cycle 1 always uses it unless `--fresh` forces bootstrap.

When resuming (history aligned with handover), the handover Task ID must match `last_handover_task_id` in history. If the handover was updated between runs (manual edit, another agent, or new phase work), a mismatch **logs a warning and proceeds** with the current handover — the handover file is authoritative. `--strict-handover` applies only to **per-cycle** handover vs selected-task alignment, not to stale run history.

Bootstrap cycle 1 (first-prompt path) skips handover alignment and allows a missing handover file. Cycle 1 with an existing handover runs full alignment and requires the handover file.

## Lifecycle

| Event | History file behavior |
|-------|----------------------|
| Startup | Reconciled against the task store for the active tag (stale ids dropped, tag stamped) |
| Each verified cycle | Updated with the cycle's task id merged into the tag-scoped list |
| Successful run with ≥1 verified cycle | Updated with final handover snapshot and completed task IDs |
| Empty queue after partial completion | Updated same as success |
| Nothing runnable but pending tasks remain (`TaskQueueBlockedError`) | Unchanged; the run is not treated as complete |
| Mid-run failure after ≥1 verified cycle | Best-effort update with completed task IDs from verified cycles (`loop._persist_run_history_after_failure`); original error still propagates |
| Interrupt (SIGINT) after ≥1 verified cycle | Same best-effort partial update as mid-run failure |
| Failure before any verified cycle | Unchanged |
| `--fresh` | Ignored for startup only; successful runs still update history unless `--no-history` |

## CLI and status

- **`cyclopsctl run --fresh`** — force first-prompt bootstrap for cycle 1
- **`cyclopsctl run --resume`** — skip parent tasks already in `completed_cycle_task_ids` before each cycle (no implement/update/verify for skipped ids); requires history enabled
- **`cyclopsctl status`** — prints crash state and run history summaries when enabled

`--resume` is mutually exclusive with `--fresh` and `--no-history`. Skipped tasks are logged at cycle start and listed in the post-run summary when present.

## Task-level resume (`--resume`)

Distinct from cycle-1 startup resolution (handover vs first-prompt). With `--resume`, the loop loads completed ids from run history (for the active tag, after reconciliation) and, before each requested cycle:

1. Resolves the next task via the configured `task_source` (with `exclude_task_ids` when advancing past skips).
2. If the resolved task id is in the completed set **and** the store says it is `done`, logs a skip and resolves again without consuming a cycle slot. If the store says otherwise, the task runs and the stale id is dropped.
3. Runs implement → update → verify only for non-skipped tasks.
4. If nothing is runnable while runnable tasks remain on the tag, stops with `TaskQueueBlockedError` instead of "Task queue empty".

Skipped tasks never enter the agent session or verification. `--cycles` counts **executed** verified cycles only.

Persisted `completed_cycle_task_ids` merges prior ids **for the same tag** with newly verified ids (union, sorted) — with or without `--resume` — so a plain `cyclopsctl run` never erases the record of earlier sessions on that phase. `--fresh` drops prior ids; a record from another phase is never merged. Persistence tolerates a missing handover file (`last_handover_task_id` becomes `null`), and startup validation skips the history-vs-handover comparison when the handover is missing or `--fresh` is set instead of raising `PromptError`.

| Flag interaction | Result |
|------------------|--------|
| `--resume` + `--no-history` | `ConfigError` at startup |
| `--resume` + `--fresh` | `ConfigError` at startup |
| `--resume` without `--no-history` | Default or custom history file required |

## Key modules

| Module | Role |
|--------|------|
| `history.py` | Schema (`RunHistory.tag`), read/write, `history_applies_to_tag`, `load_completed_task_ids(tag=)`, `reconcile_history_with_queue`, `drop_completed_task_id`, `merge_completed_task_ids`, `resolve_startup`, handover validation |
| `loop.py` | Startup resolution, `_reconcile_history_at_startup`, `_task_done_checker`, resume skip loop (`_resolve_runnable_task`), `_raise_if_queue_blocked`, per-cycle and post-run persistence, `_persist_run_history_after_failure` on abort |
| `task_selection.py` | `exclude_task_ids` support when advancing past skipped tasks; `TaskQueueBlockedError` |
| `launcher.py` | `history_resume_applies` (tag-aware `--resume` inference) |
| `config.py` | `history_file`, `fresh`, `resume` settings and validation |
| `cli.py` | `--fresh`, `--resume`, `--history-file`, `--no-history`; status output (includes `Tag:`) |
| `tui.py` | Post-run skipped-task summary table |

## Tests

`tests/test_history.py` (schema and resolution), `tests/test_history_loop.py` (fresh vs resumed multi-invocation flows), `tests/test_task_resume.py` (`--resume` skip behavior, store-over-history, untagged legacy intersection, blocked frontier, history merge), and `tests/test_queue_recovery.py` (reconciliation unit tests, stale-id drop, launch inference).
