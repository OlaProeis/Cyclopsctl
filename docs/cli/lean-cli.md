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
| `--allow-sorry` | `check` | Allow `sorry`/`admit` in the static scan and `sorryAx` in the axiom audit |
| `--allow-native-decide` | both | Allow `native_decide` in static scans |
| `--format plain\|json` | `check` | Report format (default `plain`) |

There is no `--normalize` flag; measure always uses `score = 100 * targets_proved + 5 * lemmas_proved - 2 * sorry_count`.

## Check pipeline and axiom audit

`lean check` runs in order:

1. **`lake build`** — optional repeated `--target` values; default timeout 300s (exit `124` on timeout, `130` when interrupted before launch).
2. **Static cheat scan** — every `.lean` file in the workspace except `.lake/`, `.git/`, `.cyclopsctl/`, and symlinks. Flags forbidden syntax unless opted in (see table below).
3. **Kernel axiom audit** — only when the build succeeded and at least one target theorem was resolved. Writes `.cyclopsctl/tmp/lean-audit.lean` with `import` and `#print axioms <decl>`, runs `lake env lean`, parses output, and validates axioms per declaration.

| Construct | Static `kind` | Default |
|-----------|---------------|---------|
| `axiom ` declarations | `axiom` | Reject |
| `@[extern` | `extern` | Reject |
| `implemented_by` | `implemented_by` | Reject |
| `unsafe def` / `unsafe theorem` | `unsafe` | Reject |
| `opaque ` | `opaque` | Reject |
| `native_decide` | `native_decide` | Reject unless `--allow-native-decide` |
| `sorry` / `admit` | `sorry` / `admit` | Reject unless `--allow-sorry` |

**Allowed kernel axioms** (always): `propext`, `Classical.choice`, `Quot.sound`. **`validate_axioms`** also allows `sorryAx` when `--allow-sorry` is set. Any other name — including `Lean.ofReduceBool`, `Lean.trustCompiler`, and custom axioms — fails the audit.

Without `--allow-sorry`, target theorems must depend only on the standard trio (or `sorryAx` when allowed). The audit is skipped when the build fails or no target theorems are resolved.

## Exit codes

| Command | Code | When |
|---------|------|------|
| `lean check` | `0` | Clean build, no forbidden constructs, axiom audit ok or skipped |
| `lean check` | `1` | Build/scan/audit failure, or `LeanWorkspaceError` |
| `lean check` | `124` / `130` | `lake build` timed out or interrupted (from `LeanCheckReport.exit_code`) |
| `lean measure` | `0` | JSON printed (including when `constraints.build_ok` is false) |
| `lean measure` | `1` | `LeanWorkspaceError` (missing workspace or lakefile) |

## Output

### `lean check` (`--format plain`)

Human-readable lines: overall status and exit code, workspace path, theorem list, build result, forbidden-construct listing, and axiom audit summary (per-declaration disallowed axioms on failure).

### `lean check` (`--format json`)

Single JSON object on stdout:

| Field | Type | Meaning |
|-------|------|---------|
| `ok` | bool | Overall pass (same semantics as exit code 0) |
| `exit_code` | int | Process exit code the CLI returns |
| `workspace` | string | Resolved Lake directory |
| `error` | string \| null | Top-level summary when failed |
| `build` | object | `ok`, `returncode`, `error`, `timed_out`, `interrupted` |
| `findings` | array | Static scan hits: `path`, `line`, `kind`, `snippet` |
| `theorems` | array of strings | Resolved target qualified names |
| `axiom_audit` | object \| null | Omitted or null when skipped; else `ok`, `declarations` (each with `declaration`, `axioms`, `disallowed_axioms`, `ok`), `missing_declarations`, `audit_file`, `returncode`, `error` |

### `lean measure`

One JSON object on stdout (iteration measure contract):

| Field | Type | Meaning |
|-------|------|---------|
| `score` | number | `100 * targets_proved + 5 * lemmas_proved - 2 * sorry_count` |
| `valid` | bool | `false` when `cheat_violations > 0` or any audited target has disallowed axioms |
| `constraints` | object | `build_ok`, `no_cheat_axioms`, `no_forbidden_syntax` (booleans) |
| `parts` | object | `targets_total`, `targets_proved`, `lemmas_proved`, `sorry_count`, `cheat_violations` |

A failed `lake build` sets `constraints.build_ok` to false and `targets_proved` to 0; stdout still prints JSON and the CLI exits `0`.

Tests: `tests/test_lean_cli.py`.