# Local task batch selection

`src/cyclopsctl/parallel_schedule.py` chooses which local tasks share one cycle after the run has already selected the anchor (`tasks next`, handover, or `--task-id`). `loop._plan_and_mark_local_batch` calls it from `run_cycles` once that anchor is known. Worktrees, per-task prompts, verification, and apply are not part of this step.

## When the batch is one task

The planner logs `running one at a time: <reason>` and returns only the anchor when:

| Condition | Reason |
|-----------|--------|
| `parallel.max_agents` is 1 | `max_agents` |
| No `--cycles` slot remains beyond the anchor | `cycles` |
| `--task-id` is set (`pinned_task_id`) | `pinned task` |
| Anchor `executor` is `cloud` | `cloud task` |
| Anchor has no `paths`, an empty list, or a path of `.` | `no path list` |

A missing task store leaves the existing one-task cycle unchanged (no plan, no extra status write).

## Partners

When none of those apply, the batch holds at most `min(max_agents, cycles remaining)` tasks. Each member consumes one `--cycles` slot (`BatchPlan.slots_used`).

Other tasks with status `pending` are walked in numeric id order (the same order `tasks next` uses among pending tasks). A candidate is added only while the batch has room, it is local, its `paths` list is non-empty and not `.`, its dependencies are `done` or `cancelled`, its phase is open (`phase_is_open`), and `paths_overlap` is false against every member.

| Candidate | Effect |
|-----------|--------|
| Paths overlap a member | Skip and keep walking. Log `skip <id>: paths overlap <other>` (first overlapping member). |
| Dependencies unsatisfied | Stop. Log `stop <id>: dependencies`. Later tasks are not taken. |
| Phase not open | Stop. Log `stop <id>: phase`. |
| `executor` is `cloud` | Stop. Log `stop <id>: cloud task`. |
| Empty, missing, or `.` paths | Skip (not a partner) and keep walking. |

A batch of more than one task logs `batch: <id>, <id>, …`. If the walk adds nobody, the log is `running one at a time`.

## Memory

Before the second task is added, host memory is read once with the same floor as `host.wait_for_memory_headroom` (`MEMORY_HEADROOM_MIN_FRACTION`). Below that floor the planner logs `not enough free memory for a second agent`, does not wait, and leaves the partner `pending`. If memory cannot be measured, a partner is allowed. The read is not repeated for a third task.

## Status

On a real run (not `--dry-run`), every member is set to `in-progress` before any agent starts. A store error is logged and does not abort the cycle. The anchor is still marked again by the existing single-task cycle start.

## Tests

`tests/test_parallel_schedule.py` — overlap skip, dependency and cloud stops, phase stop, `--task-id` / `max_agents` / `--cycles` caps, one memory read, and in-progress marks for both members.
