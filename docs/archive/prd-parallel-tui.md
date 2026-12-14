# PRD: Parallel batch dashboard

## Overview

When a run starts two or three local tasks at once, the Rich dashboard shows one column per task. Each column has that task's model, step, and recent activity. A single-task cycle keeps the dashboard it has today.

This document is a **phase PRD**. It does not replace `docs/archive/prd.md`. It depends on the parallel batch that already ships (`max_agents` 2 or 3, worktrees, serial verification, landing on main). It does not depend on `docs/prd-iteration.md` or the factory sequence. Implement it with `cyclopsctl launch --prd docs/prd-parallel-tui.md` on a new tag.

No new question at parse time. No new config key. No new exit code.

## Problem

What the code does today:

- `render_dashboard` in `src/cyclopsctl/tui.py` draws one panel. The header is `Cycle {cycle_number}/{total_cycles}` from `RunDashboardState`, which starts at `0/0`. The phase starts at `idle`. The task line is `Waiting for next task…` until `next_task_id` is set. The step list is Resolve, Implementation, optional full verification, Snapshot handover, Update, Verify handover.
- Those fields change in `RichCycleLogger.log_cycle_start` and the later phase methods. `_run_single_cycle` is what calls `log_cycle_start`. A batch of two or more never enters `_run_single_cycle`. It calls `_run_parallel_worktree_batch` and returns. The header stays `Cycle 0/0`, the phase stays `idle`, and every step stays an empty circle.
- `state.json` is written at task selection (`phase: resolve`) and is not what the dashboard reads.
- Both worktree agents share one activity callback. `ActivityCallback` is `Callable[[str], None]`. `make_session` passes that single callback into every `CycleSession` and does not let a caller replace `on_activity` or `on_plan_update`. Tool lines from both agents land in one eight-line buffer. Consecutive prose lines are merged. A line has no task id. The worktree path inside a tool line is the only hint which agent it was.
- `AgentPlanState` is one list. A TodoWrite from one agent replaces the plan the other agent just wrote.
- The heartbeat (`still running`) is drawn only when the phase is `implementation`, `verify-fix`, `update`, or `cloud`. An `idle` panel draws no heartbeat, including while a full suite runs.
- Verification of a batch is one worktree at a time (`verify_lock` in `run_parallel_worktree_batch`). The log file is `verify-task-<id>-cycle-<n>.log`. The dashboard never shows that name. The single-task suite step does show `verify-cycle-<n>.log` and the elapsed time.
- After both members finish, update and commit run on the main checkout in ascending task id order (`finish_landed_tasks`). The panel does not say which member that is.
- The cleanup agent that runs when the main checkout is dirty (`_recover_dirty_main_checkout`) also uses the shared session and does not call `log_cycle_start`. That wait looks like the same idle panel.

A batch that is implementing, verifying, or updating is invisible except as an unsorted activity tail.

## Goals

- A real run whose batch has two or three tasks replaces the single column with one column per member for the rest of that batch: implementation, verification, landing, update, and commit.
- The header shows the cycle number and total the loop already has when it logs `batch:`, plus the member ids. It does not stay `0/0`.
- Each column shows that member's title, model, phase, steps, agent plan, and last activity lines. Activity and plans do not cross columns.
- A member waiting on the verification lock looks different from the member whose suite is running. The running suite names its log file and elapsed time.
- A parked member shows the reason and stays visible. It does not look idle and it does not show an update step in progress.
- The dirty-checkout cleanup agent, when it runs, uses the single column with phase `clean-main` until the batch agents start. Then the split replaces that column.
- `--plain` stays plain text. A phase change for a member is one log line. There is no ASCII split.
- A batch of one, `--dry-run`, and `max_agents = 1` keep today's panel, byte for byte in the existing render tests.

## Non-goals

- Changing how a batch is chosen, how worktrees are created, how verification is locked, or how landing and commit work.
- A fourth column. `max_agents` is already at most 3.
- The pipeline desk. This is the run window only.
- Mouse, scrolling back past the eight-line buffer, or a full transcript view. Durable detail stays in `cycles.jsonl` and the verify logs.
- A new `run` exit code, a new `[parallel]` key, or a parse-time question.
- Cloud tasks. A cloud cycle keeps the single cloud panel.
- Coloring or grouping the existing single-task activity buffer by guessing a worktree path out of the line.
- Showing the cleanup agent as its own split column. It is one agent on the main checkout.

## Terms

- **Member:** one task id in the current batch.
- **Pane:** the column for one member. It owns that member's phase, steps, plan, and activity buffer.
- **Split:** the dashboard while `len(batch) >= 2` on a real run. The single-column body is not drawn in that mode.
- **Pane phase:** the word in that column. One of `implementing`, `waiting to verify`, `verifying`, `verify-fix`, `ready-to-land`, `parked`, `update`, `done`.

