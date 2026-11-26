# Phase queue hold

A phased tag is not finished while a gate is still the current phase. `RunLoopResult.empty_queue` is set only when `phase_queue_hold` is `None` (no current phase, or the tag has no `phases.json` entry). Parked statuses on an unphased tag still count as an empty queue.

## Hold

`phase_queue_hold` in `phases/predicates.py` returns a `PhaseQueueHold` for the first phase whose gate is not cleared (`current_phase_name`). The hold carries the phase name, gate id, gate state, and replan outcome. `state_label()` is `passed, replan pending` when the gate passed but its replan is still `pending`; otherwise it is the gate state.

`deferred_in_closed_phases` lists `deferred` task ids whose `phase` is outside `open_phase_names`. Those ids exist only while a gate holds later phases (the failure brake). `load_phase_queue_hold` in `phases/selection.py` loads definitions and `phase-state.json` for the active tag and returns that hold. It does not treat deferred tasks on an unphased tag as remaining work.

## Run loop

When `tasks next` finds nothing on an unphased tag, `_raise_if_queue_blocked` still runs first. Runnable `pending` / `in-progress` tasks raise `TaskQueueBlockedError`. A phased tag runs gate evaluation and replans first (`docs/tasks/phase-loop.md`); a waiting or failed hold still stops here. If the lookup is empty and a hold exists:

- the run logs the gate id and `state_label()` and returns with `empty_queue` left `False`
- `tracker.mark_completed()` is not called
- `write_next_handover` rewrites `current-handover-prompt.md`

The process exits **3** or **4** with one stderr stop line (`docs/tasks/phase-exit-codes.md`); it must not print `Task queue empty`.

## Handover

`render_synced_handover` still writes `# Task ID: 0` when there is no next task. With a hold, the status section is `## Status: Gate <id> is <state label>` and names the phase. That text does not say the queue is complete. Without a hold, the status stays `## Status: Task queue complete`.

`write_next_handover` loads the hold only when `tasks next` returns no task, so a real next task is unchanged.

## Files

- `src/cyclopsctl/phases/predicates.py` — `PhaseQueueHold`, `phase_queue_hold`, `deferred_in_closed_phases`
- `src/cyclopsctl/phases/selection.py` — `load_phase_queue_hold`
- `src/cyclopsctl/loop.py` — empty lookup versus gate hold
- `src/cyclopsctl/prompt.py` — Task ID 0 status text
- `src/cyclopsctl/bootstrap.py` — `write_next_handover` passes the hold into the renderer

Tests: `tests/test_phase_completion.py`.
