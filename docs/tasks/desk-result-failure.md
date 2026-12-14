# Desk result failure class and fingerprint

When desk integration is on, `run_with_result` in `desk_run.py` writes `.cyclopsctl/desk/results/<run-id>.json` once. Failures add `failure_class` and `failure_fingerprint`. An orchestrator-internal exception also records the crash-bundle filename. Restart decisions that consume these fields live in `desk.py` (`docs/tasks/desk-restart.md`). Outcome mapping itself stays in `map_run_command_result` (`docs/tasks/desk-run.md`).

Because `cli._execute_loaded_run` catches most errors and returns an exit code rather than letting them escape, `cli._dispatch_loaded_run` passes a stdlib-only `RunOutcomeReport` instance into both `_execute_loaded_run` and `run_with_result(outcome_report=...)`. Every CLI exit path records the underlying `exception`, `reason`, active `task_id`, `cycles_finished`, and any already-written `internal_error_bundle` on that report so `run_with_result` classifies the true error and reports accurate cycle progress.

## Fields

Present only when at least one of class, fingerprint, or bundle name is non-empty, so a clean `completed` or `stopped` file keeps the original keys.

| Field | Value |
|-------|--------|
| `failure_class` | `infra_transient`, `task_execution`, `orchestrator_internal`, `operator_required`, or `""` |
| `failure_fingerprint` | 16 hex chars, SHA-256 of the JSON array `[error_type, task_id, first_line]`, or `""` |
| `internal_error_bundle` | Filename only (`internal-error-<UTC>.txt`), only for `orchestrator_internal` when the write succeeds |

`task_id` in the fingerprint array is JSON `null` when the run has no task id. The first line is the mapped `reason` **before** it is replaced with the bundle sentence. A blank `error_type` and a blank reason produce an empty fingerprint even when `task_id` is set, so a stop does not look like a repeated failure.

## Classification

`classify_exception` (`docs/runtime/failure-taxonomy.md`) is imported inside the failure path, not at module import, so `desk_run` still does not load `runner` or `failure_report` at import time (`docs/testing/desk-import-boundary-tests.md`).

| Outcome | `failure_class` |
|---------|-----------------|
| `stopped` (`RunInterruptedError` or exit 130) | `""` — not passed to `classify_exception` |
| `sharing_lock` (`is_transient_replace_lock`) | `""` — not passed to `classify_exception` |
| `host_pressure` | `infra_transient` without calling `classify_exception` |
| `completed` | `""` |
| Any other caught `Exception` | `classify_exception(...).value` |
| `needs_operator` with no exception | `operator_required` |

`KeyboardInterrupt` and other non-`Exception` `BaseException` values are not classified (that call raises `TypeError`).

## Internal error bundle

When the class is `orchestrator_internal`, `_failure_fields` reuses `existing_bundle` (from `RunOutcomeReport.internal_error_bundle` when `cli._exit_orchestrator_internal` already wrote the crash bundle) rather than creating a duplicate file. Otherwise `run_with_result` calls `write_internal_error_bundle` (`docs/runtime/internal-error-bundle.md`) with the project root taken from `desk_dir` (`.cyclopsctl/desk` → parent of `.cyclopsctl`). `tag` and `task_id` are the values passed into `run_with_result`.

On success the result `reason` becomes:

`internal error (<ErrorType>); see .cyclopsctl/logs/<bundle filename>`

A failed bundle write is logged and leaves `internal_error_bundle` unset; the result file is still written. The fingerprint stays on the original reason, so the timestamp in the log name does not change it.

## Tests

`tests/test_desk.py` covers an `OSError` (`infra_transient`, stable fingerprint), a sharing-lock `PermissionError` (empty class), a `RuntimeError` (bundle file plus the reason sentence), and `RunInterruptedError` (no failure keys). `tests/test_desk_import_boundary.py` still imports `desk_run` in a fresh interpreter.
