# Iteration planner add-patch apply

Validates a planner `{summary, ops}` reply and writes new deferred attempt tasks in one locked save. The agent run lives in `docs/tasks/iteration-planner-run.md`. An optional `IterationPlanSnapshot` restores `tasks.json` and `objectives.json` when they drifted and rejects the patch.

## Module

`src/cyclopsctl/iteration_plan.py`

| API | Role |
|-----|------|
| `parse_iteration_plan_patch` | Parse text or an agent run via `joined_assistant_text` and `extract_json_text` |
| `apply_iteration_plan_patch` | Validate and persist, or reject the whole patch |
| `IterationPlanPatchError` | Invalid ops, over cap, or a missing tag or objective |
| `AppliedIterationPlan` | Summary, added ids, promoted id, and the shared `attempt` |

`max_new_tasks` is the caller's `[iteration] max_new_tasks` value. The tag must already have an iteration objective.

## Ops

Only `add` is allowed. `edit` and `defer` are rejected. An empty `ops` list is rejected and does not write either file. Every `add` needs a non-empty `reason` and `ref`, plus a task object with `title`. Allowed task fields are `title`, `description`, `details`, `testStrategy`, `priority`, `dependencies`, optional `modelTier` (`low` / `medium` / `high` via `normalize_model_tier`), and optional legacy `complexity` (integer 1–10).

When `modelTier` is present it is validated and stored on the new task. When only `complexity` is set, `modelTier` is derived with `legacy_score_to_tier` and both fields are stored. When neither is set, cyclopsctl does not inject a default tier (unlike stuck replan’s `default_tier="medium"`). Invalid non-empty tier strings raise `IterationPlanPatchError`.

The model must not set `attempt`, `phase`, `executor`, `executorReason`, `needsRepo`, or `resultPath`. Cyclopsctl assigns:

- sequential ids after the current maximum
- one `attempt` for the whole patch: one more than the highest `attempt` already stored on the tag, or `1`
- `status` `deferred`

Dependencies may name only `ref` values from the same patch (forward refs included). A dependency on an existing task id, a self-dependency, or a cycle rejects the patch with no write.

## Persistence

`planner_apply_lock` in `tasks/lock.py` holds `tasks.json` and then `objectives.json`. On success the tag task list is saved, `barrenPlans` on that objective is set to `0`, and optional complexity rows are merged with `merge_complexity_rows` (same shape as replan, including `modelTier` when resolved). The lowest new task whose dependencies are already `done` is promoted to `pending`.

## Tests

`tests/test_iteration_plan.py` — a valid add sets `attempt` and promotes the ready task; a cloud field and a dependency on an existing id reject without changing `tasks.json`; `modelTier` validation, legacy complexity derivation, no default when both are absent, and complexity-report rows that include tier.
