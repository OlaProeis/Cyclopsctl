# Iteration operator stop

`cyclopsctl iterate stop` halts a scored loop from outside the run: marks the objective `stopped` with `reason=operator`, defers pending or in-progress **attempt** tasks, and restores project files from `best.tree` when set. Scaffold tasks (no `attempt` field) are unchanged. See `docs/prd-iteration.md` for product rules.

## Command

```bash
cyclopsctl iterate stop [--tag TAG] [--yes] [--project-root PATH]
```

| Flag | Purpose |
|------|---------|
| `--tag` | Task tag (default: `TaskStore.current_tag()`) |
| `--yes` | Skip the TTY confirmation (required on non-TTY) |
| `--project-root` | Repository root (default: cwd) |

## Confirmation

On an interactive TTY, cyclopsctl asks `Stop the iteration loop? [y/N]` (default no). Empty input or `n` exits **1** without changing objectives or tasks. Non-TTY without `--yes` exits **1** with `iterate stop requires --yes on a non-interactive terminal.` and leaves storage unchanged. This `--yes` is not the parse-time `--yes` on `launch` / `bootstrap`.

## Guards

`stop_iteration_loop` in `iteration_cli.py` calls `refuse_operator_cli` in `status.py` before any write:

| Condition | Behavior |
|-----------|----------|
| `CYCLOPSCTL_AGENT_SESSION=1` | Exit **1**, unchanged (same env scope as `phases decide`; see `docs/tasks/phase-agent-guard.md`) |
| Active orchestrator run | Exit **1**, unchanged — `cyclopsctl_run_active` reads `.cyclopsctl/state.json`, requires `status: running`, and when `pid` is set requires `process_is_alive` so a stale record after crash does not block the operator |

Terminal objectives (`done` or `stopped`) are a no-op: exit **0**, one line naming the current status, **no** task deferral and **no** worktree restore.

## Effects

Under the tasks lock, each task with an `attempt` field and status `pending` or `in-progress` becomes `deferred`. The objective is saved as `stopped` / `operator` via `save_objective`. When `best.tree` is set, `restore_winning_tree(..., became_best=False)` runs after the save (same rules as measurement stop paths in `docs/tasks/iteration-worktree-restore.md`).

## Wiring

| Module | Role |
|--------|------|
| `iteration_cli.py` | `stop_iteration_loop`, `run_iterate_stop`, confirmation, deferral |
| `status.py` | `cyclopsctl_run_active`, `refuse_operator_cli` |
| `resources.py` | `ensure_operator_cli` re-exports the guard for other operator surfaces |
| `iteration_tree.py` | `restore_winning_tree` on stop |
| `cli.py` | `add_iterate_subparser` registers `stop` |

## Tests

- `tests/test_iteration_cli.py` — non-TTY without `--yes` unchanged; fake live `state.json` refuses; `--yes` defers attempt tasks, sets objective, stubs restore
- `tests/test_iteration_tree.py` — `iterate stop --yes` on a temp repo restores the winning tree in the worktree