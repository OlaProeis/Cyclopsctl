# Recovery `retry_with_fallback_model` in the run loop

When the recovery agent returns `retry_with_fallback_model` (see `docs/tasks/recovery-agent.md`), `_run_cycle_loop` retries the affected task on the next cross-provider model instead of re-raising immediately. This path complements automatic fallback inside `_run_implementation_phase` for in-flight content refusals (`docs/runtime/cross-provider-fallback.md`).

## Resume actions

`retry_with_fallback_model` is in `_RECOVERY_RESUME_ACTIONS` with `resolved` and `widen_paths`. `_invoke_run_recovery` still runs handover refresh and guard reset when the fallback step is resumable.

`RunLoopResult.recovery_attempts` increments for all three actions.

## Per-task state in `_run_cycle_loop`

| Map | Purpose |
|-----|---------|
| `excluded_models_by_task` | Model ids to skip for each task id after a recovery-chosen fallback |
| `fallback_notes_by_task` | One-shot resume text for the next implementation attempt on that task |

On `retry_with_fallback_model`:

1. Resolve `target_task_id` from the recovery JSON (or the single affected task).
2. Require `failed_model_id` from the active turn (routed model passed into `_offer_exception_recovery`).
3. Add `failed_model_id` to `excluded_models_by_task[target_task_id]`.
4. Call `model_router.next_fallback_model(failed_model_id, excluded_model_ids=...)`. If `None`, log a warning and treat recovery as **not** resumable (original exit is preserved).
5. Store `_recovery_model_fallback_resume_note` in `fallback_notes_by_task` (diagnosis + instruction to finish partial working-tree work on the fallback model).

When the loop calls `_run_cycle_with_retry`, it passes `excluded_models=excluded_models_by_task.get(task_id)` and `fallback_resume_note=fallback_notes_by_task.pop(task_id, None)` into `_run_single_cycle` → `_run_implementation_phase`.

After a task turn counts as **done**, `excluded_models_by_task.pop(task_id, None)` clears exclusions for that task.

## Tests

`tests/test_loop_recovery.py` — recovery returns `retry_with_fallback_model` for task 24 after a Neon-routed `AgentRunError`; second cycle receives `{gemini-4-neon}` in `excluded_models` and a Grok-oriented resume note; no fallback left re-raises the original error.