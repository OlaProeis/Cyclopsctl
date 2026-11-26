# Dry-run with phased tags

`cyclopsctl run --dry-run` on a phased tag lists task cycles the run would execute **up to the first uncleared gate**. It uses the same `get_next_task` / `task_eligible` rules as a live run but never starts agents, gate mechanical commands, or replan sessions.

## Simulation

Each planned cycle records a `dry_run_plan` (same as unphased dry-run). After the plan, the loop treats that task id as finished for the rest of the dry run by adding it to `resume_exclude`. The next iteration selects again with phase rules, so multiple pending tasks in the current open phase appear as separate planned cycles until nothing is eligible.

## Stop at gate

When selection returns empty, dry-run calls `_finish_dry_run_idle` in `loop.py` instead of `_advance_when_no_eligible_task`:

- Reads the blocking gate via `load_phase_queue_hold` (`phases/selection.py`).
- Sets `RunLoopResult.dry_run_gate_id` and logs a warning naming the gate and state (`state_label()`).
- Does **not** call `evaluate_gate`, `run_pending_gate_replan`, `run_stuck_replan`, or refresh the handover.

Unphased tags keep the previous idle behavior (empty queue or `TaskQueueBlockedError`).

## CLI message

When a gate stopped planning, stderr includes `Stops at gate '<id>'.` after the planned cycle count.

## Related behavior (unchanged)

| Concern | Dry-run |
|---------|---------|
| SDK bridge | Skipped |
| Run history | Not written |
| Phase steps (`_advance_when_no_eligible_task`) | Not entered |

See also `docs/runtime/run-observability.md` for JSONL events, `docs/runtime/dry-run-cloud.md` for cloud executor precondition lines on dry-run, and `docs/tasks/phase-loop.md` for live gate/replan steps.

## Files

- `src/cyclopsctl/loop.py` — `_finish_dry_run_idle`, simulated `resume_exclude` after each dry cycle, `_report_cloud_dry_run` for cloud tasks
- `src/cyclopsctl/cli.py` — dry-run completion line with gate id
- `tests/test_runner.py` — `test_dry_run_*` (gate id in output, no gate subprocess; cloud precondition lines)