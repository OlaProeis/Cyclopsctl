# Maintenance metrics and test-weakening detection

Pure parsers in `maintenance.py` for the verification-health work in `docs/archive/prd-verification-health.md`. They have no I/O and no agent calls. `loop.py` maintenance gates and verify-fix preservation wire these in follow-up tasks.

## `VerificationMetrics`

Frozen dataclass summarizing a full verification run:

| Field | Meaning |
|-------|---------|
| `runner` | `"pytest"`, `"cargo"`, `"go"`, `"jest"`, or `"unknown"` |
| `total` | Collected or executed test count when parseable |
| `passed` / `failed` / `skipped` | Runner summary counts (`skipped` folds in pytest `xfailed`, cargo `ignored`, jest `todo`) |
| `filtered_out` | Pytest deselected or cargo `filtered out` (default `0`) |
| `failed_tests` | Sorted failing test IDs from `extract_failure_signature` |
| `failure_signature` | SHA-256 over those IDs, or `None` when no structured failures |

## `parse_verification_metrics`

```text
parse_verification_metrics(text: str) -> VerificationMetrics
```

Runner detection order (first match wins):

1. **Cargo** — any `test result: … passed; … failed; … ignored; … measured; … filtered out` line; multiple crates are summed.
2. **Pytest** — summary line with `passed`/`failed`/`skipped`/`xfailed`/`errors`/`deselected`, or `collected N items`, or a pytest-style footer. `skipped` in metrics is `skipped + xfailed`; `filtered_out` is deselected. `total` prefers `collected N` when present, otherwise `passed + failed + skipped + xfailed + errors`.
3. **Go** — counts `--- PASS:`, `--- FAIL:`, and `--- SKIP:` lines (multiline-safe).
4. **Jest / Vitest** — `Tests:` (Jest) or indented `Tests` (Vitest) summary fragment; `skipped` includes `todo`.
5. **Unknown** — all counts `None`, `filtered_out=0`, empty `failed_tests`.

Failure IDs and signature always come from `extract_failure_signature` in `verification.py` (see `docs/runtime/verification-failure-signatures.md`).

## `detect_test_weakening_in_diff`

```text
detect_test_weakening_in_diff(diff_text: str) -> tuple[str, ...]
```

Scans unified-diff **added** lines (`+`, not `+++`) and returns human-readable reasons (empty tuple when clean).

| Context | Triggers |
|---------|----------|
| `pyproject.toml`, `pytest.ini`, `setup.cfg` | Added `addopts`, `norecursedirs`, or `testpaths` assignments |
| Test paths | Added skip/ignore directives: `@pytest.mark.skip`, `@pytest.mark.xfail`, `pytest.skip(`, `#[ignore]`, `.skip(`, `t.Skip(` |

Test file paths use `is_test_or_fixture_path` from `task_commit.py`, plus any path containing `/tests/` (Rust integration tests under `crates/.../tests/`).

Production-file edits and assertion-only test fixes do not produce findings.

## Tests

`tests/test_maintenance.py` — pytest/cargo/go/jest/vitest metrics samples, unknown output, and weakening vs clean diffs.