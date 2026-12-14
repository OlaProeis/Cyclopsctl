# Lean 4 Lake Build, Check, and Measure

Module: `src/cyclopsctl/lean.py`  
Tests: `tests/test_lean.py`  
Scanner and axiom audit: `docs/tasks/lean-verification.md`

Operator CLI: `docs/cli/lean-cli.md` (`src/cyclopsctl/lean_cli.py`).

## Workspace and targets

`resolve_lake_workspace(project_root, lean_dir=".")` resolves `project_root / lean_dir` and requires `lakefile.lean` or `lakefile.toml`. A missing directory or manifest raises `LeanWorkspaceError`.

`discover_target_theorems` keeps explicit theorem names in order, then appends `theorem` declarations under `statements_dir` (relative to the Lake workspace, not escaping it). Qualified names are `<module>.<namespace-qualified-name>`, where the module is the `.lean` path relative to the workspace.

## `run_lake_build`

Runs `["lake", "build", *targets]` with `cyclopsctl.subprocess_util.run_text` unless `run_fn` is injected. Default timeout is 300 seconds.

- Timeout (`subprocess.TimeoutExpired`) returns `LakeBuildResult` with `returncode` 124 and `timed_out=True`.
- `interrupt()` true before launch returns `returncode` 130 and `interrupted=True` without starting the process.
- `OSError` is a failed result (`returncode` 1), not a raised error.

## `lean_check`

Order: `lake build`, then the static cheat scan, then `audit_lean_axioms` when the build succeeded and at least one target theorem was resolved. The axiom audit is skipped after a failed, timed-out, or interrupted build.

`LeanCheckReport.exit_code` is 0 only when the build succeeded, the scan is empty, and the audit is missing or `ok`. Timeout is 124, interrupt is 130, and every other failure is 1.

## `lean_measure`

Returns the measure payload `{score, valid, constraints, parts}`:

- `score = 100.0 * targets_proved + 5.0 * lemmas_proved - 2.0 * sorry_count` (no normalize flag).
- `targets_proved`: target theorems that `lake build` and the axiom audit both accept with only standard axioms, and whose source body has no `sorry` or `admit` when the declaration is in the workspace.
- `lemmas_proved`: non-target `theorem` and `lemma` declarations whose body has no `sorry`/`admit` and passes the static cheat scan.
- `sorry_count`: `sorry` and `admit` tokens in stripped workspace sources (excluding `.lake/`, `.git/`, `.cyclopsctl/`).
- `cheat_violations`: static cheat findings other than `sorry`/`admit`, plus `Lean.ofReduceBool` and `Lean.trustCompiler` tokens.
- `valid` is false when `cheat_violations > 0` or any audited target has a disallowed axiom. `constraints` reports `build_ok`, `no_cheat_axioms`, and `no_forbidden_syntax`. A failed build sets `build_ok` false and `targets_proved` to 0 without by itself clearing `valid`.
