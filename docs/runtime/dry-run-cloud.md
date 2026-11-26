# Dry-run cloud task reporting

When `cyclopsctl run --dry-run` selects a task with `executor: "cloud"`, the run loop still follows the local dry-run path (no `run_cloud_cycle`, no update phase, no verification). After each `dry_run_plan` log line for that cycle, cyclopsctl prints additional operator lines derived from static checks only.

## Output lines

Each cloud dry-run cycle emits one or more stderr / `cyclopsctl.cycle` INFO lines prefixed with `[cycle N/M] dry-run`:

| Line | When |
|------|------|
| `executor: cloud` | Always for a cloud selected task |
| `preconditions: ok` | Every `list_precondition_checks` row passed |
| `preconditions: <reason>; <advice>` | First failed row (cloud not enabled, or the first git check) |
| `check ok: <name>` / `check failed: <name>: …` | One line per check, including rows after the first failure |
| `would reattach run <run_id>` | On-disk cloud task record is an open attempt with a non-empty `run_id` |

Preconditions use the same `cloud_executor.check_preconditions` as a live cloud cycle. No Cursor SDK call is made, no brief/result is written, and nothing is created under `.cyclopsctl/cloud/`.

Local tasks keep the previous dry-run output (only `dry_run_plan` / `cycle_complete`).

## Live run contrast

| Concern | `--dry-run` (cloud task) | Live run |
|---------|--------------------------|----------|
| Path | `_run_single_cycle` dry-run branch | `run_cloud_cycle` → `execute_cloud_task` |
| Queue needs line at startup | Omitted (same as all dry-runs) | `Queue needs` when cloud tasks remain |
| Cloud operator lines | Per-cycle precondition report | Poll activity, hold/finish outcomes |

See also `docs/tasks/cloud-executor-preconditions.md`, `docs/runtime/run-observability.md`, and `docs/runtime/dry-run-phases.md`.

## Files

- `src/cyclopsctl/loop.py` — `_report_cloud_dry_run`, `_format_cloud_preconditions_line`; invoked from `_run_single_cycle` when `config.dry_run` and `_task_is_cloud`
- `tests/test_runner.py` — `test_dry_run_cloud_*`, `test_dry_run_local_task_omits_cloud_precondition_lines`