# Iteration operator CLI

Operator visibility and control for scored-loop tags (`docs/archive/prd-iteration.md`). No `CURSOR_API_KEY` required for these subcommands.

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

When non-default or set on the objective, it also appends (after streaks, before winning score):

| Line | When shown |
|------|------------|
| `Screen: …` | `objective.screen is not None` |
| `Confirm runs: …` | `confirm_runs > 1` |
| `Min delta: …` | `min_delta > 0` |
| `Total cost: …` | any measurement has `cost`, or `max_cost` is set (`total_cost` in `iteration_objectives.py`) |
| `Max cost: …` | `max_cost is not None` |
| `Domain: …` | `objective.domain != "default"` |
| `Protected paths: <n> pattern(s)` | `protected_paths` non-empty |
| `Preserve paths: <n> pattern(s)` | `preserve_paths` non-empty |
| `Pivot after: …` | `pivot_after is not None` |
| `Check timeout: <n>s` | `check_timeout_seconds is not None` (including values auto-calibrated on Attempt 0) |
| `Screen timeout: <n>s` | `screen_timeout_seconds is not None` (including values auto-calibrated on Attempt 0) |
| `Latest failure: <kind>` (or `<kind> (<timeout>s)`) | latest measurement has `ok=False` and `failure_kind` is set |
| `Latest validity: invalid (…)` | latest `ok=True` measurement has `valid=False` — failed constraint names are keys in `constraints` mapped to `false`, sorted, comma-separated |

Legacy objectives with default `confirm_runs`, `min_delta`, `domain`, empty path lists, no `pivot_after`, and no invalid successful measurements omit these lines.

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

`tests/test_iteration_cli.py` — CLI acceptance matrix in `docs/testing/iteration-cli-tests.md`. `tests/test_iteration_tree.py` — `iterate stop` restores the winning worktree in a git fixture.