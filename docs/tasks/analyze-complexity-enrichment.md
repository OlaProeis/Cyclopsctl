# Analyze-complexity metadata, model tier, and oversized backfill

Runtime side of the tier-based analyzer in `src/cyclopsctl/tasks/analyze.py`. The model-facing rubric stays in `docs/tasks/analyze-complexity-tier-prompt.md`. Store merge and routing consumers stay in `docs/tasks/task-tier-fields.md` and `docs/runtime/complexity-report-data.md`.

## Prompt metadata

`compute_downstream_counts` walks the active tag once at the start of `analyze_complexity_with_cursor` and is passed into every chunk, so a dependent in another batch still counts.

`task_metadata_for_prompt` sends `id`, `title`, `description`, `details`, `paths`, `dependencies`, `downstreamDependentCount`, and `testStrategy`. The strategy is stripped and, when longer than 600 characters, cut to 600 characters with `...` appended.

## Normalized analysis items

`_normalize_analysis_item` accepts case-insensitive `modelTier` (`low`, `medium`, `high`) via `normalize_model_tier`. A reply that has only `complexityScore` (1–10) derives the tier with `legacy_score_to_tier` and keeps `complexityScore`. `oversized` is stored only when it is a real boolean; any other value is treated as false. Each item always has `taskId`, `taskTitle`, `modelTier`, `oversized`, and `reasoning`.

The one-shot repair prompt asks for `modelTier` and optional `oversized`, and still allows a legacy score when the tier is omitted.

## Backfill and warning

`backfill_task_complexity` writes `modelTier` when the item has one, sets task `oversized` only when the item’s flag is true, and removes a stale `oversized` key otherwise. It writes task `complexity` only when `complexityScore` is present.

After `save_complexity_report`, any item with `oversized` true is logged to stderr: `Oversized tasks detected (should be split): [ids]`. The analyzer does not split those tasks.

## Tests

`tests/test_analyze.py` covers metadata truncation, downstream counts, tier normalization, legacy score recovery, backfill, and the stderr warning. `tests/test_cli_analyze_complexity.py` covers the standalone command.
