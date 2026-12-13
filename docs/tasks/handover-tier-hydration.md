# Handover model-tier hydration from the complexity report

When cyclopsctl builds `TaskShowDetail` for `current-handover-prompt.md` or a parallel worktree implementation prompt, it can fill `model_tier` and `oversized` from the tag’s `.cyclopsctl/reports/complexity-report.json` if the task record does not already set `modelTier`.

## `_hydrate_model_tier_from_report`

`bootstrap.py` defines `_hydrate_model_tier_from_report(task_detail, report)`:

| Rule | Behavior |
|------|----------|
| Stored `modelTier` on the task | No change; task dict wins over the report |
| `model_tier` absent | Set from `ComplexityReport.tier_for(numeric_id)` |
| `oversized` | Set to true when `report.is_oversized(numeric_id)` is true (only in the hydration path) |
| Missing or empty report | `load_complexity_report` yields an empty report; `model_tier` stays `None`, no error |

Tier derivation on the report includes legacy `complexityScore` rows via `legacy_score_to_tier` (see `docs/runtime/complexity-report-data.md`).

## Call sites

| Module | Function | When |
|--------|----------|------|
| `bootstrap.py` | `write_next_handover` | After `show` / `next` detail is chosen, before complexity score backfill (`_complexity_for_task`) |
| `parallel_schedule.py` | `render_parallel_worktree_handover` | After `get_task_show_detail`, same ordering as bootstrap |

Handover rendering (`render_synced_handover`, `format_model_selection`) consumes the hydrated `TaskShowDetail`; see `docs/tasks/handover-model-tier-display.md`.

`tasks show` / `tasks next` CLI output still reflects stored `tasks.json` only (`docs/tasks/task-tier-cli-display.md`).

## Tests

`tests/test_bootstrap.py` — `test_bootstrap_hydrates_model_tier_from_report`, `test_bootstrap_respects_existing_model_tier`, `test_bootstrap_no_report_graceful`, `test_hydrate_model_tier_sets_oversized_from_report`.

## Related

- Bootstrap handover sync: `docs/setup/prd-bootstrap.md`
- Parallel worktree handovers: `docs/guides/parallel-git-operator-surfaces.md`
- Runtime routing uses the report directly in `ModelRouter.route`; hydration is for handover display and consistency with escalation inputs documented in `docs/runtime/runtime-tier-escalation.md`.