# Task-tier fields in native storage

Task records in `tasks.json` can carry **model tier** metadata (`modelTier`, `tierReason`, `oversized`) alongside legacy integer `complexity`. This task wires those fields through validation allowlists, backend dataclasses, and store helpers used by analyze, parse, and desk gating.

## Persisted task keys

| JSON key | Type | Role |
|----------|------|------|
| `modelTier` | `"low"` \| `"medium"` \| `"high"` | Primary classification for routing and skip-analyze |
| `tierReason` | string | One-line rationale from parse-prd (optional at store layer) |
| `oversized` | boolean | When true, task bundles unrelated surfaces and should be split |

`KNOWN_OPTIONAL_FIELDS` in `tasks/models.py` includes all three keys so parse/replan writers may emit them without tripping unknown-field guards.

## Backend dataclasses

`NextTaskResult` and `TaskShowDetail` in `tasks/types.py` expose snake_case `model_tier` and `oversized` (default `None` / `False`) for CLI and cyclopsctl consumers. `tasks/cli.py` populates them from the stored task; display rules are in `docs/tasks/task-tier-cli-display.md`.

## Classified vs unscored

`tag_has_unscored_tasks(tasks)` returns false for a tag when every **non-done** task is classified by either:

- `modelTier` in `{"low", "medium", "high"}`, or
- legacy `complexity` is not `None`.

Done tasks are ignored. Desk setup and `should_skip_analyze` use this to decide whether analyze-complexity must run.

## Merging report rows onto tasks

`merge_complexity_rows` in `tasks/store.py` has two call shapes:

1. **`merge_complexity_rows(project_root, tag, rows)`** — persists replan/analyze rows into the per-tag complexity report and global mirror (unchanged contract for `iteration_plan` and replan).
2. **`merge_complexity_rows(tasks, report_rows)`** — returns an updated task list: writes `modelTier` when present on a row, sets `oversized` when the row has `oversized: true`, **removes** a stale `oversized` key when the row omits it or sets `oversized: false`, and still backfills `complexity` from `complexityScore`.

Report persistence is implemented in `_persist_complexity_rows`; task backfill uses `_merge_complexity_rows_into_tasks`.

## Tests

`tests/test_task_store.py` — `KNOWN_OPTIONAL_FIELDS`, `tag_has_unscored_tasks` tier/legacy cases, both `merge_complexity_rows` shapes, and `NextTaskResult` field defaults.

## Related

- Tier routing types: `docs/runtime/model-tier.md`
- Analyze backfill (later tasks): `docs/tasks/analyze-complexity.md`
- Native layout overview: `docs/tasks/task-store.md`