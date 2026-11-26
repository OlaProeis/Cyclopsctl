# Held cloud tasks and phase gates

A task in `RunLoopResult.held` keeps its phase from settling. The gate for that phase does not run, and a stuck replan does not start. Exit code 6 is the stop when the loop would otherwise call `run_stuck_replan`. A gate that is already `waiting` or `failed` still stops first, with its own exit code, and the held-task lines are printed as well.

Holds are in-memory for one run (`cloud-hold.md`). The unphased exit-6 path is `cloud-held-exit.md`.

## Settlement

`phase_settled` and `phase_complete` in `phases/predicates.py` take optional `held_ids`. A phase that contains one of those ids is not settled and not complete, even when every stored status is `done` or `cancelled`.

`_evaluate_settled_pending_gate` passes `result.held` into `phase_settled`, so `evaluate_gate` is not called for that phase. Gate evaluation itself is unchanged.

`detect_stuck_phase` and `run_stuck_replan` take the same `held_ids`. A pending id in that set is not a stuck target. A pending gate whose phase still holds one of those ids is not a gate step.

## Run loop order

Inside `_advance_when_no_eligible_task`, after pending gate replans and after a settled pending gate has been evaluated:

1. A `waiting` or `failed` stop (fresh evaluation or an already settled gate) keeps exit **3** or **4**. When `held` is non-empty, `_emit_held_cloud_task_lines` prints the same stdout lines as exit 6 (`task <id> <reason>; <advice>`). `phase_stop` stays the gate outcome.
2. If `held` is still non-empty, the loop calls `_finish_if_held_cloud_tasks` and returns. `phase_stop` is `held`, `phase_stop_exit` is **6**, `empty_queue` stays false, and `run_stuck_replan` is not called.
3. Otherwise the existing stuck replan and empty-queue stops run.

## Tests

- `tests/test_phase_loop.py` — held task in the current phase skips the gate command and exits 6; a failed gate in another phase keeps exit 4 and prints the held line.
- `tests/test_replan_stuck.py` — `held_ids` makes `detect_stuck_phase` return nothing and `run_stuck_replan` does not call `create_agent`.

## Files

| Piece | Role |
|-------|------|
| `phases/predicates.py` | `phase_has_held_task`, `held_ids` on `phase_settled` / `phase_complete` |
| `phases/replan_stuck.py` | `held_ids` on `detect_stuck_phase` and `run_stuck_replan` |
| `loop.py` | Held ids on settlement; emit lines on gate stops; exit 6 before stuck replan |
