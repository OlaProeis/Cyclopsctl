# Iteration planner tests

`tests/test_iteration_plan.py` locks pre-planner diffstat, prompt assembly, add-patch apply, fake planner runs (snapshot guard, repair, barren stop), and plan audit lines without the live Cursor API. Maps to `docs/archive/prd-iteration.md` planner acceptance and complements `docs/tasks/iteration-pre-planner-diffstat.md`, `docs/tasks/iteration-planner-prompt.md`, `docs/tasks/iteration-plan-patch.md`, and `docs/tasks/iteration-planner-run.md`.

Run: `python -m pytest tests/test_iteration_plan.py -q`.

## Pre-planner diffstat

| Expectation | Tests |
|-------------|--------|
| Changed paths appear in captured diffstat and planner prompt | `test_planner_prompt_includes_diffstat_lines` |
| Baseline is prior `best.tree`, not `HEAD` | `test_diffstat_uses_prior_best_tree_not_head` |
| Winning denylist omits `.env` and `.cyclopsctl` | `test_denylist_paths_are_absent_from_diffstat` |
| Broken `run_git` → empty diffstat, one warning, prompt `(empty)` | `test_git_stub_failure_yields_empty_diffstat_and_warning` |

## Prompt assembly

| Expectation | Tests |
|-------------|--------|
| `build_iteration_planner_prompt` embeds measure command and score series | `test_planner_prompt_includes_measure_and_score_series` |
| `run_iteration_planner` first prompt wires live score series and diffstat | `test_planner_agent_prompt_contains_score_series_and_diffstat` |

## Add-patch apply

| Expectation | Tests |
|-------------|--------|
| Valid `add` sets shared `attempt`, promotes lowest ready task, clears `barrenPlans`, merges complexity | `test_valid_add_sets_attempt_and_promotes` |
| Forbidden `executor` cloud field rejects with no file change | `test_cloud_field_rejects_without_tasks_change` |
| `edit` and empty `ops` reject with no `tasks.json` change | `test_edit_op_rejects_without_tasks_change`, `test_empty_ops_apply_rejects_without_tasks_change` |
| Dependency on an existing task id rejects with no file change | `test_dependency_on_existing_id_rejects` |

## Fake planner run

| Expectation | Tests |
|-------------|--------|
| `tasks.json` drift during agent → restore, repair retry, successful apply | `test_snapshot_mutation_restores_files` |
| `objectives.json` drift → restore both files, repair apply | `test_snapshot_objectives_drift_restores_both_files` |
| Second empty `ops` → `stopped`, `reason=planner`, runtime fact, stderr | `test_second_barren_reply_sets_reason_planner` |
| Invalid JSON then valid patch → repair success, `barrenPlans` reset | `test_repair_success_clears_barren_plans` |

## Audit via `advance_iteration` fakes

| Expectation | Tests |
|-------------|--------|
| Plan outcome line in `iteration.jsonl` | `test_advance_iteration_appends_plan_audit_line` |