# Phases operator CLI

Operator visibility for phased tags: phase order, per-phase task counts, gate runtime fields, stuck-replan counters, queue validation, and illegal cross-phase dependencies (`docs/archive/prd-math.md`).

## Commands

```bash
cyclopsctl phases status [--tag TAG] [--json] [--project-root PATH]
cyclopsctl phases decide --id GATE --decision continue|stop [--note TEXT] [--project-root PATH]
cyclopsctl phases reopen --id GATE [--project-root PATH]
```

| Flag | Purpose |
|------|---------|
| `--tag` | Task tag for `status` (default: `TaskStore.current_tag()` from `.cyclopsctl/tasks/state.json`) |
| `--json` | Machine-readable status report (camelCase keys aligned with `phase-state.json`) |
| `--id` | Gate id for `decide` and `reopen` |
| `--decision` | `continue` (pass) or `stop` (fail and brake) |
| `--note` | Optional operator note stored on the gate for a later gate replan |
| `--project-root` | Repository root (default: cwd) |

`decide` and `reopen` use the current tag. Both exit 1 when `CYCLOPSCTL_AGENT_SESSION=1` (`AGENT_SESSION_ENV` in `phases/operator.py`). The variable is applied for the lifetime of `managed_sdk_bridge` only (`docs/tasks/phase-agent-guard.md`).

### `phases decide`

Accepted only when the gate state is `waiting`.

- `continue` sets `passed`, stores `decision: continue`, and sets `replan: pending` when the gate's `replan` flag is true and a later phase exists. Refused when `waitingFor` is `protected` (the mechanical check never ran); the error names `phases reopen`.
- `stop` sets `failed`, stores `decision: stop`, and calls `apply_failure_brake` so later-phase `pending` tasks become `deferred`. Those ids are saved as `deferredTaskIds`. Tasks already deferred stay deferred and are not added to the list.

Writes go through the task-store lock: tasks first when the brake changes them, then `phase-state.json`.

### `phases reopen`

Accepted when the gate is `failed` or `waiting`. Sets the gate to `pending`, clears `decision`, `note`, `waitingFor`, `reason`, `replan`, and `deferredTaskIds`, and sets each recorded id that is still `deferred` back to `pending`. Other deferred tasks are left alone. `refresh_protected_hashes` replaces `protectedHashes` with the current digest of each existing protected file (missing files are dropped).

## Behavior

1. Load tasks for the tag via `TaskStore`.
2. `load_phases_definitions` — when the tag has no entry, output reports `phased: false` (non-phased tag). When `phases.json` is invalid, `definitionErrors` lists the `PhasesDefinitionError` message without building phase rows.
3. When phased: read `phase-state.json` for gate state, `reason`, `waitingFor`, `replan`, stored `skippedTaskIds`, `stuckReplans` per phase name, and per-phase task status counts from the queue.
4. `cross_phase_dependencies` surfaces edges where a task depends on a later phase (plain text section **Cross-phase dependencies**; JSON `crossPhaseDependencies`). Other `validate_phased_tasks` messages (for example unknown phase) appear as `taskValidationErrors` without duplicating cross-phase lines.

Skipped ids on a phase prefer the gate’s stored `skippedTaskIds`; otherwise `skipped_task_ids` from `phases/predicates.py` when the phase is settled.

## Modules

| Path | Role |
|------|------|
| `src/cyclopsctl/phases_cli.py` | Argparse (`add_phases_subparser`), `run_phases_status` / `decide` / `reopen`, dispatch |
| `src/cyclopsctl/phases/operator.py` | `decide_gate`, `reopen_gate`, agent-session refusal |
| `src/cyclopsctl/phases/status_report.py` | `build_phases_status_report`, `format_phases_status_plain`, report dataclasses |
| `src/cyclopsctl/phases/validation.py` | `cross_phase_dependencies` / `CrossPhaseDependency` (shared with validation messages) |
| `src/cyclopsctl/cli.py` | `add_phases_subparser` in `_build_parser`, `phases` in `_KNOWN_COMMANDS`, `run_phases_command` dispatch |

## JSON shape (summary)

Top level: `tag`, `phased`, optional `phases[]`, `definitionErrors`, `taskValidationErrors`, `crossPhaseDependencies`.

Each phase: `name`, `taskCounts`, optional `stuckReplans`, `skippedTaskIds`, nested `gate` (`id`, `state`, `reason`, …).

## Related

- Definitions: `docs/tasks/phases-definitions.md`
- Runtime state: `docs/tasks/phase-state.md`
- Task validation: `docs/tasks/phases-validation.md`

## Tests

`tests/test_phases_cli.py` — status text and JSON; `decide stop` defers later phases; `continue` opens the next phase for `tasks next` when replan is off; non-waiting and protected `continue` are refused; `reopen` restores only recorded deferred ids and refreshes protected hashes.