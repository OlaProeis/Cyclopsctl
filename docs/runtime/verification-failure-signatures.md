# Verification failure signatures and config flags

Pure helpers and optional `[verification]` flags used by the verification-health work in `docs/prd-verification-health.md`. Parsing and extraction live in `verification.py`; `loop.py` consumption (skip redundant flake retries, recovery escalation, fix-prompt splitting) is wired in follow-up tasks.

## `[verification]` flags

| Key | Default | CLI | Meaning |
|-----|---------|-----|---------|
| `flake_retry` | `true` | `verification_flake_retry` in the merged CLI map | When `false`, orchestrator verification must not run the immediate flake repeat (today’s loop still always retries once until wired). |
| `escalate_new_regressions` | `true` | `verification_escalate_new_regressions` | When `false`, suppress recovery escalation for new verification regressions under `on_failure = "continue"` (loop wiring pending). |

Both keys are strict TOML booleans: only `true` / `false` are accepted (not `1`, `"yes"`, and so on). Unknown `[verification]` keys still raise `VerificationConfigError`.

## `extract_failure_signature`

```text
extract_failure_signature(output_tail, *, log_path=None) -> (signature_sha256 | None, tuple[str, ...])
```

- **Input text:** If `log_path` is an existing file, read at most the last 256 KB (`FAILURE_SIGNATURE_LOG_TAIL_BYTES`); otherwise use `output_tail`.
- **Matchers (line-anchored, multiline):**
  - Pytest: `FAILED <nodeid>` (node id stops before whitespace or `-`).
  - Cargo test: `test <name> ... FAILED`.
  - Go test: `--- FAIL: <name>`.
  - Jest / Vitest: leading `FAIL`, `×`, or `✕` plus the rest of the line.
- **Normalization:** Backslashes in captured IDs become forward slashes; IDs are deduplicated and sorted.
- **Output:** SHA-256 hex over newline-joined sorted IDs, plus the ID tuple. When no line matches, returns `(None, ())` so unknown log formats never falsely suppress a flake retry.

## `extract_failing_test_files`

```text
extract_failing_test_files(failed_tests) -> tuple[str, ...]
```

Given runner test IDs from `extract_failure_signature`, returns sorted unique repo-relative paths when a file is present:

- Pytest `path/to/test.py::test_name` → `path/to/test.py`.
- Paths with `/` and a known test suffix (`.py`, `.ts`, `.tsx`, `.js`, `.jsx`, `.go`, `.rs`).
- Jest-style `src/foo.test.ts › suite › case` → `src/foo.test.ts`.

Cargo module paths, bare Go test names, and other IDs without a file path are omitted.

## `build_verification_fix_prompt`

Same-agent `verify-fix` follow-up text is built in `verification.py`. Callers pass the red `VerificationResult`, task id, and fix attempt counters as before.

Optional keyword arguments (backward compatible when both default empty):

| Parameter | When used |
|-----------|-----------|
| `new_failures` | Failing test IDs or paths introduced relative to a known baseline (loop wiring computes the set in a follow-up task). |
| `preexisting_failures` | Baseline failures the agent must not spend this round fixing. |

When `new_failures` is non-empty, the prompt inserts **before** the log tail:

1. **New failures introduced by this task (fix these)** — bulleted list of each entry.
2. A line that updating test or fixture files under `tests/` to match an intentional behavior change is allowed during `verify-fix`.
3. **Pre-existing baseline failures (leave alone)** — only when `preexisting_failures` is also non-empty.

When `new_failures` is empty, the prompt matches the legacy shape (rules block, full log path, output tail only). Loop tracking of `known_baseline_failures` and passing these lists from `loop.py` are out of scope for the prompt helper itself.

## Tests

`tests/test_verification.py` covers config defaults and strict-bool rejection, each runner format, log tail cap, log missing fallback, path normalization, and fix-prompt output (empty args unchanged; `new_failures` only; both failure lists). `tests/test_config.py` loads `flake_retry` / `escalate_new_regressions` from a project-root TOML.

## See also

- `runtime/orchestrator-verification.md` — orchestrator run flow and flake log naming.
- `prd-verification-health.md` — how signatures drive skip logic and recovery.