# Iteration operator CLI

Read-only visibility for scored-loop tags: current objective, caps, streaks, and the winning ref when git has one (`docs/prd-iteration.md`). No `CURSOR_API_KEY` required. Operator stop is a later task (`iterate stop`).

## Commands

```bash
cyclopsctl iterate status [--tag TAG] [--format plain|json] [--project-root PATH]
```

| Flag | Purpose |
|------|---------|
| `--tag` | Task tag (default: `TaskStore.current_tag()` from `.cyclopsctl/tasks/state.json`) |
| `--format` | `plain` (default) or `json` — objective object in storage shape (`maxAttempts`, …) |
| `--project-root` | Repository root (default: cwd) |

Missing objective for the tag: exit **1**, stderr `No iteration objective for tag <tag>.` Corrupt `objectives.json`: exit **1** with `cyclopsctl: error: …`.

### Plain output

`format_iterate_status_plain` prints measure, direction, status, reason, measurement count, `max_attempts` / plateau / `max_failures` caps, plateau and failure streaks (`plateau_streak`, `failure_streak` in `iteration_objectives.py`), winning score from `best`, and **Winning ref** when `git rev-parse --verify refs/cyclopsctl/best/<tag>` succeeds in the project root (`best_ref` in `iteration_tree.py`).

### JSON output

`--format json` writes `IterationObjective.to_dict()` to stdout (camelCase keys aligned with `objectives.json`).

## CLI wiring

`iterate` is listed in `_KNOWN_COMMANDS` so bare normalization does not rewrite `cyclopsctl iterate …` into `launch`.

| Path | Role |
|------|------|
| `src/cyclopsctl/iteration_cli.py` | Argparse, `run_iterate_status`, plain formatter, git ref lookup |
| `src/cyclopsctl/cli.py` | `add_iterate_subparser`, dispatch `run_iterate_command` |
| `src/cyclopsctl/iteration_objectives.py` | `load_objective`, streak helpers |
| `src/cyclopsctl/iteration_tree.py` | `best_ref` |

## Related

- Objective store: `docs/tasks/iteration-objectives.md`
- Winning ref: `docs/tasks/iteration-winning-tree.md`
- Parse flags: `docs/cli/iteration-capability-flags.md`

## Tests

`tests/test_iteration_cli.py` — `iterate` is not rewritten to `launch`; plain and JSON status with a fixture objective; missing objective exits 1.