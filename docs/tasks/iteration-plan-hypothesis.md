# Iteration planner hypothesis, pivot, and domain guidance

`iteration_plan.py` parses optional planner metadata, records it on the experiment ledger, injects a stagnation pivot and domain addenda into the planner prompt, and keeps preserved artifacts out of the code diffstat.

## Reply fields

`parse_iteration_plan_reply` (same parser as `parse_iteration_plan_patch`) accepts optional top-level fields beside `summary` and `ops`:

- `hypothesis` — non-empty string, trimmed, at most 500 characters.
- `strategy` — `exploit`, `explore`, `falsify`, or `formalize`.

Missing fields stay absent, so older replies still validate. A present but invalid value raises `IterationPlanPatchError`. An applied run copies both onto `IterationPlanRun`. `advance_iteration` still writes them to `.cyclopsctl/iteration-planner-meta.json` for the next measurement.

## Ledger

`append_iteration_ledger` may store optional `valid`, `constraints`, `hypothesis`, and `strategy` on `.cyclopsctl/logs/iteration-ledger.jsonl`. `format_experiment_ledger` copies those fields onto planner rows from the measurement, then fills gaps from the measure and plan ledger lines.

## Prompt sections

`render_iteration_planner_prompt` and `build_iteration_planner_prompt(..., objective=)` fill two template slots:

- `STAGNATION_PIVOT_SECTION` — when `pivot_after` is set and `plateau_streak(measurements, best) >= pivot_after`, a `## Stagnation pivot required` section states that count of `objective.plateau` and tells the planner to use `explore` or `falsify`. Otherwise the slot is empty.
- `DOMAIN_GUIDANCE` — full text of `iteration-domain-research.md` or `iteration-domain-lean.md` when `objective.domain` is `research` or `lean`. `default` and a missing objective substitute an empty string, so the rest of the prompt matches a render with no domain addendum.

`_planner_prompt` passes the loaded objective, so a live planner run gets both sections.

## Preserved paths in the diffstat

`capture_pre_planner_diffstat(..., preserve_paths=())` omits paths that `matches_iteration_patterns` accepts as preserved. When any of those files changed, the result ends with `Preserved artifacts updated: <sorted paths>`. The code diffstat stays capped at 100 lines; the footer is appended after that cap. The planner's own capture passes `objective.preserve_paths`.

`advance_iteration`'s default diffstat wrapper still drops `preserve_paths` before calling this helper, so the string the loop hands the planner is unfiltered until that wrapper forwards the argument.

## Tests

`tests/test_iteration_plan.py` — optional hypothesis and strategy parsing, ledger fields, pivot injection at and above `pivot_after` and omission below, research and lean template text with an unchanged default render, and the preserve-path footer.
