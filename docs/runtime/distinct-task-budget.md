# Distinct-task run budget

`_run_cycle_loop` in `src/cyclopsctl/loop.py` stops a run when enough **distinct tasks** have finished, not when the loop has spun a fixed number of times. The configured budget is `CyclopsctlConfig.cycles` (TOML alias `tasks = N`; CLI `--tasks` / `--cycles` when wired). Phase gate steps and iteration promotion retries still do **not** consume that budget (`docs/runtime/cycle-orchestration.md`).

## What counts as one completed task

`RunLoopResult.completed_tasks` increments (and `completed_cycles` mirrors it for older callers) only the first time a task id lands as done in the current run:

| Turn | Counts toward budget? |
|------|------------------------|
| Local verified completion (`verification_result == "passed"`) | Yes |
| Dry-run simulated task (`verification_result == "dry-run"`) | Yes |
| Cloud cycle finished successfully | Yes |
| Parallel resume when the task store reports `done` | Yes |
| Path-breach **reopen** (`verification_result == "reopened"`) | No; increments `reopen_attempts` |
| Held or failed cloud task | No |
| Re-run of an already-completed task id in this run | No |
| Recovery agent turn (future loop wiring) | No; increments `recovery_attempts` |
| Iteration scaffold attempt (`verification_result == "skipped"`) | No |

Reopens and extra turns on the same task id may still append `CycleOutcome` rows; they do not shrink `tasks_remaining` until a **new** id completes.

## Safety cap on loop attempts

Every loop iteration bumps `total_attempts` (gate-only retries decrement it so promotion spins do not burn the cap). When:

`total_attempts >= max(config.cycles * config.recovery.max_total_attempts_factor, config.cycles + 20)`

the loop exits cleanly with `RunLoopResult.phase_stop = "attempt_limit"`, `phase_stop_exit = 2`, and a stderr line naming the limit. Defaults come from `[recovery]` (`docs/setup/recovery-config.md`).

## Result fields

| Field | Meaning |
|-------|---------|
| `completed_tasks` | Distinct task ids that consumed the budget this run |
| `completed_cycles` | Same value as `completed_tasks` (backward compatibility) |
| `added_tasks` | Extra distinct-task budget slots automatically added by gate/stuck replans during this run |
| `remaining_runnable_task_ids` | Tuple of runnable pending task ids still left in the queue when the loop ends on a non-empty budget cap (non-dry-run) |
| `reopen_attempts` | Path-breach reopen turns in this run |
| `recovery_attempts` | Recovery-agent turns (when loop hooks record them) |

## Tests

`tests/test_loop_budget.py` covers reopen + two distinct tasks, no double-count on repeated ids, and attempt-limit stop. Integration tests that previously assumed “one loop iteration == one budget slot” (for example held cloud or reopen-only partial runs) should use `--tasks 1` or assert `completed_tasks` instead of raw outcome count.