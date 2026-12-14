# Empty queue completion

When the native queue has no pending parent tasks, `TaskBackend.get_next()` returns `found: false`. The cyclopsctl treats that as **normal completion**, not a failure. **Phased tags** with a current gate or deferred later-phase work are not "empty" — see `docs/tasks/phase-queue-hold.md` and `docs/tasks/phase-gates.md`. A run that stops with only **held** cloud tasks left is not empty either (exit **6**, `docs/tasks/cloud-held-exit.md`).

## API

`get_next_task` returns `NextTaskLookup`:

| Field | Meaning |
|-------|---------|
| `found` | `True` when a parent task is available |
| `task` | `NextTaskResult` when `found` is `True`; otherwise `None` |
| `tag` | Active tag from native store |

Store or backend errors are reserved for corrupt JSON, missing required files, or invalid task objects when `found` is `True`.

## Run loop

`run_cycles` checks `lookup.found` at the start of each cycle:

- **Empty queue** — log a warning with completed/requested cycle counts, set `RunLoopResult.empty_queue = True`, return immediately (no agent session started).
- **Partial run** — if `--cycles` exceeds remaining work, stop when the queue is exhausted without error. An open scored-loop objective is not an exhausted queue: the run measures and plans after the scaffold budget (`docs/tasks/iteration-cycle-hook.md`).

`cyclopsctl run` exits **0** and prints how many verified cycles completed in the run, e.g. `Task queue empty (tag='master'). Completed 2 verified cycle(s) in this run at ...`

## Not runnable is not complete

Before accepting an empty `next`, the loop lists the tag's non-done tasks (`list_pending`) and keeps those with a runnable status (`pending` / `in-progress`) that are not in the resume exclude set. If any remain, it raises `TaskQueueBlockedError` (`task_selection.py`) with:

| Field | Meaning |
|-------|---------|
| `pending_ids` | Runnable tasks that were never offered |
| `excluded_ids` | Ids skipped this run (`--resume` skips of tasks that are `done` in the store) |
| `blocked_ids` | `NextTaskLookup.blocked_task_ids` from the backend (tasks waiting on unfinished dependencies), else `pending_ids` |
| `reason` | The backend's own explanation (`NextTaskLookup.reason`) |

The run stops with that error: no `Task queue empty` message, `empty_queue` stays `False`, the state file is **not** cleared (`tracker.mark_completed()` is not called), and history is not written. The same guard runs after each cycle when `write_next_handover` would otherwise write `# Task ID: 0` while runnable work remains. Tasks with parked statuses (`blocked`, `deferred`, `review`, `cancelled`) do not count as remaining work on an unphased tag. A phased tag with a current gate is not an empty queue even when the only leftover tasks are `deferred`; see `phase-queue-hold.md`.

Regression: a relaunch mid-phase with a stale resume list used to skip the runnable frontier, find nothing left, and report the phase complete with tasks still pending.

## Verification

During handover verification, a secondary queue `next` that returns an empty queue is treated as advancement (all work complete).

## Files

- `src/cyclopsctl/tasks/types.py` — `NextTaskLookup`, shared dataclasses
- `src/cyclopsctl/tasks/native_backend.py` — native `get_next`
- `src/cyclopsctl/loop.py` — early stop on empty queue; `_raise_if_queue_blocked` / `_remaining_runnable_ids`
- `src/cyclopsctl/task_selection.py` — `TaskQueueBlockedError`
- `src/cyclopsctl/cli.py` — success message and exit 0; `TaskQueueBlockedError` is a known run error (exit 2)
- `src/cyclopsctl/verify.py` — secondary empty-queue handling

Tests: `tests/test_tasks_cli.py`, `tests/test_loop.py`, `tests/test_verify.py`, `tests/test_queue_recovery.py`, `tests/test_task_resume.py`.
