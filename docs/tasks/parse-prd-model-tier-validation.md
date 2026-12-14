# Parse-prd model tier validation and auto complexity report

Runtime handling of `modelTier` and `tierReason` on parsed tasks, and optional persistence of a tag complexity report without running `analyze-complexity` (`docs/archive/prd-model-tier-routing.md`). Prompt rules are in `docs/tasks/parse-prd-model-tier-prompt.md`; store allowlists are in `docs/tasks/task-tier-fields.md`.

## Normalization (`_normalize_task_record`)

In `tasks/parse_prd.py`, after optional cloud fields and legacy `complexity`:

- **`modelTier`** — If present and non-empty after strip, normalized to lowercase. Values must be `low`, `medium`, or `high`; anything else raises `TaskStoreValidationError` so the existing parse repair turn can fix typos. Absent or whitespace-only tiers are omitted from the stored task.
- **`tierReason`** — If the key is present, the value is stripped; empty strings are omitted.

## `build_report_from_parsed_tasks`

Helper `(tasks, *, tag) -> dict | None`:

- Considers only non-`done` tasks. If any lacks a valid stored `modelTier`, returns `None`.
- Otherwise builds a report document:

```json
{
  "meta": { "source": "parse-prd", "tag": "<tag>" },
  "complexityAnalysis": [
    {
      "taskId": 1,
      "taskTitle": "...",
      "modelTier": "medium",
      "reasoning": "<tierReason or empty string>",
      "oversized": false
    }
  ]
}
```

## Persistence

After `persist_scaffold_and_objective` succeeds in `parse_prd_with_cursor`, when `build_report_from_parsed_tasks` returns a report, cyclopsctl calls `TaskStore.save_complexity_report(report, tag=active_tag)` (per-tag file plus global mirror — same as analyze-complexity) and logs how many tasks were classified.

If any task in the accepted batch lacks `modelTier`, no report is written; routing may still use legacy `complexity` until analyze runs.

## Tests

`tests/test_parse_prd.py` — tier normalization, report builder, and full-parse mocks asserting `save_complexity_report` is called or skipped.

## Related

- Full parse pipeline: `docs/tasks/parse-prd.md`
- Analyze enrichment (later): `docs/tasks/analyze-complexity.md`
- Report shape dual-read: `docs/runtime/complexity-report-data.md`