# Iteration calls from the cycle loop

`run_cycles` in `loop.py` is the caller of `advance_iteration`. The state machine stays in `iteration.py` (`docs/tasks/iteration-advance.md`).

## Scaffold vs attempt cycles

| Task | Verify | Update | Commit baseline / per-task commit | Path breach (main) |
|------|--------|--------|-------------------------------------|-------------------|
| Scaffold (no `attempt`) | Full orchestrator path when due | Update handover prompt | When `[git] commit_per_task` is on | Repair once before verify |
| Attempt (`attempt` ≥ 1) | Skipped | Skipped | Skipped | Skipped |

After a successful **attempt** implementation, `_finish_iteration_attempt_cycle` marks the task `done`, records `iteration attempt <n> task <id>`, calls `advance_iteration`, and writes the next handover (or Task ID 0 when finished). Cycle logs use `verification_result=skipped` for those cycles. Implementation failures keep the normal `AgentRunError` without measure or plan.

## When it runs

1. After a successful attempt implementation (attempt path above), once the task is `done`, and before the next handover is written. Scaffold tasks call `advance_iteration` only through the idle-queue path below. Dry runs skip `advance_iteration`.
2. When the selector finds nothing runnable, and only after phase-hold and cloud-hold checks have declined to stop. Exits 3 (waiting), 4 (failed), 5 (stuck), and 6 (cloud hold) return first and do not measure. Dry-run idle does not measure. This includes the moment `--cycles` has just hit 0 after the last scaffold task: an open objective (`pending` or `running`) still measures and plans. Choosing fewer cycles than the pending scaffold does not.

## Scaffold budget

`--cycles` counts implementations of tasks that already exist. Measure and plan do not. When that budget is spent and a scaffold task is still unfinished, the run stops. When it is spent, the scaffold is done, and the objective is still open, attempt implementations continue until an iteration stop rule. Launch on an open objective defaults the cycle question to the full pending scaffold count and says those cycles are the scaffold.

## Results

| Return | What the loop does |
|--------|--------------------|
| `promoted` | Rewrites the handover for the pending attempt and continues. An idle-queue promotion does not consume `--cycles`. |
| `finished` | Writes a `# Task ID: 0` handover that names status, reason, and winning score, then stops with exit 0 (`empty_queue`). |
| `idle` | Keeps today's empty-queue or next-task handover behavior. |

A barren `idle` (the next call would measure again) is latched for the rest of the run. The latch clears when another attempt implementation finishes. `iteration_measurement_pending` is that check.

Ctrl+C during measure or plan still raises `RunInterruptedError` from `advance_iteration`.

## Tests

`tests/test_iteration_loop.py` — scaffold cycles run orchestrator verification and update; attempt cycles skip verify, update, and per-task commit; three tasks that share an `attempt` produce one measurement; a deferred attempt is promoted and then implemented inside the cycle budget; a waiting gate and a held cloud task do not measure; a finished objective writes the Task ID 0 handover; a stopped objective does not promote or measure. The matrix is in `docs/testing/iteration-loop-tests.md`.
