# Cloud task rules template (parse / replan)

Model-facing rules for Step 1 (`cloudAssessment`) and Step 2 (marking `executor: "cloud"` tasks) live in one file and are injected into prompts only when cloud marking is enabled.

## Files and APIs

| Piece | Location |
|-------|----------|
| Rules template | `src/cyclopsctl/templates/cloud-task-rules.md` |
| Parse prompt slot | `{{cloud_task_rules}}` in `parse-prd-prompt.md` (before **Coverage**) |
| Replan prompt slots | `{{cloud_task_rules}}` in `replan-gate-prompt.md` and `replan-stuck-prompt.md` (before **Patch format**) |
| Render helper | `render_cloud_task_rules(max_tasks)` in `tasks/parse_prd.py` |
| Parse wiring | `render_parse_prd_prompt(..., mark_tasks=, cloud_max_tasks=)`; `ParsePrdConfig.mark_tasks` / `cloud_max_tasks` passed from `parse_prd_with_cursor` |
| Replan wiring | `_cloud_task_rules_for_replan` in `phases/replan_context.py` reads `[cloud]` via `discover_config_path` / `parse_cloud_config`; builders pass the block into `render_replan_*_prompt` |

`render_cloud_task_rules` substitutes `{{max_tasks}}` in the rules template (same `{{key}}` style as `{{PRD_CONTENT}}` / `{{MAX_TASKS_SUFFIX}}`).

## When rules appear

- `mark_tasks=True`: the parse prompt includes the full rules block (Ubuntu/Windows assessment, `cloudAssessment` JSON shape, marking limits). Gate and stuck replan prompts include the same rules text plus the replan patch note (`add` may set the four cloud fields; `edit` may not).
- `mark_tasks=False`: the placeholder is an empty string and `_collapse_blank_lines_after_cloud_slot` keeps spacing aligned with the pre-cloud prompt baseline (`tests/fixtures/parse_prd_prompt_baseline.txt` for parse; `tests/fixtures/replan_*_prompt_baseline.txt` for replan).

Default `ParsePrdConfig.mark_tasks` is `false` so callers that do not opt in behave like before. `[cloud] mark_tasks` in TOML will be wired when parse/bootstrap passes `CloudConfig` into `ParsePrdConfig` (later task). Replan builders already read `[cloud]` from project-root `cyclopsctl.toml` when assembling prompts.

`cloud_max_tasks` defaults to **5** (same as `CloudConfig.max_tasks`); it is independent of the optional parent-task cap `max_tasks` on `ParsePrdConfig`.

## Reuse

`render_cloud_task_rules` is shared by parse and replan prompts. Do not duplicate the rules prose in other templates.

## Related docs

- Field validation after parse: `docs/tasks/parse-prd-cloud-fields.md`
- `[cloud]` TOML: `docs/tasks/cloud-config.md`
- Parse pipeline overview: `docs/tasks/parse-prd.md`

## Tests

`tests/test_parse_prd.py` — `mark_tasks` true/false prompt content, `render_cloud_task_rules(3)`, and baseline equality when marking is off.
`tests/test_replan_context.py` — replan gate/stuck prompts with `[cloud] mark_tasks` and baseline fixtures when marking is off.