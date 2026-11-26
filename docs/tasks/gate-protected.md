# Gate protected-file hashing

SHA-256 content hashes for `gate.protected` paths (`docs/archive/prd-math.md` gate evaluation step 1). Cyclopsctl records hashes before agents run and detects drift at gate evaluation without invoking mechanical checks.

## Definitions

`phases.json` lists project-relative paths on each gate's `protected` array. Runtime digests live in `GateRuntimeState.protected_hashes` (`protectedHashes` in `phase-state.json`). See `docs/tasks/phase-state.md`.

## Module

`src/cyclopsctl/phases/protected.py` uses `sha256_file` from `project_setup.py`.

| API | When |
|-----|------|
| `record_protected_hashes_at_cycle_start` | Start of each agent task cycle (`loop.py`; see `docs/tasks/phase-agent-guard.md`) |
| `record_missing_protected_hashes` | Per-gate: hash existing files that lack a stored digest |
| `check_gate_protected_files` | Gate evaluation step 1 (task 15 `evaluate.py`): record missing hashes, then compare |
| `refresh_protected_hashes` | `phases reopen`: replace stored digests with the current content of existing protected files |
| `apply_protected_violation` | Set `state: waiting`, `waitingFor: protected`, reason `protected file changed: <path>` |
| `ProtectedFileViolation` | Returned when a path is missing or its content changed |

Recording only touches paths that **exist on disk** and have no entry yet; absent files are not hashed until evaluation.

At evaluation, a missing file or hash mismatch yields a violation; the mechanical command does not run. `phases reopen` calls `refresh_protected_hashes` so the next evaluation sees the files the operator accepted (`docs/tasks/phases-cli.md`).

## Tests

`tests/test_gate_protected.py` — cycle-start recording, content drift, unchanged pass-through, and missing-file violation.