## When the split is on

Turn the split on at the existing log line `Starting parallel worktree agents`, after a cleanup agent has returned if one ran. Pass the cycle number, `config.cycles`, the member ids in batch order, each member's title, and each member's model id (`model_router.route` is already called per member in `start_agent`). Capture the same queue snapshot `_run_single_cycle` would have passed to `log_cycle_start`, and show the queue strip above the panes.

Mark every member in that strip with the current-task marker, not only the anchor. The single-task strip still has one current id.

Turn the split off when the batch function returns, including when it raises. A later single-task cycle uses the single column again and starts from `log_cycle_start` as it does today.

`--dry-run` does not turn the split on. It does not start agents.

## Cleanup agent

If `_recover_dirty_main_checkout` starts an agent, set the single-column phase to `clean-main` before `start_implementation`, set the header cycle numbers from the cycle the batch is about to use, and list the batch ids on the task line (`Tasks 5, 6`). Feed that agent's activity and plan into the single buffer. The step list for this wait is one running step, `Clean main checkout`. The other cycle steps stay hidden.

When the split turns on, drop that buffer. Do not copy it into a pane.

If no cleanup agent runs, the panel may stay at its defaults until the split turns on. That gap is only the time to plan the batch and create worktrees.

## Layout

The header is `Cursor Cyclopsctl`, then the cycle, then the member ids:

```text
Cursor Cyclopsctl  ·  Cycle 1/34  ·  Tasks 5, 6
```

The progress bar uses that same cycle number and total. Completed cycles are the cycles already finished before this batch. The bar does not advance when a member finishes. It advances only when the batch function returns and a later cycle starts, which is the same rule as a single-task cycle completing.

Under the bar, the existing warning lines and the queue strip. Then one row of panes. Pane order is batch order, left to right.

Each pane is a bordered panel:

- Title: `Task <id> — <title>`. A long title truncates with an ellipsis. It does not wrap onto the activity.
- `Model` and the model id.
- `Phase` and the pane phase. A parked pane adds the reason (`breach` or `conflict`) and the path list from the parallel record (`breachPaths` or `conflictPaths`). A verifying pane adds the log name. A member with `skipCommit` shows `not committing` once the update step has finished.
- `Steps`, using the same icons as today (`○` pending, `●` running, `✓` done, `✗` failed):
  - Implementation
  - Full verification (cyclopsctl), only after that member's implementation has finished and verification is due for the cycle. The running label matches today's suite label: elapsed time and `verify-task-<id>-cycle-<n>.log`. A cycle with verification not due hides this step in every pane.
  - Update, only from `ready-to-land` onward. A parked member does not show it as running.
- `Agent plan`, the same TodoWrite rendering as today, for this member only. Hidden when that member has no plan.
- `Recent activity`, the same line wrapping as today, eight lines, for this member only. Hidden until the first line.

A console width below 110 columns stacks the panes vertically in batch order instead of side by side. Each stacked pane is full width. At 110 and above, the panes share the width equally. Activity wrapping uses the pane's inner width, not the full console width.

The heartbeat is per pane. It uses that pane's phase and that pane's last activity time. It is shown for `implementing`, `verifying`, `verify-fix`, and `update` when that pane has had no new line for the same idle threshold the single panel uses. `waiting to verify`, `ready-to-land`, `parked`, `done`, and `clean-main` do not show it. `clean-main` uses the single-column heartbeat instead, by adding `clean-main` to the active phases for that wait only.

## Pane phases

Set the phase from the batch, not from a timer.

| Moment | Pane |
|---|---|
| `start_agent` called, `handle.wait` not returned | `implementing`. Implementation step running. |
| `handle.wait` returned, this member has not entered the verification body | `waiting to verify`. Implementation step done. Verification step pending. |
| Inside the verification body for this member, suite process running | `verifying`. Verification step running. |
| `run_verify_fix` in progress for this member | `verify-fix`. Verification step running. Activity is the fix agent. |
| Record written `ready-to-land` | `ready-to-land`. Verification step done, or hidden when verification was not due. On that transition the hook is called as `(task_id, "ready-to-land", "verify-failed")`, and the pane renders the verification step as ✗ while the phase stays `ready-to-land`. |
| Record written `parked` | `parked`. The step that failed is `✗` (verification for a breach before the suite, or the land step does not exist yet: a land conflict happens after `ready-to-land`, so set verification `✓` if the suite passed, and show the conflict on the phase line). |
| `update_fn` called for this member | `update`. Update step running. |
| That member's commit attempt finished, or commit was skipped | `done`. Update step done. |
| `update_fn` or the commit raises for this member | Leave the pane at `update` with the update step `✗`. Other members keep going, matching `finish_landed_tasks`. |

