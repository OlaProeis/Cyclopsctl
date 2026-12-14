# Iteration parse rules template

When the operator enables the scored loop for a PRD parse, model-facing rules for the
top-level `objective` object and scaffold-only tasks are injected into the parse prompt.

## Files and APIs

| Piece | Location |
|-------|----------|
| Rules template | `src/cyclopsctl/templates/iteration-parse-rules.md` |
| Parse prompt slot | `{{iteration_rules}}` in `parse-prd-prompt.md` (after `{{cloud_task_rules}}`, before **Vagueness warnings**) |
| Load / render | `load_iteration_parse_rules_template()`, `render_iteration_parse_rules()` in `tasks/parse_prd.py` |
| Parse wiring | `render_parse_prd_prompt(..., allow_iteration=)`; `ParsePrdConfig.allow_iteration` passed from `parse_prd_with_cursor` |

## When rules appear

- `allow_iteration=True`: the prompt includes the full rules block (copy `measure`, `check`, `direction`, `target`, `screen`, `confirmRuns`, `minDelta`, `maxCost`, `protectedPaths`, `preservePaths`, `checkTimeoutSeconds`, `screenTimeoutSeconds`, `pivotAfter`, and `domain` only when the PRD states them; scaffold-only tasks; no `attempt` or cloud executor fields on scaffolding). `null` is forbidden for `screen`, the numeric keys, the path lists, the timeouts, `pivotAfter`, and `domain`. The rules include a research example (`domain: research`) and note that Lean uses the same shape with `domain: lean`.
- `allow_iteration=False` (default): the placeholder is an empty string; `_collapse_blank_lines_after_cloud_slot` keeps spacing aligned with the pre-iteration baseline when cloud marking is also off (`tests/fixtures/parse_prd_prompt_baseline.txt`).

`resolve_prd_capabilities` already records the operator’s iteration choice; wiring
`capability.allow_iteration` into `NativeTaskBackend.parse_prd` / `ParsePrdConfig` is a
later task. Until then, runtime parses still render with iteration rules off unless
callers pass `allow_iteration` on `ParsePrdConfig` directly.

Reply validation and the one repair retry live in `docs/tasks/parse-prd-objective-validation.md`.
This template does not persist `objective`; see `docs/archive/prd-iteration.md` for the full phase design.

## Related docs

- Operator iteration toggle: `docs/tasks/iteration-capability-prompt.md`
- Objective file schema (post-parse): `docs/tasks/iteration-objectives.md`
- Parse pipeline overview: `docs/tasks/parse-prd.md`
- Cloud rules slot (same pattern): `docs/tasks/cloud-task-rules.md`

## Tests

`tests/test_parse_prd_prompt.py` — placeholder in the template; rendered prompt includes iteration rules when `allow_iteration=True` and omits them when false.