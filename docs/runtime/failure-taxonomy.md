# Failure taxonomy

`classify_exception()` in `errors.py` maps a raised exception to one `FailureClass` and a non-empty reason so later loop, crash-report, and desk code can share one classification. This module does not write crash bundles or change retry behavior.

## Classes

| `FailureClass` | Value | When |
|----------------|-------|------|
| `INFRA_TRANSIENT` | `infra_transient` | Host pressure, `SdkBridgeError`, a transient bridge or transport drop, or `OSError` / `TimeoutError` / `subprocess.TimeoutExpired` |
| `TASK_EXECUTION` | `task_execution` | Path breach, task commit, parallel checkout, verification, and handover failures, plus any other `AgentRunError` |
| `ORCHESTRATOR_INTERNAL` | `orchestrator_internal` | Any other `Exception` (`AttributeError`, `KeyError`, `TypeError`, `ValueError`, `RuntimeError`, and so on) |
| `OPERATOR_REQUIRED` | `operator_required` | Config, `EnvLoadError`, preflight, phase definition, `TaskSelectionError`, parse cancel, blocked queue, and agent billing, non-transient startup, or unrecoverable auth |

`TimeoutError` is an `OSError`, so the stdlib branch covers both.

## Agent runs

`AgentRunError` is classified in this order:

1. `is_host_pressure` → `INFRA_TRANSIENT`
2. Billing text (`is_opus_billing_failure` on `result_detail`, else the message) → `OPERATOR_REQUIRED`
3. Unrecoverable auth in `bridge_error_code`, `result_detail`, or the message (authentication, login, API key, forbidden, `permission_denied`) → `OPERATOR_REQUIRED`
4. `is_transient_agent_failure` (empty-detail run drop or a retryable startup transport error) → `INFRA_TRANSIENT`
5. `RunFailureKind.STARTUP` that is not transient → `OPERATOR_REQUIRED`
6. Otherwise → `TASK_EXECUTION` (including budget cancellation)

Auth is checked before the transient helper so an empty-detail authentication rejection is operator-required, not a bridge blip. Rate-limit refusals stay transient when `is_transient_agent_failure` says so.

## Stopped runs

`RunInterruptedError` is not a `FailureClass`. Callers record it as `"stopped"` before calling `classify_exception`. Passing it in raises `TypeError`. The same applies to non-`Exception` base exceptions such as `KeyboardInterrupt`.

## Tests

`tests/test_failure_taxonomy.py` covers each custom type, the stdlib branches, the `AgentRunError` order above, and `write_internal_error_bundle` (crash bundle + failed state). Bundle behavior is documented in `internal-error-bundle.md`.

## Internal crash bundles

`classify_exception` does not write files. For `ORCHESTRATOR_INTERNAL` exits, `failure_report.write_internal_error_bundle` records a log bundle and sets `state.json` to `failed` with `error_type` and `internal_error_bundle`. See `internal-error-bundle.md`.
