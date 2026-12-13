# `cyclopsctl upgrade`

`src/cyclopsctl/upgrade_cli.py` registers `upgrade` and runs `run_upgrade_command`. `cli.py` lists `upgrade` in `_KNOWN_COMMANDS` and dispatches to that function, so a bare `cyclopsctl upgrade` is not rewritten to `launch`.

The command calls `assess_project_upgrade` and, on the apply path, `apply_project_upgrade`. It does not import the Cursor SDK.

## Command

```bash
cyclopsctl upgrade [--check] [--yes] [--project-root PATH] [--plain]
```

| Flag | Effect |
|------|--------|
| `--check` | Print status or the plan. Write nothing. |
| `--yes` | Apply without reading a confirmation line. |
| `--project-root PATH` | Project root (default: `resolve_project_root()`, usually cwd). |
| `--plain` | Plain text. Omit it for a Rich panel or table. |

## Exit codes

| Case | Exit | Writes |
|------|------|--------|
| Corrupt `.cyclopsctl/project.json` | 1 | Nothing. Stderr names `project.json` and the validation error. |
| Directory is not a cyclopsctl project | 0 | Nothing. Tells the operator to run `cyclopsctl init`. |
| Recorded layout is newer than this install | 1 | Nothing. Names both layout versions and the installed package version. |
| `--check`, nothing to upgrade | 0 | Nothing. `Project is up to date (layout v<n>, cyclopsctl <ver>).` plus advisories. |
| `--check`, upgrade pending | 2 | Nothing. Layout summary, each pending migration (paths and details), advisories. |
| Apply, already current including `cyclopsctlVersion` | 0 | Nothing. Same up-to-date line plus advisories. |
| Apply, only `cyclopsctlVersion` differs | 0 | Rewrites `project.json` via `apply_project_upgrade`. One confirmation line. No `[y/N]` prompt. |
| Apply while an agent session or live run is active | 1 | Nothing. Prints `OperatorCommandRefused`. |
| Apply, no TTY, no `--yes` | 1 | Nothing. `cyclopsctl: error: upgrade requires --yes when there is no terminal.` |
| Apply, TTY, answer is not `y` or `yes` | 1 | Nothing. Prompt is `Apply <n> upgrade(s) to this project? [y/N] `, then `Upgrade cancelled.` |
| Apply, `--yes` or confirmed | 0 | Migrations in registry order, then per-migration changed and backup paths, then advisories. |

No TTY means `not stdin.isatty()` (a stream with no `isatty` is treated as non-interactive). Advisories alone do not make `--check` exit 2.

## Tests

`tests/test_upgrade_cli.py` covers the known-command check, `--check` exits 0 and 2, corrupt metadata, a newer layout, non-TTY refusal, `--yes`, interactive `n` and `y`, and a second run that reports up to date.
