# Post-parse outcome report

After a successful PRD parse in **bootstrap**, **init**, or the **launch PRD-change** flow, cyclopsctl prints what the queue needs, the parser’s `cloudAssessment` (when present), and each cloud task’s `executorReason` so operators can spot unwanted cloud work before `run`.

## Output format

| Line | When |
|------|------|
| `Queue needs: …` | From `format_capabilities` when remaining cloud tasks or phase definitions exist |
| `Cloud assessment: useful=<bool> - <reason>` | When the parse reply included `cloudAssessment` (not stored in `tasks.json`) |
| `  task <id>: <title> - <executorReason>` | One line per task with `executor == "cloud"`, sorted by id |

Each line is written to the caller’s **console** callback (stderr with a `cyclopsctl bootstrap:` or `cyclopsctl init:` prefix) and to the Python logger `cyclopsctl.capabilities` at INFO.

`parse_prd_with_cursor` still logs the legacy `cloudAssessment: useful=…, reason=…` line on stderr during the parse; this report is the operator-facing summary after persistence.

## Modules

| Symbol | Location | Role |
|--------|----------|------|
| `format_parse_outcome_lines` | `capabilities.py` | Build the line list |
| `report_parse_outcome(console, caps, assessment, tasks)` | `capabilities.py` | Emit lines to console + logger |
| `report_after_successful_parse(project_root, tag, cloud_assessment, *, console=…)` | `bootstrap.py` | Load store, `[cloud]` from `cyclopsctl.toml`, `check_queue_capabilities`, then `report_parse_outcome` |

`report_after_successful_parse` lazy-imports `capabilities` to avoid a bootstrap ↔ `parse_prd` import cycle.

`NativeTaskBackend.parse_prd` returns `ParsePrdResult` so callers can pass `cloud_assessment` into the report (assessment is not re-read from disk).

## Call sites

| Flow | Console writer | When |
|------|----------------|------|
| `run_bootstrap` | `_log_bootstrap_parse_outcome` | After `parse_prd`, before analyze |
| `run_project_setup` (init parse) | `_print_setup_progress` | After `parse_prd` |
| `handle_launch_prd_change` | `_print_setup_progress` | After `parse_prd` |

Out of scope for this feature: run-start capability report (`loop`), doctor (separate task).

## Tests

`tests/test_parse_prd.py` — `test_report_parse_outcome_shows_capabilities_assessment_and_cloud_tasks`, `test_report_parse_outcome_assessment_only_without_queue_needs` (via `report_after_successful_parse`).