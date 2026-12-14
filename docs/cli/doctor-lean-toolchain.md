# Doctor Lean toolchain check

When a Lake manifest exists (`lakefile.lean` or `lakefile.toml` at the project root or under `lean/`), `run_diagnostics` calls `check_lean_toolchain` in `doctor.py`. Non-Lean projects omit every Lean row (no noise).

## When it appears

`find_lake_workspace` resolves the workspace at the repo root first, then `lean/`. If neither location has a lakefile, the check returns an empty list.

| Row | Outcome | Meaning |
|-----|---------|---------|
| **Lean toolchain** | `[PASS]` | `lake` and `lean` are on `PATH`, commands succeed, and `lean --version` matches `lean-toolchain` when that file is present |
| **Lean toolchain** | `[FAIL]` | `lake` or `lean` missing, command failed, unparsable version, or version mismatch vs `lean-toolchain`; elan install / `elan toolchain install` remediation |
| **Lean elan** | `[NOTE]` | Omitted when `elan` is on `PATH`; shown when `lake`/`lean` work but `elan` is missing |
| **Lean Mathlib cache** | `[NOTE]` | `lakefile.*` mentions `mathlib` and `.lake/packages/mathlib` is absent; remediation `lake exe cache get` from the workspace directory |

FAIL rows use exit code **2** with other non-startup doctor failures. NOTE rows keep `passed=True`.

## Test hooks

`check_lean_toolchain` accepts injectable `which` and `runner` (subprocess). `run_diagnostics` passes `which` and optional `lean_runner` so unit tests need no installed Lean toolchain.

## Related

| Symbol | Module |
|--------|--------|
| `find_lake_workspace`, `check_lean_toolchain` | `doctor.py` |
| `cyclopsctl lean check` / `lean measure` | `lean_cli.py` |

See also: `docs/cli/doctor-cli.md`, `docs/cli/lean-cli.md`.