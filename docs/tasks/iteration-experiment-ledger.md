# Iteration experiment ledger

Cross-attempt context for the iteration planner: append-only JSONL on disk plus a trimmed JSON array injected into `iterate-prompt.md` as `EXPERIMENT_LEDGER_JSON`. Implemented in `iteration_plan.py` alongside `build_iteration_planner_prompt`.

## On-disk log

- Path: `.cyclopsctl/logs/iteration-ledger.jsonl` (`resolve_iteration_ledger_path`).
- `append_iteration_ledger` appends one line per measure or plan event (`kind`, `tag`, `time`, optional `n`, `attempt`, trimmed `diffstat`, plan `summary`, and optional `valid`, `constraints`, `hypothesis`, `strategy`, `failure_kind`, `stage_durations`, `exit_code`, `timeout_seconds`, `notes`).
- `load_iteration_ledger` returns parsed lines for a tag; corrupt or foreign-tag lines are skipped.

## Planner-facing rows

`format_experiment_ledger` merges the tail of `objective.measurements` (default last 20) with ledger metadata and current task titles:

| Field | Source |
|-------|--------|
| `n`, `ok`, `score` / `error`, `parts` | Stored `Measurement` |
| `is_best` | `objective.best.n` |
| `attempt`, `tasks`, `plan_summary` | Ledger `measure`/`plan` lines and tasks with matching `attempt` |
| `diffstat` | Ledger measure meta for that `n` |
| `samples` | Measurement `samples` when not `None` (confirm-on-win variance) |
| `cost` | Measurement `cost` when not `None` (per-attempt spend) |
| `valid`, `constraints`, `hypothesis`, `strategy` | Measurement when set, otherwise the measure or plan ledger line |
| `failure_kind`, `stage_durations`, `exit_code`, `timeout_seconds`, `notes` | Measurement and/or measure ledger line when set (timeout calibrations appear in `notes`) |

`samples` and `cost` are omitted when unset so older objectives without those fields produce unchanged ledger rows.

## Tests

`tests/test_iteration_plan.py` — `test_experiment_ledger_includes_samples_and_cost_when_present`; planner prompt tests that load real ledger lines via `append_iteration_ledger`.