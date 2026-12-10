# Exception recovery task scoping

When a recoverable error escapes a task turn inside `_run_cycle_loop`, `_offer_exception_recovery` builds arguments for `run_recovery` so the diagnostic packet names the failing task and model.

## `_offer_exception_recovery`

Defined inside `_run_cycle_loop` and invoked at task-scoped `except` boundaries (parallel resume, batch planning, parallel batch, and `_run_cycle_with_retry`).

Optional parameters:

| Parameter | Role |
|-----------|------|
| `fallback_task_id` | Active parent task id when the loop already selected `lookup.task` |
| `failed_model_id` | Routed model for that turn (`model_router.route(lookup.task.numeric_id).model.id`) |

After `_recovery_case(exc)` maps the exception:

1. **Affected tasks** — start from `_affected_task_ids(exc)` (reads `task_id`, `caller_task_id`, `owner_task_ids` on the exception). When that tuple is empty and `fallback_task_id` is set, use `(fallback_task_id,)`. This covers `AgentRunError`, which has no `task_id` attribute but still needs a scoped recovery packet.
2. **Incident key** — when `incident_key` contains no `:` (for example `agent_run`, `verification_failed`, `task_commit`) and `affected_task_ids` is non-empty, scope to `f"{incident_key}:{affected_task_ids[0]}"`. Keys that already include `:` (for example `loop:9:4`, `gate:evaluate`) are left unchanged.
3. **Bridge code** — `bridge_error_code = getattr(exc, "bridge_error_code", None)` is forwarded with `failed_model_id` through `_resume_after_recovery` → `_invoke_run_recovery` → `run_recovery` → `build_diagnostic_packet`. See `docs/tasks/recovery-diagnostic-packet.md`.

Advance-when-idle and other non-task exception paths call `_offer_exception_recovery(exc)` without fallback parameters.

## Tests

`tests/test_loop_recovery.py` — `test_agent_run_error_recovery_packet_scoped_to_active_task` asserts `affected_task_ids`, scoped `incident_key`, `failed_model_id`, and `bridge_error_code` for an `AgentRunError` from `_run_cycle_with_retry`.