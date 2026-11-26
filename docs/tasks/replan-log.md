# Replan JSONL audit log

Append one JSON line per gate or stuck replan attempt to `.cyclopsctl/logs/replan.jsonl` for overnight diagnosis. Does not run the replan agent; call sites (future run-loop orchestration) log after each attempt.

## Module

`src/cyclopsctl/phases/replan_log.py`

| API | Role |
|-----|------|
| `resolve_replan_log_path` | `.cyclopsctl/logs/replan.jsonl` under the project root |
| `append_replan_log` | Validate fields, append one sorted JSON line (mode `a`), return the record |
| `ReplanLogError` | Invalid kind, outcome, or kind-specific context |

## Record fields

Each line is a JSON object:

| Field | Notes |
|-------|--------|
| `time` | UTC ISO timestamp |
| `tag` | Task tag |
| `kind` | `gate` or `stuck` |
| `gate_id` | Required for `gate`; optional on stuck if also set |
| `phase` | Required for `stuck`; may appear on `gate` replans |
| `agent_id`, `run_id` | Optional Cursor ids when known |
| `raw_patch` | Parsed patch object or raw agent text |
| `outcome` | `applied`, `unchanged`, or `rejected` |
| `rejection_reason` | Set when outcome is `rejected` (or any failure you want audited) |

Omitted keys are not written (empty optional strings are dropped).

## Tests

`tests/test_replan_log.py` — field round-trip, stuck/rejected reason, append preserves prior lines, validation for missing `gate_id` / `phase`.