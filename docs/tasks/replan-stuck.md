# Stuck replan agent

Run one stuck replan when nothing is eligible, no gate step is due, and an open phase still has a `pending` task. The run loop does not call this yet (ordering is a later task). Task-status reconcile does reset the phase counter.

## Module

`src/cyclopsctl/phases/replan_stuck.py`

| API | Role |
|-----|------|
| `detect_stuck_phase` | Earliest open phase with a pending task, or `None` when a task is eligible or a gate step is next |
| `run_stuck_replan` | One agent replan, or a stuck stop when disabled or at the cap |
| `reset_stuck_replans_for_phase` | Set `stuckReplans` to 0 after a task in that phase becomes `done` |
| `StuckReplanResult` | `ran`, `stopped`, `reason`, `outcome`, `attempts`, `stuck_replans`, `exit_code` (5 when stopped) |
| `ReplanStuckError` | Definitions, the task store, or the prompt could not be loaded |

## Behavior

- Stuck means no `pending` or `in-progress` task is eligible, and the next step is not a gate. A gate step is a `waiting` or `failed` gate, a `passed` gate whose replan is still `pending`, or a `pending` gate whose phase is already settled. The last phase is a valid target when it has no gate.
- The target is the earliest open phase that still has a `pending` task. The prompt is `build_stuck_replan_context` with that phase and the `tasks next` lookup reason.
- Fresh agent each attempt, same model and implementation budget as gate replan (`stuck-replan`). Empty ops are `unchanged`. A valid non-empty patch is `applied` and records a runtime fact. One rejection gets one repair prompt. A second rejection is `rejected` and still counts. Applies patches via `apply_replan_patch(..., default_tier="medium")` so adds without `modelTier` or legacy `complexity` still get medium tier (gate replan does not pass `default_tier`).
- Each finished attempt appends one `kind: stuck` line. After the replan settles (including a double rejection), `stuckReplans` for that phase goes up by one in `phase-state.json`. An interrupt cancels the run, writes no log line, and does not increment.
- `replan_on_stuck` false, or `stuckReplans` already at `max_stuck_replans`, returns `stopped` with a reason that names the phase and the blocked task. `exit_code` is 5. The counter is not incremented.
- `loop.py` calls `reset_stuck_replans_for_phase` from task-status reconcile when the finished task is `done` and has a `phase`. A zero counter is left unchanged.

## Tests

`tests/test_replan_stuck.py` — deferred dependency cleared so the same process can select the task, three empty patches then a cap stop, double rejection counts once, counter persists in `phase-state.json` and resets after done, disabled does not increment, a settled pending gate is not stuck.
