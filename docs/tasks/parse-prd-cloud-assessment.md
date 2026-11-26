# cloudAssessment and cloud marking rules (PRD parse)

When `[cloud]` marking is enabled for a parse run (`ParsePrdConfig.mark_tasks` / `CloudConfig.mark_tasks`), the agent may emit a top-level `cloudAssessment` next to `tasks` and mark individual tasks with `executor: "cloud"`. Code in `parse_prd.py` validates that pairing before persistence.

## Types and return value

| Type | Role |
|------|------|
| `CloudAssessment` | `useful: bool`, `reason: str` — parsed from reply JSON only |
| `ParsePrdResult` | Returned by `parse_prd_with_cursor`; holds optional `cloud_assessment` |
| `ParsePrdConfig` | `mark_tasks`, `cloud_max_tasks` feed `validate_cloud_marking` |

The assessment is **not** written to `tasks.json`. During parse, `parse_prd_with_cursor` logs via `_log_parse_progress` (`cloudAssessment: useful=…, reason=…` on stderr). After bootstrap/init/launch PRD-change, `report_after_successful_parse` prints the operator summary (`Cloud assessment: …` and per-cloud-task lines); see `parse-outcome-report.md`.

## Extraction

`extract_cloud_assessment_from_payload` runs on the decoded JSON object after `json.loads`. If the key `cloudAssessment` is absent, the assessment is `None` (valid when there are no cloud tasks). Malformed objects raise `TaskStoreValidationError` → `ParsePrdError` like other schema errors.

`interpret_parse_response` returns `(tasks, phase_names | None, CloudAssessment | None)` and accepts optional `cloud_config` (`CloudConfig`). When omitted, defaults to `CloudConfig(mark_tasks=False)` for marking checks.

## `validate_cloud_marking`

Called from `interpret_parse_response` after task records are normalized (`normalize_cloud_fields` still enforces per-task `executorReason` — see `docs/tasks/parse-prd-cloud-fields.md`).

Each failure raises `ParsePrdError` with a message that names the rule:

| Rule tag in message | Condition |
|---------------------|-----------|
| `(mark_tasks disabled)` | Any task has `executor` while `mark_tasks` is false |
| `(cloudAssessment required)` | Cloud tasks present but no assessment |
| `(cloudAssessment.useful)` | Cloud tasks present but `useful` is not `true` |
| `(cloudAssessment.reason)` | Cloud tasks present but `reason` is empty |
| `(max_tasks)` | More cloud tasks than `cloud_config.max_tasks` |

Replies with **no** `cloudAssessment` and **no** cloud tasks pass without retry.

## Repair retry

Cloud marking failures use the same one-shot path as phase and field validation: `parse_prd_with_cursor` → `_accept` → `interpret_parse_response` → `ParsePrdError` → `render_repair_prompt` → second agent call → `ParsePrdError` if still invalid.

## Wiring in `parse_prd_with_cursor`

```text
cloud_marking = CloudConfig(mark_tasks=cfg.mark_tasks, max_tasks=cfg.cloud_max_tasks)
interpret_parse_response(..., cloud_config=cloud_marking)
return ParsePrdResult(cloud_assessment=...)
```

Model-facing when-to-mark rules: `docs/tasks/cloud-task-rules.md`.

## Out of scope (other tasks)

- Run-start capability line (`loop.py`)

Replan patch cloud rules: `docs/tasks/replan-patch.md` (`phases/replan_patch.py`).

## Tests

`tests/test_parse_prd.py` — parametrized cloud-marking repair cases, `max_tasks` cap, `mark_tasks=false`, no-assessment/no-cloud acceptance, `ParsePrdResult` + stderr log, assessment absent from persisted JSON.