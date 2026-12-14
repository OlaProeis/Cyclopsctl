# Iteration audit log

`append_iteration_log` in `iteration.py` appends one JSON object per line to `.cyclopsctl/logs/iteration.jsonl` (same append-only pattern as `replan.jsonl`).

## When lines are written

`_measure_and_maybe_plan` inside `advance_iteration` calls the helper after each completed measurement and after each planner run. Interrupted measurements write no line. When a measurement stop rule fires, only the measure line is written (the planner does not run).

## Record shape

Each line includes:

| Field | Meaning |
|-------|---------|
| `time` | ISO timestamp (injectable clock in tests) |
| `tag` | Active task tag |
| `kind` | `measure` or `plan` |
| `outcome` | See below |
| `score` | Present on successful measure lines only |
| `rejection_reason` | Present when the measure failed but the loop continues, or when the planner sets `reason` |

**Measure** `outcome`:

- A terminal stop reason (`attempts`, `failures`, `target`, `plateau`, `deadline`) when stop rules fire after the record is saved
- `failed` when the measurement is not ok and the loop continues to plan
- `continued` when the measurement is ok and planning runs

**Plan** `outcome` is the planner result: `applied`, `barren`, or `stopped`.

`resolve_iteration_log_path` returns the absolute path under the project root. There is no CLI viewer for this file yet.

## Tests

`tests/test_iteration_measure.py` and `tests/test_iteration_plan.py` — `advance_iteration` with fakes appends expected lines under `tmp_path`.