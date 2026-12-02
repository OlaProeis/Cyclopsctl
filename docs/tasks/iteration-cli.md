# Iteration operator CLI

Operator visibility and control for scored-loop tags (`docs/prd-iteration.md`). No `CURSOR_API_KEY` required for these subcommands.

## Commands

```bash
cyclopsctl iterate status [--tag TAG] [--format plain|json] [--project-root PATH]
cyclopsctl iterate stop   [--tag TAG] [--yes] [--project-root PATH]
```

| Subcommand | Purpose |
|------------|---------|
| `status` | Read-only objective, caps, streaks, and winning ref when git has one |
| `stop` | Halt the loop, defer attempt tasks, restore from `best.tree` — see `docs/tasks/iteration-operator-stop.md` |

### `status` flags

| Flag | Purpose |
|------|---------|
| `--tag` | Task tag (default: `TaskStore.current_tag()` from `.cyclopsctl/tasks/state.json`) |
| `--format` | `plain` (default) or `json` — objective object in storage shape (`maxAttempts`, …) |
| `--project-root` | Repository root (default: cwd) |

Missing objective for the tag: exit **1**, stderr `No iteration objective for tag <tag>.` Corrupt `objectives.json`: exit **1** with `cyclopsctl: error: …`.

### Plain status output

`format_iterate_status_plain` prints measure, direction, status, reason, measurement count, `max_attempts` / plateau / `max_failures` caps, plateau and failure streaks (`plateau_streak`, `failure_streak` in `iteration_objectives.py`), winning score from `best`, and **Winning ref** when `git rev-parse --verify refs/cyclopsctl/best/<tag>` succeeds in the project root (`best_ref` in `iteration_tree.py`).

### JSON status output

`--format json` writes `IterationObjective.to_dict()` to stdout (camelCase keys aligned with `objectives.json`).

## CLI wiring

`iterate` is listed in `_KNOWN_COMMANDS` so bare normalization does not rewrite `cyclopsctl iterate …` into `launch`.

| Path | Role |
|------|------|
| `src/cyclopsctl/iteration_cli.py` | Argparse, `status`, `stop`, plain formatter, git ref lookup |
| `src/cyclopsctl/status.py` | Operator guards shared with orchestrator liveness (`cyclopsctl_run_active`) |
| `src/cyclopsctl/cli.py` | `add_iterate_subparser`, dispatch `run_iterate_command` |
| `src/cyclopsctl/iteration_objectives.py` | `load_objective`, `save_objective`, streak helpers |
| `src/cyclopsctl/iteration_tree.py` | `best_ref`, `restore_winning_tree` on stop |

## Related

- Operator stop: `docs/tasks/iteration-operator-stop.md`
- Objective store: `docs/tasks/iteration-objectives.md`
- Winning ref / restore: `docs/tasks/iteration-winning-tree.md`, `docs/tasks/iteration-worktree-restore.md`
- Parse flags: `docs/cli/iteration-capability-flags.md`

## Tests

`tests/test_iteration_cli.py` — argv normalization, `status` plain/JSON/missing objective; `stop` confirmation, guards, deferral, restore stub. `tests/test_iteration_tree.py` — `iterate stop` restores the winning worktree in a git fixture.