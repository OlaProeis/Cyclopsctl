# Iteration planner prompt

After a measurement that does not hit a stop rule, cyclopsctl may call a planner agent that appends deferred attempt tasks. Prompt text lives in `templates/iterate-prompt.md`; assembly is in `iteration_plan.py`. Patch apply is `iteration-plan-patch.md`. SDK invocation is a later task.

## Template role

The template states that the agent is **not** the implementation agent, must **not edit files**, and must reply with **one JSON object**. Ops are **`add` only**, capped at `{{MAX_NEW_TASKS}}` from `[iteration] max_new_tasks`. Each `add` carries full task fields plus `reason`; cyclopsctl sets `attempt` and `status: deferred`. The model must not set cloud fields, `phase`, or `attempt`.

## Rendering

`build_iteration_planner_prompt` substitutes placeholders:

| Placeholder | Source |
|-------------|--------|
| `OBJECTIVE_JSON` | Objective fields without the measurements list (`planner_objective_json`) |
| `MEASURE_COMMAND` | Objective `measure` (also repeated for context) |
| `BEST_JSON` | `best` record or `null` |
| `LATEST_MEASUREMENT_JSON` | Newest measurement object |
| `SCORE_SERIES_JSON` | `format_score_series` — each entry has `n`, `ok`, and `score` or `error`, plus optional `failure_kind`, `stage_durations`, `exit_code`, `timeout_seconds` |
| `PRE_RESTORE_DIFFSTAT` | From `capture_pre_planner_diffstat` (see `iteration-pre-planner-diffstat.md`) |
| `MEASURE_LOG_TAIL` | Tail of `.cyclopsctl/logs/iteration-measure-<n>.log` (caller-supplied) |
| `TASK_SUMMARIES_JSON` | Id, title, status, and `attempt` per task (caller-supplied) |
| `PARTS_COMPARISON_JSON` | `format_parts_comparison` — per-key `best` / `latest` / optional `delta` |
| `EXPERIMENT_LEDGER_JSON` | `format_experiment_ledger` — see `iteration-experiment-ledger.md` |
| `MAX_NEW_TASKS` | Config cap for `add` ops |
| `TIMEOUT_DIAGNOSTIC_SECTION` | `## Timeout diagnostic` when the latest measurement failed with a timeout (`*_timeout`); shows elapsed time vs budget, recent wall times across attempts, and `protectedPaths`; empty otherwise |
| `STAGNATION_PIVOT_SECTION` | `## Stagnation pivot required` when `plateau_streak >= pivotAfter`; empty otherwise — see `iteration-plan-hypothesis.md` |
| `DOMAIN_GUIDANCE` | Body of `iteration-domain-research.md` or `iteration-domain-lean.md` when objective `domain` is `research` or `lean`; empty for `default` — see `iteration-domain-prompts.md` |

Empty diffstat becomes `(empty)`; empty log tail becomes `(no measure log captured)`.

## Optional patch metadata

The planner JSON object may include optional top-level fields alongside `summary` and `ops` (documented in the template example):

- `hypothesis` — non-empty string, at most 500 characters.
- `strategy` — one of `exploit`, `explore`, `falsify`, or `formalize`.

`parse_iteration_plan_reply` accepts both fields and leaves them off the patch when omitted (see `iteration-plan-hypothesis.md`). `iteration.py` copies a valid pair onto the next measurement (see `iteration-advance.md`).

## Related helpers

- `load_iterate_prompt_template` — bundled template read; missing file raises `IterationPlanError`.
- `format_score_series` — serializes stored measurements for the prompt.
- `capture_pre_planner_diffstat` — diffstat block (same module).

## Tests

`tests/test_iteration_plan.py` — diffstat capture; rendered prompt includes measure command, score-series keys, and pre-restore diffstat content.