# Cloud task holds

When a cloud cycle ends with `PreconditionFailure` or `CloudOutcome(kind="remote_failure")`, the run loop **holds** that task for the rest of the invocation so other eligible work can continue. When only held tasks block further work, the run stops with exit code 6 (`cloud-held-exit.md`). Phase-gate interaction with holds is a separate task.

## When a hold applies

`run_cloud_cycle` still returns the executor outcome unchanged. Immediately afterward, `_hold_failed_cloud_task` in `loop.py` runs when the outcome is not `finished`:

| Outcome | Task store | Cloud record `last_error` | Runtime fact |
|---------|------------|---------------------------|--------------|
| `PreconditionFailure` | `pending` | precondition `reason` (no open attempt) | none |
| `remote_failure` | `pending` (resets from `in-progress`) | already set by `execute_cloud_task` | `cloud task <id> remote failure: <error>` when `[memory] auto_runtime_facts` is on |

A held cycle still counts as one `--cycles` step. The latest failure remains on `RunLoopResult.cloud_outcome`.

## In-memory state

- `HeldTask(task_id, reason, advice)` is stored on `RunLoopResult.held` for the run only; nothing is persisted as a hold between invocations.
- The task id is added to the same `resume_exclude` set `--resume` uses (`task_selection.resolve_cycle_task` → `exclude_task_ids`), so it is not selected again this run.
- The loop logs `task <id> held: <reason>; <advice>` (advice omitted when empty).

## Preconditions without SDK

When `[cloud]` is disabled or repo checks fail, `execute_cloud_task` never calls the SDK. The cycle still marks the task `in-progress` briefly, then the hold path resets it to `pending`.

## Tests

`tests/test_cloud_cycle.py` covers disabled cloud with local follow-ups, remote `error`, and `needsRepo` with a dirty tree.