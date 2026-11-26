# Configurable task selection

Each cyclopsctl cycle needs a **parent task** for model routing, logging, and cycle metadata. Selection is configurable via `--task-source` and optional `--task-id`. On **phased tags**, the same eligibility rules as `cyclopsctl tasks next` apply (open phases, uncleared gates); see `docs/tasks/phase-selection.md` and `docs/tasks/phase-gates.md`.

## Modes

| Mode | CLI / TOML | Behavior |
|------|------------|----------|
| `handover` | `--task-source handover` (default) | Read `# Task ID:` from `current-handover-prompt.md` and load that task via `cyclopsctl tasks show`. Falls back to `cyclopsctl tasks next` when the handover file is missing, uses queue-complete **Task ID 0**, points at an unknown id, points at a task that is neither `pending` nor `in-progress`, points at a runnable task whose dependencies are not done, or points at a task that fails phase eligibility (same predicate as `tasks next`; gate id/state in the fallback reason). |
| `sequential` | `--task-source sequential` | `cyclopsctl tasks next`: lowest `in-progress`, then lowest `pending` parent id whose dependencies are done. Resume excludes are forwarded. |

**Pin one cycle:** `--task-id N` (TOML: `task_id = N`) validates the task exists, is runnable (`pending` or `in-progress`), and passes `task_selection_eligibility_reason` (phase gates when phased). `cli.py` runs `validate_pinned_task_for_cycle` before the bridge; the resolver uses the same helper on cycle 1. Applies only to the **next** cycle, then normal `task_source` resumes.

**`in-progress` is a continuation signal.** At cycle start the loop sets the selected task to `in-progress` (`loop._mark_task_in_progress`); the update phase (or cyclopsctl's reconcile step) sets it to `done`. A task still `in-progress` on the next launch means the previous cycle never finished (crash, reboot, budget breach). Both selection modes treat it as runnable so the same handover drives the retry, and `tasks next` prefers it over new pending work.

**Nothing runnable ≠ phase complete.** When `next` finds nothing but runnable tasks remain on the tag (excluded by `--resume` or blocked on unfinished dependencies), the loop raises `TaskQueueBlockedError` naming the pending, excluded, and blocked ids instead of reporting an empty queue — see `docs/tasks/empty-queue-completion.md`.

## Loop integration

`loop.run_cycles` calls `task_selection.build_cycle_task_resolver` to obtain the selected task each cycle. The selected task drives:

- `ModelRouter.route(task_id)`
- Cycle log fields (`next_task_id`, title, outcomes)

Handover alignment compares the handover `# Task ID:` to the **expected task for this cycle** (selected handover task in default mode, `tasks next` in `sequential`). When the selected id differs from `cyclopsctl tasks next`, the loop logs an **informational** warning — that does not fail the run.

After the update phase, cyclopsctl writes the next `current-handover-prompt.md` from `cyclopsctl tasks next`. The update agent does not pick an id.

Verification’s secondary `cyclopsctl tasks next` check still uses `get_next_task` from `TaskBackend`.

## Configuration

| Setting | TOML key | Flag | Default |
|---------|----------|------|---------|
| Task source | `task_source` | `--task-source` | `handover` |
| Pinned task | `task_id` | `--task-id` | — |

See `cyclopsctl.toml.example` and `docs/setup/cli-configuration.md`.

## Modules

| Module | Role |
|--------|------|
| `task_selection.py` | `resolve_cycle_task`, `build_cycle_task_resolver`, `validate_pinned_task_for_cycle`, mismatch message formatting |
| `tasks/cli.py` | `task_selection_eligibility_reason` (store + phase context for handover/pin checks) |
| `tasks/native_backend.py` | `list_pending`, `show`, `get_next` via native store |
| `loop.py` | Wires resolver; warns on selected vs next mismatch |
| `config.py` | `CyclopsctlConfig.task_source`, `pinned_task_id` |

## Sequential mode note

In `sequential` mode the cyclopsctl drives cycles by lowest pending id; the update-phase agent should rewrite the handover to the same lowest pending id so alignment stays consistent.

## Tests

- `tests/test_task_selection.py` — mode resolution, pinning, phase handover fallback and pin rejection — `pytest tests/test_task_selection.py -k phase -q`
- `tests/test_loop.py` — integration: handover/sequential routing, mismatch warnings
