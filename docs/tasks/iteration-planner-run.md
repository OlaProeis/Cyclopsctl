# Iteration planner agent run

`run_iteration_planner` calls the local planner once, applies a valid add patch, and counts barren plans. The caller (`advance_iteration`) is out of scope.

## Module

`src/cyclopsctl/iteration_plan.py`

| API | Role |
|-----|------|
| `run_iteration_planner` | One planner attempt plus at most one repair |
| `capture_iteration_plan_snapshot` | Bytes of `tasks.json` and `objectives.json` before the agent |
| `IterationPlanRun` | `applied`, `barren`, or `stopped`, plus `barrenPlans` |

The model is `resolve_replan_model(config.iteration.model)`. The wait budget is `plan_timeout_seconds` (`RunBudget` phase `iteration-plan`, no idle limit). `ensure_bridge_timeout_covers` in `sdk_bridge.py` raises the bridge RPC floor when that deadline plus margin exceeds the default client timeout. The agent cwd is the project root.

The prompt is `build_iteration_planner_prompt`: objective, best, latest measurement, `format_score_series`, pre-restore diffstat, measure-log tail (last 80 lines), and id/title/status/attempt summaries. `max_new_tasks` comes from `[iteration]`.

## Snapshot

`capture_iteration_plan_snapshot` uses `read_snapshot_bytes` / `restore_snapshot_bytes` from `phases/replan_patch.py`. Under `planner_apply_lock`, drift of either file restores both and rejects the patch (`IterationPlanPatchError`). `apply_iteration_plan_patch` takes the same optional snapshot.

## Outcomes

| Reply | What happens |
|-------|----------------|
| Valid non-empty `add` patch | Applied; `barrenPlans` set to 0 |
| Invalid JSON or patch | One repair prompt with the error text and the rejected reply |
| Empty `ops` (no drift) | Valid; `barrenPlans` increments; no repair |
| Timeout or other agent error | `barrenPlans` increments; no repair |
| Repair still invalid, or the repair attempt errors | `barrenPlans` increments once |

At `barrenPlans >= 2` the objective becomes `status=stopped`, `reason=planner`. Cyclopsctl calls `restore_winning_tree` for `best.tree`, appends a runtime fact (`memory.record_runtime_fact`, tag `iteration`), and prints the reason on stderr.

Ctrl+C cancels the in-flight run, applies nothing, restores nothing, and raises `RunInterruptedError` so the caller can exit 130.

## Tests

`tests/test_iteration_plan.py` — a mutated `tasks.json` is restored and a repair apply clears `barrenPlans`; a second empty-ops reply sets `reason=planner`.
