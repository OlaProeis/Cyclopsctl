# Maintenance agent runner

`run_maintenance` in `maintenance.py` runs one bounded maintenance agent, then keeps or rolls back the worktree through `evaluate_maintenance_gate`. `_run_cycle_loop` invokes it between cycles when `RunHealthMonitor` fires (`docs/runtime/maintenance-loop-wiring.md`). Prompt, gate, and snapshot details: `docs/runtime/maintenance-gate.md`, `docs/runtime/maintenance-snapshot.md`.

## `MaintenanceOutcome`

Frozen result: `status` (`applied`, `no_safe_fix`, `rejected`, `error`, `skipped`), `diagnosis`, `anomaly_kind`, `trigger_key`, optional `rejection_reason`, `changed_paths`, `committed`, `agent_id`, `run_id`, and before/after `VerificationMetrics`.

## Flow

1. **Snapshot.** `capture_maintenance_snapshot`. When the project is not a git worktree, return `skipped` (the capture helper already logs a warning) and do not start an agent.
2. **Guards.** Byte-snapshot `tasks.json` and `.cyclopsctl/tasks/phases.json` / `phase-state.json` the same way as `recovery.py` (`capture_phase_files_snapshot`, `guard_phase_files_after_agent_activity`). Restored after the agent returns, including when `RunInterruptedError` propagates.
3. **Agent.** Render `maintenance-prompt.md`. Tests inject `agent_runner(prompt) -> str`. Otherwise open a local agent (`agent_factory` or `create_local_agent`) with `config.maintenance.model` or the Grok standard preset, `setting_sources=[]`, and `maintenance.timeout_seconds`. One repair turn if the reply is not `{"action":"fixed"|"no_safe_fix","diagnosis":"..."}` (1–500 characters), matching `_recovery_exchange`.
4. **Gate.** `evaluate_maintenance_gate` with `commit_per_task` from `config.git`. Pass keeps edits and may commit `chore(cyclopsctl): <truncated diagnosis>` plus trailer `Cyclopsctl-Maintenance: <anomaly.kind>` when the author is configured and `changed_paths` do not overlap `pre_existing_dirty_paths`. Overlap stays on disk and logs the skip. `no_safe_fix` and rejection restore the worktree snapshot.
5. **Errors.** Non-interrupt agent or gate failures restore the snapshot and return `error`. `RunInterruptedError` propagates immediately and does **not** restore the worktree snapshot (byte guards still run).

## Audit

Each finished attempt (not an interrupt) appends one JSON line to `.cyclopsctl/logs/maintenance.jsonl`: `time`, `tag`, `anomaly_kind`, `trigger_key`, `status`, `rejection_reason`, `diagnosis`, `before_metrics`, `after_metrics`, `changed_paths`, `committed`, `agent_id`, `run_id`. The same attempt records one runtime fact via `record_runtime_fact(..., extra_tags=("maintenance",))`.

## Tests

`tests/test_maintenance.py` uses a fake runner and temp git repos: `no_safe_fix` rollback, gate rejection that keeps pre-existing dirty work, `tasks.json` / phase-file restoration, clean commit with trailer versus dirty-overlap skip, `maintenance.jsonl` plus the runtime fact, JSON repair, error restore, and interrupt without worktree restore.
