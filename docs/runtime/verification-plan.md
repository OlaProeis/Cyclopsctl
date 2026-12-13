# Verification plan resolution

`resolve_verification_plan` in `verification.py` is a pure, filesystem-checked mapper from task `paths` and changed files to a `ResolvedVerificationPlan`. The cycle loop does not call it yet.

## Result

| Field | Meaning |
|-------|---------|
| `tier` | `"targeted"`, `"full"`, or `"skip"` |
| `command` | Shell command, or `None` when skipped |
| `target_files` | Relative paths substituted or discovered (empty for a literal `targeted_command` and for full/skip) |
| `reason` | Why that tier was chosen |

## Order

1. **Force full** when `is_tag_complete_check` and `full_on_tag_complete`, or `mode == "full"`, or `full_every_n_cycles > 0` and `(completed_since_full + 1) >= full_every_n_cycles`. `full_every_n_cycles = 0` disables the periodic trigger. The command is the supplied `full_command`.
2. **Docs-only skip** when `changed_paths` is non-empty and every changed path is under `docs/` or `ai-context/`, is `README.md` or `CHANGELOG.md`, or ends in `.md`. `task_paths` are not consulted. Tier `skip`, `command` is `None`.
3. **Targeted discovery** over the union of normalized `task_paths` and `changed_paths`, dropping `.cyclopsctl/` and the same bookkeeping docs. Paths outside the project root are dropped.
4. **Safe fallback** to `tier="full"` with `full_command` when a production source file (`.py`, `.rs`, `.go`, or JS/TS) remains and no targeted command could be built. Otherwise `skip` (`no production changes to verify`).

## Commands

- **`targeted_command` without `{files}`** is returned as-is (`target_files` empty).
- **`targeted_command` with `{files}`** substitutes shell-quoted matches from the toolchain detected in `full_command`. Pytest lists are capped at 25. No matches fall through to the safe fallback.
- **Pytest** (`pytest` in `full_command`): existing `test_*.py` / `*_test.py` candidates, plus files under `tests/` named `test_<stem>.py`, `test_<stem>_*.py`, or `test_*_<stem>.py`. `conftest.py` is excluded. Command is `<prefix> -q <files>` where `<prefix>` keeps the interpreter through the `pytest` token (`python -m pytest` when the token is missing). At most 25 paths, sorted.
- **Cargo** (`cargo test`): one `src/<mod>.rs` module file (not `lib.rs`, `main.rs`, or `mod.rs`) becomes `cargo test <mod>`. Otherwise the nearest `[package] name` in a `Cargo.toml` becomes `cargo test -p <crate>` (sorted, repeated `-p` when several crates match).
- **Go** (`go test`): unique parent directories of existing `.go` files become `go test ./<dir>/...` (root files use `./...`).
- **Jest / Vitest**: existing `*.test.*` / `*.spec.*` candidates, same-directory and `__tests__` siblings, and `src/...` mirrored under `tests/`. Command is `<prefix> <files>` (`npx vitest`, `jest`, and so on).

Production source with zero matches does not invent a targeted command.

## Tests

`tests/test_verification_tiers.py` covers pytest, cargo, go, vitest, custom templates, docs-only skip, periodic and tag-complete full runs, and the safe fallback, using `tmp_path`.

Related: `verification-tiers.md` (config keys), `orchestrator-verification.md` (how a chosen command is executed once the loop is wired).
