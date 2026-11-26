# Run-start queue capability line

Each non–dry-run `cyclopsctl run` prints and logs what the tag's queue still needs for cloud execution and phased gates **before the first cycle**, so missing `[cloud]` or phase setup is visible immediately. The check never contacts Cursor and never stops the run.

## When it runs

`_enable_cloud_after_operator_yes` runs at the start of `run_cycles` (`loop.py`). When `[cloud] enabled` was omitted, the tag's stored answer is yes, and a cloud task is still open, it writes `enabled = true` and uses that for the rest of the run. An explicit `enabled = false` stays a pause. `--dry-run` does not write the file.

The queue line itself is immediately after `_log_startup_resolution` (handover / resume banner) and before the host and budget summary:

1. Resolve `active_tag` (config tag or native store current tag).
2. Call `check_queue_capabilities` on the native `TaskStore`.
3. When `format_capabilities` is non-empty, emit via `report_queue_capabilities_line`.

**Skipped:** `--dry-run` (capability output is a live-run operator signal only; dry-run has its own plan logging).

## Output channels

| Channel | Mechanism |
|---------|-----------|
| Console | `console.print_operator_line` → stderr |
| Run log | `CycleLogger._logger.info` at INFO on logger `cyclopsctl.cycle` |

The formatted line matches post-parse output (`Queue needs: …`); see `docs/tasks/capabilities.md`.

## Failure behavior

`_log_run_queue_capabilities` wraps the check in a broad `try`/`except`. Store read errors, missing tag files, or git probe failures are logged at DEBUG on `cyclopsctl.loop` and the run continues.

## Related symbols

| Location | Role |
|----------|------|
| `capabilities.report_queue_capabilities_line` | `format_capabilities` → console + log callback |
| `console.print_operator_line` | Shared stderr one-liner (also used by bootstrap parse outcome) |
| `bootstrap.report_after_successful_parse` | Same capability line after PRD parse (`parse-outcome-report.md`) |

## Tests

`tests/test_run_observability.py`:

- Cloud pending task with default `[cloud] enabled = false` → `Queue needs` and `not enabled` on stderr and in `cyclopsctl.cycle` logs, before `[cycle 1`.
- Local-only queue on dry-run → no `Queue needs` line; JSONL still contains `dry_run_plan` and `cycle_complete`.