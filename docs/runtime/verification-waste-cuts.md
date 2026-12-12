# Verification waste cuts (loop wiring)

Orchestrator verification can run the full suite several times per cycle (initial → optional flake → verify-fix → post-fix re-run). Task wiring in `loop.py` drops redundant runs when the failure pattern is already known or the fix agent changed nothing on disk.

## Skip post-fix re-run on an unchanged tree

Before each `session.run_verify_fix(...)`, `_run_orchestrator_verification` captures `before_fix_digest = capture_worktree_content_digest(config.project_root)` (see `worktree-content-digest.md`).

After the fix agent finishes and interrupt checks pass, `worktree_contents_changed_since(project_root, before_fix_digest)` runs:

| Result | Behavior |
|--------|----------|
| `False` | Log warning (`cycle_number`, `task_id`, `attempt`), **break** out of the fix loop without calling `_run(..., run_kind="fix")` |
| `True` or `None` | Re-run the suite as before (`None` is conservative — still re-run) |

## Skip redundant flake retry across cycles

`_run_cycle_loop` keeps per-invocation state in `verification_baseline: dict[str, str | None]` with key `prior_red_signature`.

`_sync_prior_red_signature` updates it from the **final** orchestrator verification result each cycle:

- Green suite → `prior_red_signature = None`
- Still red → SHA-256 from `extract_failure_signature` on the result tail/log (`verification-failure-signatures.md`)

On the next cycle's **initial** red run, the immediate flake repeat runs only when **all** hold:

- `[verification] flake_retry` is `true` (default)
- The result is an ordinary failure (not timeout, interrupt, or launch error)
- The current signature is `None` **or** differs from `prior_red_signature`

When the signature matches the prior cycle's deterministic failure, cyclopsctl logs a warning (including `matching_failures` count) and proceeds to verify-fix without a flake log.

`flake_retry = false` skips the flake repeat entirely; ordinary failures go straight to verify-fix.

## Run kinds and dashboard phase

Initial, flake, and post-fix suite runs pass `run_kind` and `expect_fix` into `log_suite_start` / `log_suite_result` so the TUI and JSONL distinguish them. Details: `verification-run-kind.md`.

## Modules and tests

| Piece | Location |
|-------|----------|
| Digest helpers | `git_summary.py` |
| Signature extraction | `verification.py` |
| Loop wiring | `loop.py` (`_run_orchestrator_verification`, `verification_baseline` in `_run_cycle_loop`) |

`tests/test_flake_retry.py` and `tests/test_verification.py` cover zero-edit verify-fix skips, dirty-tree re-runs, signature-based flake skip on cycle 2, new failure IDs re-enabling flake, and `flake_retry = false`.