# Run startup guards (`cli.py`)

`_execute_loaded_run` applies four startup guards before the SDK bridge starts an agent.

## Complexity / model-tier validation

On live runs (skipped on `--dry-run`), `_validate_complexity_at_startup(config)` checks that every pending task on the active tag (or the pinned `--task-id`) has a complexity score or capability tier before launching agents:

- If the tag's complexity report file is missing but tasks in `tasks.json` already carry `modelTier` fields, it hydrates/writes the per-tag report from those task records.
- If the report file is corrupt JSON, or if any runnable pending task (excluding `done`, `cancelled`, and `deferred`) still lacks a tier/score, it raises `ConfigError` and exits **2** with remediation pointing to `cyclopsctl analyze-complexity`.

## Dirty source tree

`_tracked_dirty_source_paths` runs `git status --porcelain --untracked-files=no` only when `git rev-parse --show-toplevel` is this project root. It drops `.cyclopsctl/` state, untracked paths, and bookkeeping (`README.md`, `CHANGELOG.md`, `ai-context.md`, `docs/`, and `ai-context/topics/<id>.md`).

- `[git] require_clean_start = true`: print those paths to stderr and return **1**.
- Default `false`: log one warning, `<count> pre-existing dirty source file(s)`, and continue. A count of zero stays quiet.

## Desk restart banner

When `CYCLOPSCTL_DESK_RUN_ID` is set, `_consume_desk_restart_context` calls `load_and_consume_restart_context`, which deletes `.cyclopsctl/desk/restart-context/<run-id>.json`. A loaded file logs and prints:

`Resumed by desk (restart #N after <error_type>: <reason>)`

`N` is the file's `attempt`. The snapshot is handed to `run_cycles` once so `_run_cycle_loop` can still call `apply_restart_context_tier` after the file is gone. Writing that file is the desk's job.

## Internal-error bundle

Exceptions that escape the run `try` and are not already handled (`RunInterruptedError`, `AgentRunError`, `SdkBridgeError`, `KNOWN_RUN_ERRORS`) go through `classify_exception`. `FailureClass.ORCHESTRATOR_INTERNAL` calls `write_internal_error_bundle` and prints:

`cyclopsctl: error: internal error (<ErrorType>); see .cyclopsctl/logs/internal-error-<stamp>.txt`

Other classes use the normal `_log_and_exit` path. The process exit code is `exit_code_for` (general failures are **2**).

## Tests

`tests/test_cycle_recovery.py` covers refusal, the dirty-count warning, banner text, file deletion, and the snapshot passed into the run. `tests/test_failure_taxonomy.py` covers bundle creation from an escaping `RuntimeError`.