A member whose record is already `ready-to-land` when the worker starts (resume) opens its pane at `ready-to-land` and does not show Implementation as running.

Landing itself has no separate phase. The pane stays `ready-to-land` while its diff is applied. A conflict moves it to `parked`.

## Activity and plans

Add two sinks that take a task id. The single-task `ActivityCallback` and plan callback stay as they are.

`make_session` must take `on_activity` and `on_plan_update` from its keyword arguments the same way it already takes `budget`, so a worktree session can install the member's sinks. The cleanup agent keeps the default sinks.

`start_agent` passes those sinks. Lines from member A never enter member B's buffer and never enter the single-column buffer while the split is on. Prose merging stays, and it merges only inside one pane.

A verify-fix agent uses the same sinks as that member's implementation agent.

Plain `CycleLogger` implements the new methods as no-ops except `note_parallel_phase`, which logs one warning: `parallel pane task=<id> phase=<phase>`. Rich mode logs that same line to `cycles.jsonl` and updates the pane.

## Modules

| Piece | Role |
|---|---|
| `src/cyclopsctl/tui.py` | Pane state, split render, per-pane activity and plan, `clean-main` on the single column |
| `src/cyclopsctl/loop.py` | Turn the split on and off, wire per-member sinks in `start_agent`, set `clean-main` around the cleanup agent, report phase changes from the batch hooks |
| `src/cyclopsctl/parallel_schedule.py` | Call the phase hook at the moments in the table above. The hook is optional and defaults to doing nothing, so existing batch tests stay headless |

The phase hook is a callable passed into `run_parallel_worktree_batch`, `land_ready_worktrees`, and `finish_landed_tasks`. It is `(task_id, phase, detail)`. The phase hook detail is one string: for parked, `breach` or `conflict`, then a newline, then one repo-relative path per line; verifying passes only the log file name; done passes `not committing` or empty; update failure passes `failed`. No Rich import from `parallel_schedule.py`.

## Tests

Pytest. No live agent, no Rich live console, no desktop. Render to a string or to Rich segments at a fixed width.

`tests/test_parallel_tui.py`

- A dashboard state with no batch still renders `Cycle 0/0`, phase `idle`, and `Waiting for next task…`. Existing single-column cases in `tests/test_tui.py` stay as they are.
- `begin` for tasks 5 and 6 at cycle 1 of 34 renders `Cycle 1/34` and `Tasks 5, 6`, and does not render `Waiting for next task…`.
- An activity line appended for task 5 appears in task 5's pane and not in task 6's. A following prose line for task 6 does not merge into task 5's last line.
- A TodoWrite applied for task 6 does not show under task 5.
- Task 6 `verifying` with a log name renders `waiting to verify` for task 5 and the log name plus a running verification step for task 6.
- A parked task 5 with reason `breach` and one path renders that reason and path, and does not show Update as running.
- Width 80 stacks the two pane titles in order. Width 120 places them in one row.
- `clean-main` renders that phase and the step `Clean main checkout`, and does not render the split.
- Plain logger `note_parallel_phase` records `parallel pane task=6 phase=verifying` and does not require a console.
- `make_session` honors an `on_activity` passed by the caller. A second session constructed without that argument still receives the run's default callback.

`tests/test_parallel_schedule.py` — a fake phase hook receives `implementing` before `wait` returns and `waiting to verify` or `verifying` from the finish path. Callers that omit the hook behave as they do today.

## Acceptance

```bash
python -m pytest tests/test_parallel_tui.py tests/test_tui.py tests/test_parallel_schedule.py
```

`python -m pytest` passes.

Manual, once, not part of the agent test budget. A run with `max_agents = 2` and two pending tasks whose paths do not overlap. While both agents are in their worktrees, the run window shows two panes, each with its own task id and moving activity. When the first suite starts, one pane says `verifying` and names `verify-task-<id>-cycle-<n>.log`, and the other says `waiting to verify`. A single-task cycle later in a run, or a run with `max_agents = 1`, shows the original one-column panel.

## Documentation

Update in the same phase:

- `docs/tasks/parallel-batch-tui.md` — when the split turns on, the pane phases, the cleanup column, and the plain log line. One line in `docs/index.md` next to the other parallel batch pages.
- `README.md` — one sentence next to the dashboard description: a batch of two or three local tasks uses one column each, and a single task keeps one column.

State in that doc: the split is a view of the batch the run already started. It does not choose the batch, and `--plain` stays one log line per phase change.
