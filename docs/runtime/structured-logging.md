# Structured cycle logging

`src/cyclopsctl/logging.py` emits per-cycle text logs (and optional JSONL) for manual recovery and debugging.

## CycleLogger

`CycleLogger(jsonl_path=None)` writes INFO-level text lines to the `cyclopsctl.cycle` logger. When `jsonl_path` is set, each event is also appended as a JSON line.

Event helpers (called from `loop.run_cycles`):

| Method | When |
|--------|------|
| `log_cycle_start` | After task selection and routing; includes next task id, handover task id, model |
| `log_run_complete` | After implementation and update `send`/`wait` |
| `log_handover_snapshot` | Before and after update snapshots |
| `log_verification_result` | After successful verification |
| `log_suite_start` / `log_suite_result` | Orchestrator verification run start/end (`run_kind`: `initial` / `flake` / `fix`; optional verification `tier` and `target_count`) |
| `log_cycle` | Consolidated `CycleLogRecord` at cycle end |

### Verification tier on `suite_*` events

`log_suite_start` and `log_suite_result` accept optional `tier` (`"targeted"` | `"full"` | `"tag_full"`, default `"full"`) and `target_count` (optional int). Every JSONL payload includes `"tier"`; `"target_count"` is omitted when unset. Text lines prefix the start/result message with the same metadata (e.g. `tier=targeted target_count=3`). Existing callers that omit these kwargs behave as full-suite runs. TUI step labels for targeted vs tag-final tiers are wired separately (`docs/runtime/verification-run-kind.md`). Tests: `tests/test_verification_tiers.py` (`test_suite_log_events_*`).

Module-level `log_warning` and `log_error` accept keyword context for actionable messages. `cli.py` calls `log_error` on configuration, agent, and orchestration failures. When a run's durable cycle log is active, a fatal `AgentRunError` is also appended to it (the handler forwards the run's `cycle_logger`).

## Durable cycle log (`--cycle-log`)

`cyclopsctl run --cycle-log PATH` (or `[run] cycle_log` in `cyclopsctl.toml`) wires the resolved JSONL path into `managed_cycle_display`, so every run leaves a durable trace on disk regardless of TTY/Rich mode. Relative paths resolve under the project root; `""`/`.` disable it. Each cycle start, completion, warning, error, interrupt, and the final `AgentRunError` is appended as one JSON object per line — handy for diagnosing a crash after the live dashboard is gone.

## CycleLogRecord

Frozen summary with cycle number, task ids (next + handover before/after), model, agent/run ids, statuses, hashes, verification result, and start/complete timestamps.

## Usage

Default logger is used automatically by `run_cycles`. For JSONL output, pass a custom logger:

```python
from pathlib import Path
from cyclopsctl.logging import CycleLogger

run_cycles(config, cycle_logger=CycleLogger(jsonl_path=Path("cycles.jsonl")))
```

Tests: `tests/test_logging.py`.
