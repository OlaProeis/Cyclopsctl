# Run recovery loop guard and audit log

Pure loop detection and structured logging for the run-recovery phase (`docs/archive/prd-run-recovery.md`). Diagnostic packet assembly and locked path widening are in `docs/tasks/recovery-diagnostic-packet.md`. The recovery agent is `docs/tasks/recovery-agent.md`. Loop hooks are not wired yet.

## Module

`src/cyclopsctl/recovery.py`

| API | Role |
|-----|------|
| `LoopGuard` | Count reopen pairs and non-advancing task turns within one `run_cycles` call |
| `RecoveryResult` | Frozen dataclass for a recovery agent outcome (`action`, `diagnosis`, `add_paths`, `target_task_id`, `incident_key`, `agent_id`, `run_id`) |
| `resolve_recovery_log_path` | `.cyclopsctl/logs/recovery.jsonl` under the project root |
| `append_recovery_log` | Append one sorted JSON line and call `record_runtime_fact` with the `recovery` tag |

## LoopGuard

Initialize with `loop_threshold` (typically `config.recovery.loop_threshold`).

- `record_reopen(caller_id, owner_id)` increments `pair_reopens[(caller_id, owner_id)]`. When the count reaches `loop_threshold`, returns incident key `loop:{caller_id}:{owner_id}`.
- `record_non_advance(task_id)` increments `task_non_advance[task_id]`. At threshold, returns `loop:task:{task_id}`.
- `reopen_pair_count`, `non_advance_count`, `reset_reopen_pair`, and `reset_non_advance` inspect or clear counters.

## recovery.jsonl

Each line is a JSON object:

| Field | Notes |
|-------|--------|
| `time` | UTC ISO timestamp |
| `tag` | Active task tag |
| `incident_key` | Stable key for cap accounting (e.g. `loop:9:4`) |
| `kind` | Failure class (e.g. `loop_detected`) |
| `exit_code` | Orchestrator exit code that triggered recovery |
| `action`, `diagnosis` | Recovery outcome text |
| `add_paths` | List of paths the agent asked to widen |
| `target_task_id` | Task whose `paths` would be widened |
| `agent_id`, `run_id` | Optional Cursor ids when known |

`append_recovery_log` also appends a runtime fact via `record_runtime_fact` so the next cycle sees the incident without reading the log.

## Related config

`[recovery]` bounds are documented in `docs/setup/recovery-config.md`. Loop hooks in `loop.py` and `run_recovery` are not wired yet.

## Tests

`tests/test_recovery.py` — threshold triggers and incident keys for reopen pairs and non-advance turns, reset helpers, JSONL field round-trip, and runtime fact tagging.