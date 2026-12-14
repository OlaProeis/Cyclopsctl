# Lean CLI

`cyclopsctl lean check` and `cyclopsctl lean measure` wrap `cyclopsctl.lean` for Lean 4 / Lake workspaces. They do not use the Cursor SDK or `CURSOR_API_KEY`. Library behavior (build, cheat scan, axiom audit, scoring) is documented in `docs/tasks/lean-check-measure.md` and `docs/tasks/lean-verification.md`.

Implementation: `src/cyclopsctl/lean_cli.py` (`add_lean_subparser`, `run_lean_command`). `cli.py` registers `lean` in `_KNOWN_COMMANDS` so bare invocations are not rewritten to `launch`.

## Commands

```bash
cyclopsctl lean check [--project-root PATH] [--lean-dir REL] [--target TARGET ...] \
  [--theorem MODULE.DECL ...] [--statements-dir REL] [--allow-sorry] \
  [--allow-native-decide] [--format plain|json]

cyclopsctl lean measure [--project-root PATH] [--lean-dir REL] [--target TARGET ...] \
  [--theorem MODULE.DECL ...] [--statements-dir REL] [--allow-native-decide]
```

| Flag | Subcommands | Effect |
|------|-------------|--------|
| `--project-root PATH` | both | Project root (default: `resolve_project_root()`, usually cwd) |
| `--lean-dir REL` | both | Lake workspace under project root (default `.`; requires `lakefile.lean` or `lakefile.toml`) |
| `--target TARGET` | both | Repeatable `lake build` target |
| `--theorem MODULE.DECL` | both | Repeatable target theorem; order preserved, then auto-discovered statements |
| `--statements-dir REL` | both | Discover `theorem` declarations under this path inside the workspace |
| `--allow-sorry` | `check` | Allow `sorry`/`admit` and `sorryAx` in the axiom audit |
| `--allow-native-decide` | both | Allow `native_decide` in static scans |
| `--format plain\|json` | `check` | Report format (default `plain`) |

There is no `--normalize` flag; measure always uses `score = 100 * targets_proved + 5 * lemmas_proved - 2 * sorry_count`.

## Exit codes

| Command | Code | When |
|---------|------|------|
| `lean check` | `0` | Clean build, no forbidden constructs, axiom audit ok or skipped |
| `lean check` | `1` | Build/scan/audit failure, or `LeanWorkspaceError` |
| `lean check` | `124` / `130` | `lake build` timed out or interrupted (from `LeanCheckReport.exit_code`) |
| `lean measure` | `0` | JSON printed (including when `constraints.build_ok` is false) |
| `lean measure` | `1` | `LeanWorkspaceError` (missing workspace or lakefile) |

## Output

- **`lean check`:** Human-readable summary (`--format plain`) or a JSON object with `ok`, `exit_code`, `workspace`, `build`, `findings`, `theorems`, and `axiom_audit`.
- **`lean measure`:** A single JSON object on stdout with `score`, `valid`, `constraints`, and `parts` (iteration measure contract).

Tests: `tests/test_lean_cli.py`.