# Phase steps in the run loop

`--cycles` counts task cycles only. Gate evaluation and replans run in `loop.py` when no task is eligible, and they do not decrement the cycle counter.

Unphased tags and `run --dry-run` skip this path. Dry-run never starts gate commands or replan agents; phased dry-run stops at the uncleared gate after listing simulated task cycles (`docs/runtime/dry-run-phases.md`).

## Order

`_advance_when_no_eligible_task` runs only after selection finds nothing:

1. **Pending gate replan.** If a passed gate still has `replan: pending`, `run_pending_gate_replan` runs. An `applied` patch rewrites `current-handover-prompt.md` from `tasks next`. The loop selects again.
2. **Settled pending gate.** `evaluate_gate` runs when the current phase is settled and its gate is `pending`. On `passed`, the handover is rewritten, and the gate replan runs in the same process when the gate now has a pending replan. Another `applied` patch rewrites the handover again. The loop selects again, so the next phase's task can run in the same `cyclopsctl run`.
3. **Waiting, failed, or error.** The run stops. `empty_queue` stays false. `RunLoopResult.phase_stop` is the outcome (`waiting`, `failed`, or `error`) and `phase_stop_exit` is the code from evaluation (3, 4, or 2). A later run that finds the gate already `waiting` or `failed` stops the same way and does not run the mechanical command again.
4. **Held cloud tasks.** If `RunLoopResult.held` is non-empty, the run stops with exit 6 and does not call `run_stuck_replan`. A `waiting` or `failed` gate stop earlier in this function keeps its own exit code and appends the held-task lines. See `docs/tasks/cloud-held-phase.md`.
5. **Stuck replan.** Otherwise `run_stuck_replan` runs. An `applied` patch rewrites the handover and the loop selects again. A disabled or capped stuck replan sets `phase_stop` to `stuck` and `phase_stop_exit` to 5, without `empty_queue`.
6. **Legacy stop.** `TaskQueueBlockedError` when runnable tasks remain, or `empty_queue` when the queue is finished. A current gate still refuses the empty-queue completion (see `docs/tasks/phase-queue-hold.md`).

A pass or an applied patch is what refreshes the handover. Waiting and failed stops also rewrite it so the Task ID 0 text names the gate.

## Dynamic task-budget expansion on replan

When an `applied` gate replan or stuck replan adds new tasks (`len(outcome.added_ids) > 0`), `_expand_task_budget` in `loop.py` automatically expands the run's task budget (`tasks_remaining`, `RunLoopResult.added_tasks`, and the attempt safety cap) by the number of newly added tasks, emits a stderr notice, and notifies the live TUI (`on_tasks_added` / `set_total_cycles`). This ensures a `--cycles N` / `--tasks N` run that originally matched the queue size does not stop short because a replan inserted follow-up work. Desk runs also record `tasks_added` and `cycles_requested` in `desk_run.py` / `desk.py`.

After a task cycle, `write_next_handover` may return no next task while a gate still holds later phases. `_run_single_cycle` skips `_raise_if_queue_blocked` when `load_phase_queue_hold` is non-null so the next resolve can run gate evaluation or replan instead of failing mid-run (`tests/test_phase_acceptance_unattended.py`).

The loop allows at most 32 of these non-cycle steps per run, then stops with `phase_stop` `error` so a replan that never settles cannot spin.

`phase_stop`, `phase_stop_exit`, and `phase_run_stop` are recorded on the result. `cyclopsctl run` returns `phase_stop_exit` and prints one stderr line (`docs/tasks/phase-exit-codes.md`).

## Files

- `src/cyclopsctl/loop.py` — `_advance_when_no_eligible_task`, `_evaluate_settled_pending_gate`, `_run_one_gate_replan`, `_refresh_handover_after_phase_change`
- `src/cyclopsctl/phases/evaluate.py` — gate evaluation and the failure brake
- `src/cyclopsctl/phases/replan_gate.py` — `run_pending_gate_replan`
- `src/cyclopsctl/phases/replan_stuck.py` — `run_stuck_replan`

Tests: `tests/test_phase_loop.py`.
