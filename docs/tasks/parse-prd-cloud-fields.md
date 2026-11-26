# Cloud optional fields during PRD parse

When the parse agent emits `executor`, `executorReason`, `needsRepo`, or `resultPath` on a task, those keys survive `_normalize_task_record` and are validated the same way as on store load/save. Invalid values trigger the existing one-shot repair retry with `TaskStoreValidationError` text in the repair prompt.

## Known optional fields

`src/cyclopsctl/tasks/parse_prd.py` defines:

```text
KNOWN_OPTIONAL_FIELDS = (
    "phase", "executor", "executorReason", "needsRepo", "resultPath", "manualVerification"
)
```

Core task keys are always normalized; only keys in this tuple (plus optional `complexity`) are kept from the model JSON. Unknown keys are still dropped.

| Field | Handler |
|-------|---------|
| `phase` | `optional_task_phase_from_raw` (see `docs/tasks/task-phase-field.md`) |
| `manualVerification` | Stripped; omitted when empty |
| Cloud quartet | Copied from raw task, then `normalize_cloud_fields` from `docs/tasks/cloud-fields.md` |

When `executor` is absent, `normalize_cloud_fields` strips orphan `executorReason`, `needsRepo`, and `resultPath` before persistence.

## Project root for `resultPath`

`resultPath` must resolve inside the project root. Parse wiring passes the repo root into validation:

| API | `project_root` |
|-----|----------------|
| `validate_parsed_tasks` | Optional; defaults to `Path.cwd().resolve()` |
| `parse_tasks_payload` | Forwarded to `validate_parsed_tasks` |
| `interpret_parse_response` | Forwarded to `parse_tasks_payload` |
| `parse_prd_with_cursor` | Always `resolved_root` |

## Repair retry

`interpret_parse_response` maps `TaskStoreValidationError` to `ParsePrdError`. Cloud rule failures (invalid `executor`, missing `executorReason`, `resultPath` outside the repo, and so on) use the same path as schema and phase errors: one `render_repair_prompt` retry, then `ParsePrdError` if the second reply still fails.

## Related

- Top-level `cloudAssessment`, `validate_cloud_marking`, and `ParsePrdResult`: `docs/tasks/parse-prd-cloud-assessment.md`
- Prompt rules for when to mark cloud tasks: `docs/tasks/cloud-task-rules.md` (`{{cloud_task_rules}}` in `parse-prd-prompt.md`)

## Tests

`tests/test_parse_prd.py` — cloud field retention, orphan stripping, baseline tasks without cloud keys, invalid `executor` and bad `resultPath` repair via `parse_prd_with_cursor`.