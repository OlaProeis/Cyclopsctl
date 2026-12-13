# Model tier display in synced handovers

`render_synced_handover` and `format_model_selection` in `prompt.py` mirror the plain `tasks show` tier rules (`docs/tasks/task-tier-cli-display.md`) in the handover metadata table and the `## Model Selection` section.

## Metadata table (`| Field | Value |`)

| Condition | Row |
|-----------|-----|
| `task.model_tier` set | `\| Model Tier \| <tier> \|`; append ` (oversized)` when `task.oversized` is true |
| `model_tier` absent, legacy `complexity` set | `\| Complexity \| <n> \|` |
| Neither set | `\| Model Tier \| unknown \|` |

When `model_tier` is present, the legacy complexity row is omitted even if `complexity` is also on `TaskShowDetail`.

## `format_model_selection(complexity, *, model_tier=None)`

Informational text under `## Model Selection`:

| Condition | Content |
|-----------|---------|
| `model_tier == "high"` | Tier **high** → configured advanced model (neon, opus, fable, or grok with 500k context) |
| `model_tier == "medium"` | Tier **medium** → Grok |
| `model_tier == "low"` | Tier **low** → Composer 2.5 |
| `model_tier` is `None`, `complexity` set | Unchanged numeric bands (Composer 5 and below, Grok 6–8, advanced 9–10) |
| Both unset | `Model tier unknown.` |

Call site: `format_model_selection(task.complexity, model_tier=task.model_tier)`.

## Hydration from the complexity report

Bootstrap handover sync and parallel worktree handovers call `_hydrate_model_tier_from_report` so `TaskShowDetail.model_tier` comes from `ComplexityReport.tier_for` when `tasks.json` has no `modelTier`. Stored `modelTier` on the task always wins. Details: `docs/tasks/handover-tier-hydration.md`.

## Tests

`tests/test_bootstrap.py` — `test_format_model_selection_*`, `test_render_handover_*`, `test_bootstrap_hydrates_model_tier_from_report` (via `render_synced_handover` / `write_next_handover`).

## Related

- External-agent results and other handover sections: `docs/workflow/prompt-handover.md`, `docs/tasks/handover-external-agent-results.md`
- CLI tier lines: `docs/tasks/task-tier-cli-display.md`