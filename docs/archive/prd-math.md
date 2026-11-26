# PRD: Phase gates and replanning

## Overview

Add **phases** to a cyclopsctl task queue so one `cyclopsctl run` can work through a long research-style queue unattended: finish a batch of tasks, check the results with a command cyclopsctl runs itself, let a dedicated agent adjust the next batch, and keep going. When the queue gets stuck inside a batch, the run repairs the queue and continues instead of exiting.

The feature is opt-in per tag. A tag with no phases behaves exactly as it does today.

This document is a **phase PRD**. It does not replace `docs/prd.md`. Implement it with `cyclopsctl launch --prd docs/prd-math.md` on a new tag.

Do not implement this by renumbering task ids, and do not implement a gate as a normal queue task whose test the implementation agent is graded on.

## Problem

The queue this is aimed at is `G:\DEV\Math`: 115 tasks in four groups (41 orient, 36 calibrate, 24 discover, 14 close), where each group should only start after the previous group's results were checked. The runner has no way to express that. Later groups had to be held back by hand, the queue was run in three separate runs of 41, 36 and 24 cycles with the results checked in between, and the last 14 tasks are still parked as `deferred`.

What the code does today:

- `get_next_task` in `src/cyclopsctl/tasks/cli.py` selects the lowest `in-progress` task, otherwise the lowest `pending` task, whose dependencies are all `done` or `cancelled` (`DEPENDENCY_SATISFIED_STATUSES`). `deferred` is never selected and never satisfies a dependency. `cancelled` does satisfy one, so cancelling a blocker releases everything behind it.
- Id order only breaks ties among tasks that are already eligible. A later-group task with a low id and early dependencies starts in the middle of an earlier group. Nothing in `--cycles N` pauses between groups.
- A "check the data" task cannot act as a gate. `[verification] on_failure` defaults to `"continue"` (`src/cyclopsctl/verification.py`), so a red suite is recorded and the cycle goes on. `_reconcile_task_status_after_update` in `src/cyclopsctl/loop.py` then sets the task to `done` whatever status the agent left. An implementation agent asked to make a check pass will also write whatever the check requires.
- When nothing is selectable, `_raise_if_queue_blocked` in `loop.py` counts only `pending` and `in-progress` tasks as remaining work. A tag with 101 `done` and 14 `deferred` tasks ends with "Task queue empty", exit 0, and a handover that says the queue is complete. That is the current state of the Math project.
- When `pending` tasks remain but none is eligible, the run raises `TaskQueueBlockedError` and exits. Nothing tries to repair the queue.
- `task_source = "handover"` (the default) selects the handover's task through `get_task_by_id` and `pending_task_dependencies_satisfied` in `src/cyclopsctl/task_selection.py`, not through `get_next_task`. `--task-id` has its own path too. A rule added only to `get_next_task` is bypassed by both.

The pipeline desk (`docs/prd-pipeline-desk.md`) does not cover this. It runs separate PRDs on separate tags one after another and advances when a queue is empty. It has no check between rows and never edits tasks. This feature is one queue, several phases, one run.

## Goals

- One `cyclopsctl run --cycles N` walks every phase of a queue without an operator, as long as each gate passes.
- Between phases, cyclopsctl runs the gate's check itself and records the verdict. No agent decides pass or fail.
- After a passed gate, a dedicated replan agent may rewrite, add, or defer tasks in the next phase before it starts.
- When the current phase has unfinished tasks and none can run, a replan agent repairs that phase and the run continues, up to a cap.
- A check that ran and failed stays failed. Nothing an agent can do turns it into a new attempt.
- A stopped run says in one line why it stopped, and never reports an unfinished queue as complete.
- Human sign-off gates remain available per gate. They are off by default.

## Non-goals

- An agent that decides whether a gate passes. The verdict comes from a command's exit code or from an operator.
- Alternative work after a failed gate. A failed gate ends forward work on that tag. Writing up a negative result is a new PRD or a manual step.
- Phases that run in parallel, or a gate graph. Phases are one ordered list.
- Changing the default of `[verification] on_failure`, or the way a normal task is reconciled to `done`.
- Making the implementation or update agent responsible for deferring, deciding, or rewriting other tasks.
- Building or changing the pipeline desk.
- Running complexity analysis from inside a run.
- Changing task statuses in `G:\DEV\Math`. Build and test against fixtures only.

## Terms

- **Phase**: a named group of tasks. Phases have a fixed order.
- **Gate**: an optional check that sits after a phase. It is not a task and has no task id.
- **Cleared**: a gate whose state is `passed` and whose gate replan is not `pending`.
- **Current phase**: the first phase in order that has a gate that is not cleared. If no phase has such a gate, there is no current phase.
- **Open phase**: the current phase and every phase before it. If there is no current phase, every phase is open.
- **Settled**: a phase with no `pending` and no `in-progress` task.
- **Complete**: a phase whose tasks are all `done` or `cancelled`.
- **Skipped tasks**: tasks in a settled phase that are neither `done` nor `cancelled` (`deferred`, `blocked`, `review`).
- **Stuck**: nothing is eligible, no gate step applies, and an open phase still has a `pending` task.

## Files

All paths are under the project root. Both JSON files are keyed by tag at the top level, like `tasks.json`, and are written with `state.write_atomic`.

**`.cyclopsctl/tasks/phases.json`** holds definitions. The parser or the operator writes it. A run never writes it. Edit it while no run is active on the tag: a run reads it at startup, and a change made while a cycle is running is reverted (see Keeping agents out of gate state).

```json
{
  "master": {
    "phases": [
      {
        "name": "orient",
        "gate": {
          "id": "G0",
          "mechanical": "python scripts/gate_g0.py",
          "timeoutMinutes": 30,
          "human": false,
          "replan": true,
          "evidence": ["reports/gates/G0.md"],
          "protected": ["scripts/gate_g0.py"]
        }
      },
      { "name": "calibrate", "gate": { "id": "G1" } },
      { "name": "close" }
    ]
  }
}
```

- `name`: non-empty string, unique in the tag.
- `gate`: optional. A phase with no gate does not hold back the next phase. The last phase may have a gate; it then decides whether the queue counts as complete.
- `gate.id`: non-empty string, unique in the tag.
- `gate.mechanical`: optional command line. Run by cyclopsctl from the project root.
- `gate.timeoutMinutes`: optional, default 30.
- `gate.human`: optional bool, default `false`.
- `gate.replan`: optional bool, default `true`. Ignored on the last phase.
- `gate.evidence`: optional list of project-relative paths the replan agent is pointed at.
- `gate.protected`: optional list of project-relative files that must not change once cyclopsctl has seen them (see Gate evaluation).

Unknown keys, duplicate names or ids, and a task whose `phase` is not in the list are validation errors. A run on that tag fails at startup with the error text. It does not guess.

**`.cyclopsctl/tasks/phase-state.json`** holds what happened. Only cyclopsctl writes it. Per gate id:

- `state`: `pending`, `waiting`, `passed`, or `failed`. A gate with no entry is `pending`.
- `reason`: one line saying how it reached that state.
- `waitingFor`: `decision` or `protected`, set while the state is `waiting`.
- `evaluatedAt`, `exitCode`, `logPath`, `skippedTaskIds` from the last evaluation.
- `decision` and `note` from `phases decide`.
- `deferredTaskIds`: the task ids this gate deferred when it failed.
- `protectedHashes`: path to content hash.
- `replan`: `pending`, `applied`, `unchanged`, or `rejected` for the gate replan.

Per phase name: `stuckReplans`, the number of stuck replans since a task in that phase last became `done`.

**Logs.** Each mechanical run writes `.cyclopsctl/logs/gate-<id>-<n>.log`. Every replan appends one JSON line to `.cyclopsctl/logs/replan.jsonl`: time, tag, kind (`gate` or `stuck`), gate id or phase, agent and run id, the raw patch, the outcome (`applied`, `unchanged`, `rejected`), and the rejection reason if any.

## Task selection

A task may carry an optional string field `phase`. A task with no `phase` is selected exactly as today and never waits for a gate.

One predicate decides eligibility and every selection path uses it: `get_next_task`, `tasks next`, handover-mode selection, and the `--task-id` pin.

A task is eligible when today's rule holds (status `pending` or `in-progress`, dependencies `done` or `cancelled`) **and** it has no `phase` or its phase is open. The rule applies to `in-progress` tasks too. Among eligible tasks the existing order is unchanged: lowest `in-progress` first, then lowest `pending`.

- `--task-id` on a task in a phase that is not open fails with an error naming the gate. It does not run the task.
- When nothing is eligible because of a gate, the lookup reason says so, for example `phase 'calibrate' waits on gate G0 (waiting)`. `tasks next` prints that reason.
- `tasks list` and `tasks show` display `phase` when a task has one.

Task statuses decide only **when** a gate is evaluated. Only the gate's recorded `passed` opens the next phase. Cancelling or deferring tasks never opens a phase by itself: a phase whose tasks are all cancelled still has to pass its gate.

## Run loop

`--cycles` counts task cycles only. Gate evaluations and replans do not consume a cycle. One `cyclopsctl run --cycles N` repeats this until cycles run out or a stop below is reached:

1. If a task is eligible, run one verified cycle on it, as today.
2. Otherwise, if the current phase's gate is `passed` and its gate replan is `pending`: run the gate replan (see Replanning).
3. Otherwise, if the current phase is settled and its gate is `pending`: evaluate the gate (next section). On `passed`, run its gate replan if it has one and continue in the same process.
4. Otherwise, if the current phase's gate is `waiting` or `failed`: stop with that gate's exit code. This also holds for a run that starts in that state. It spends nothing.
5. Otherwise, if an open phase has a `pending` task, the run is stuck: run a stuck replan on the earliest such phase (see Replanning). When stuck replans are disabled or the cap is reached, stop as stuck. This includes the last phase, which may have no gate.
6. Otherwise end the run the way it ends today: empty queue, or `TaskQueueBlockedError` when `pending` or `in-progress` tasks remain that cannot run. Unphased tasks are never the target of a replan.

After a gate passes and after any applied patch, cyclopsctl rewrites `current-handover-prompt.md` from `tasks next` before the next cycle.

While a gate holds back work, the handover cyclopsctl writes keeps the `# Task ID: 0` sentinel, and its status text names the gate and its state. It must not say the queue is complete. `result.empty_queue` is set only when there is no current phase.

Agent failures, budget breaches, and red suites inside a task cycle keep today's behavior. They are not "stuck" and never trigger a replan.

`run --dry-run` lists the planned cycles up to the first gate that is not `passed` and names that gate. It runs no gate command and no agent.

`RunStateTracker` records `gate` and `replan` as phases so `cyclopsctl status` shows a run that died in either.

## Gate evaluation

A gate is evaluated when its phase is settled and its state is `pending`. A gate that reached `passed` or `failed` is not evaluated again until an operator reopens it. Steps, in order:

1. **Protected files.** At the start of every cycle and at evaluation, cyclopsctl hashes each `protected` path of every gate in the tag that exists and has no recorded hash yet, and stores the hash. At evaluation, a protected file of this gate that is missing or whose hash differs from the recorded one sets the gate to `waiting` (`waitingFor: protected`) with the reason `protected file changed: <path>`. The mechanical command is not run.
2. **Mechanical command.** If `mechanical` is set, cyclopsctl runs it the way `run_verification_command` runs the suite: low priority, inside the memory cap, hidden console, output to the gate log. The environment adds `CYCLOPSCTL_GATE_ID`, `CYCLOPSCTL_PHASE`, and `CYCLOPSCTL_SKIPPED_TASK_IDS` (comma-separated, may be empty).
   - Exit 0: the mechanical check passed.
   - Any other exit code: the gate is `failed`. Apply the brake below and stop the run.
   - Timeout, or the command could not be started: this is an error, not a verdict. The gate stays `pending`, nothing is deferred, and the run exits with the general error code.
3. **Skipped tasks without a check.** If the phase has skipped tasks and the gate has no `mechanical` command, set the gate to `waiting` (`waitingFor: decision`) with the reason `phase settled with skipped tasks <ids>; no mechanical check`. Only an operator can pass a gate over skipped tasks that no command judged.
4. **Human gate.** If `human` is true and no decision is recorded, set the gate to `waiting` (`waitingFor: decision`) and stop the run.
5. Otherwise the gate is `passed`.

**The brake.** When a gate becomes `failed`, cyclopsctl sets every `pending` task in later phases to `deferred` and records those ids in `deferredTaskIds`. It never sets a task to `cancelled`. No replan runs for a failed gate, in this run or any later one.

**Gate replan.** When a gate becomes `passed`, has `replan` true, and a later phase exists, its `replan` state becomes `pending`. The gate is not cleared, so the next phase is not open, until that is `applied`, `unchanged`, or `rejected`. A run that finds a `passed` gate whose replan is still `pending` runs the replan before it selects from the next phase. This makes the replan run exactly once even across a crash.

## Operator commands

`cyclopsctl phases status [--tag T] [--json]` prints the phases in order with task counts by status, each gate's state and reason, skipped task ids, stuck-replan counts, and any validation errors in `phases.json`. It also lists every dependency that points from a task to a task in a later phase, because such a task can never run.

`cyclopsctl phases decide --id G0 --decision continue|stop [--note TEXT]` is the only way to record a human decision. It is accepted only when the gate is `waiting`.

- `continue` sets the gate to `passed`. If the gate has `replan` true, the next run does the replan before it selects from the next phase. `continue` is refused when the gate is `waitingFor: protected`, because the mechanical command never ran. The message points at `phases reopen`.
- `stop` sets the gate to `failed` and applies the brake.
- The note is passed to the gate replan agent and to nothing else. It never appears in an implementation or update prompt.

`cyclopsctl phases reopen --id G0` is accepted when the gate is `failed` or `waiting`. It sets the gate to `pending`, sets the tasks in `deferredTaskIds` that are still `deferred` back to `pending`, clears the decision, and records fresh hashes for the protected files. This is how an operator recovers from a broken check script or accepts a changed protected file. The next run evaluates the gate again.

A resume is an ordinary `cyclopsctl run`.

All three take `--project-root` like the other subcommands.

## Replanning

A replan is one run of a dedicated agent. It is not the implementation agent and not the update agent, and it gets a fresh agent each time. It targets exactly one phase:

- **Gate replan**: after a gate passes. The target is the next phase in order.
- **Stuck replan**: when the run is stuck. The target is the earliest open phase that has a `pending` task.

The agent returns a patch as its reply. Cyclopsctl validates and applies it. The agent does not edit the queue.

**What the agent is given.**

- Gate replan: the gate id, the verdict, the tail of the gate log, the operator note if any, the `evidence` paths, the id, title and status of every task in the finished phase, the full records of the target phase's tasks, and the id, title and phase of tasks in later phases.
- Stuck replan: the lookup reason from `tasks next` (which task waits on which dependency, and that dependency's status), the full records of the target phase's tasks that are not `done`, the id, title and status of its other tasks, and the id, title and phase of tasks in later phases.
- Both: the rules in "What a patch may do", and an instruction to read project files but change none.

**Patch format.**

```json
{
  "summary": "one line",
  "ops": [
    { "op": "edit", "id": "54", "set": { "dependencies": ["45"] }, "reason": "..." },
    { "op": "add", "ref": "new-1", "task": { "title": "...", "description": "...", "details": "...", "testStrategy": "...", "priority": "medium", "dependencies": ["53"], "complexity": 5 }, "reason": "..." },
    { "op": "defer", "id": "60", "reason": "..." }
  ]
}
```

An empty `ops` list is legal and means no change. The reply is read with the joined-reply helper from the Parsing section, so a long patch that arrives in two parts is not lost.

**What a patch may do.**

- `edit`: change `title`, `description`, `details`, `testStrategy`, `priority`, and `dependencies` of a `pending` task in the target phase.
- `add`: add a task to the target phase. Cyclopsctl assigns the id (current maximum plus one, in op order), sets `status` to `pending`, and sets `phase` to the target phase. `ref` lets other ops in the same patch depend on the new task. An optional `complexity` from 1 to 10 is stored on the task and written to the tag's complexity report so routing treats the task like a parsed one. Without it the existing missing-score fallback applies.
- `defer`: set a `pending` task in the target phase or a later phase to `deferred`.

**What cyclopsctl rejects.** The whole patch is rejected, and the queue is left unchanged, if any op:

- touches a task that is not `pending`. `done`, `cancelled`, `in-progress`, `deferred`, `blocked`, and `review` tasks are read-only to a replan. A finished task, including one that finished with a red suite, cannot be rewritten.
- changes a status in any way other than `pending` to `deferred`. A replan cannot mark anything `done` or `cancelled`, and cannot bring a deferred task back.
- edits or adds outside the target phase, or sets, removes, or changes a `phase`.
- names a dependency that does not exist, depends on itself, creates a cycle, or points at a task in a later phase.
- is not one of the three op kinds, or lacks a `reason`.

A patch is also rejected when it adds more tasks than `max_new_tasks`, or when `tasks.json`, the tag state, `phases.json`, or `phase-state.json` differ from the snapshot cyclopsctl took before the agent ran. In that last case cyclopsctl restores the files from the snapshot first.

Applying a valid patch is one atomic save under the task-store lock.

**When a patch is rejected.** Cyclopsctl sends the agent the validation error once and asks for a corrected patch, the same way parsing does a repair retry. If the second patch is rejected too:

- Gate replan: record `rejected`, log a warning, and continue into the next phase with the queue unchanged. This is the same outcome as `replan: false`.
- Stuck replan: count it against the cap.

**Stuck replan cap.** `stuckReplans` for a phase goes up by one for each stuck replan, whatever its outcome. It resets to zero when a task in that phase becomes `done`. When it reaches `max_stuck_replans` and the run is stuck again, the run stops as stuck. The counter is persisted, so restarting the run does not reset it.

**What code cannot enforce.** A replan can still add a new task that repeats an earlier check with different thresholds or data. The prompt forbids it: when a phase cannot proceed without re-running a check whose result is already recorded, the agent must defer the affected tasks and say so in `reason`. Three things limit the damage: finished tasks are read-only, a failed gate is final until an operator reopens it, and every patch is in `replan.jsonl` with its reasons. Each applied patch also records a runtime fact (`memory.record_runtime_fact`) that names the changed task ids.

The replan agent uses the model from `[phases] replan_model`, and the implementation phase's `[budget]` limits. An interrupt during a replan cancels the agent, applies nothing, and does not count against the cap.

## Keeping agents out of gate state

Agents run in the project root with shell access, so "only the operator decides" has to be enforced.

- Cyclopsctl sets `CYCLOPSCTL_AGENT_SESSION=1` in the environment the SDK bridge is started with, next to the resource caps. `phases decide` and `phases reopen` refuse to run when it is set, and say why.
- At the start of each cycle cyclopsctl snapshots `phases.json` and `phase-state.json`. After the implementation phase and after the update phase it compares them. If either file changed, cyclopsctl restores the snapshot and logs a warning that names the cycle and task. This mirrors the existing handover restore. It cannot tell an agent's edit from an operator's, which is why `phases.json` is edited between runs.

## Stops and exit codes

Every stop prints one line to stderr that names the gate or phase, the state, the reason, and the command that moves it on. `cyclopsctl launch` returns the run's code unchanged.

| Stop | Exit code | State left behind |
|---|---|---|
| Queue complete, or cycles used up | 0 | As today |
| Gate `waiting` (human gate, skipped tasks without a check, or a protected file changed) | 3 | Nothing deferred. `phases decide` or `phases reopen` moves it on. |
| Gate `failed` | 4 | Later phases deferred. `phases reopen` is the only way back. |
| Stuck (stuck replans off, or the cap reached) | 5 | Queue as the last applied patch left it |
| Gate command timed out or could not start | 2 | Gate still `pending` |
| Interrupt | 130 | Gate still `pending`, no patch applied |

Codes 3, 4, and 5 are new. They are non-zero on purpose: a wrapper that treats exit 0 as "this queue is finished" must not see a waiting gate as finished.

## Parsing

All changes are in `src/cyclopsctl/tasks/parse_prd.py`, `src/cyclopsctl/templates/parse-prd-prompt.md`, and the shared reply helper.

**Keep `phase`.** `_normalize_task_record` currently drops unknown fields. Preserve `phase` when it is a non-empty string. Absence stays legal.

**Emit phases.** The parse prompt tells the model: when the PRD defines ordered phases with a check or decision between them, return a top-level `phases` array of names in order and set `phase` on each task; give no `phase` to tasks the PRD says run regardless of gates; never turn a gate or a human decision into a task. A PRD with no phases produces neither field.

**Validate.** When `phases` is present: every task `phase` must be in the list, and no task may depend on a task in a later phase. A violation is a validation error and goes through the existing repair retry.

**Write default gates.** When a parse returns `phases` and the tag has no entry in `phases.json`, cyclopsctl writes one: the phases in order, and after every phase except the last a gate with id `G0`, `G1`, … and default fields. That is a checkpoint with a replan and no check. The operator adds `mechanical`, `human`, `evidence`, and `protected` by editing the file, and checks the edit with `phases status`. On `--append` to a tag that already has phases, the existing list is kept and a returned `phases` array is ignored with a warning.

**Fix the split-reply bug.** A valid 115-task parse was lost to this. `_call_parse_agent_once` keeps only `result.result`, which is the last assistant text of the run. A long reply arrives as two texts: the first ends mid-string and the second continues it. `extract_json_text` then calls `raw_decode` on the first `[` or `{` in that second text. The first `[` was a dependency array, `["99","66"]`, so validation failed with "task at index 0 must be a JSON object". The repair prompt was given only that second text, and the repair reply split the same way.

- Add one helper that returns every assistant text of a run joined in order. If the run exposes no usable stream, it returns `result.result`. Callers that inject `send_fn` and `wait_fn` with only a final result keep working.
- Use it in `parse_prd.py`, in `analyze.py` (which has the same `result.result` line and the same extractor), and for replan patches.
- In `extract_json_text`, prefer a JSON object that contains a `tasks` array over the first bracket in the text. Do not accept a bare array of strings as a task list.
- The repair prompt includes the joined reply, not the last fragment.

## Configuration

A `[phases]` table in `cyclopsctl.toml`, documented in `cyclopsctl.toml.example`:

| Key | Default | Meaning |
|---|---|---|
| `replan_on_stuck` | `true` | Run a stuck replan instead of stopping when the run is stuck |
| `max_stuck_replans` | `3` | Stuck replans per phase without a task in it becoming `done` |
| `max_new_tasks` | `10` | Most tasks one patch may add |
| `replan_model` | `"auto"` | Resolved through `tasks/models.py` the way the parse model is |

The table has no effect on a tag without phases.

## Tests

Use the existing pytest style in `tests/`, with injected agents and fake gate commands. Cover at least:

Selection

- A phase-0 task and a phase-1 task are both `pending`, the phase-1 task's dependencies are `done`, and `G0` is `pending`. `tasks next` returns the phase-0 task.
- Every phase-0 task is `done` and `G0` is `waiting` or `failed`. `tasks next` returns no phase-1 task, and the reason names `G0` and its state.
- `G0` is `passed` and its replan is settled. `tasks next` returns the phase-1 task.
- Handover-mode selection with a handover that points at a phase-1 task while `G0` is `pending` does not select it. `--task-id` on that task fails with an error naming `G0`.
- A task with no `phase` is selected while a gate is `waiting`.
- A tag with no `phases.json` entry selects exactly as before.

Gates

- A mechanical command that exits 0 on a gate with `human: false` passes, and the same run function selects a phase-1 task next.
- A mechanical command that exits 2 sets the gate to `failed`, defers the later phases' `pending` tasks, cancels none, records their ids, starts no replan agent, and the run exits 4. A second run exits 4 without running a cycle or the command.
- A mechanical command that times out leaves the gate `pending`, defers nothing, and exits 2.
- A human gate with a passing command exits 3 in `waiting` and does not select the next phase even with cycles left.
- A settled phase with a `deferred` task and no mechanical command goes to `waiting`. The same phase with a passing mechanical command passes, and the command received the deferred id in `CYCLOPSCTL_SKIPPED_TASK_IDS`.
- A protected file changed after its hash was recorded sends the gate to `waiting` without running the command. `phases decide --decision continue` is refused in that state. `phases reopen` records the new hash, and the next run runs the command.
- A run that ends at a `waiting` or `failed` gate does not set `empty_queue`, and the handover it leaves does not say the queue is complete.

Operator commands

- `phases decide --decision stop` defers the later phases. `continue` makes the next phase eligible. The note does not appear in the rendered implementation prompt and does appear in the replan prompt.
- `phases decide` on a gate that is not `waiting` is refused. `phases decide` and `phases reopen` are refused when `CYCLOPSCTL_AGENT_SESSION=1`.
- `phases reopen` on a failed gate restores exactly the recorded ids that are still `deferred`, and leaves a task the operator deferred before the gate ran as `deferred`.
- A change an agent makes to `phase-state.json` during a cycle is restored.

Replanning

- A valid gate patch that edits a dependency, adds a task, and defers a task is applied in one save. The new task has the next id, `pending`, and the target phase.
- A patch that edits a `done` task, cancels a task, brings back a deferred task, edits an earlier phase, changes a `phase`, adds a dependency on a later phase, or creates a cycle is rejected and `tasks.json` is byte-identical afterwards.
- A replan agent that writes `tasks.json` itself has its write reverted and its patch rejected.
- A gate replan rejected twice records `rejected` and the run continues into the next phase.
- A gate that passed with its replan still `pending` runs the replan at the start of the next run, once.
- Stuck: a phase-1 task depends on a `deferred` task. The stuck replan removes the dependency, and the same run then runs that task.
- Stuck cap: a replan agent that returns an empty patch three times ends the run with exit 5 and a one-line reason. The counter survives a restart, and resets after a task in the phase becomes `done`.
- Stuck in the last phase, which has no gate, still gets a stuck replan.
- Every replan, applied or not, adds one line to `replan.jsonl`.

Parsing

- `phase` survives `validate_parsed_tasks`. A task whose `phase` is not in `phases`, and a dependency on a later phase, each fail validation.
- A parse that returns `phases` writes default gates. A parse without it writes no `phases.json` entry.
- Two reply parts that join into one valid `{"tasks":[...]}` document, where the second part begins inside a string and contains a dependency array before the next object, persist a task list whose first element is an object. The same fixture through the repair path shows the joined reply in the repair prompt.
- A run that exposes only a final result still parses.

## Acceptance scenarios

Use a fixture shaped like the Math queue. Do not touch the live one. About 41 tasks in `orient`, 36 in `calibrate`, 24 in `discover`, 14 in `close`, with gates `G0`, `G1`, `G2` after the first three phases. Agents and gate commands are fakes.

1. **Unattended.** Every gate has a passing mechanical command, `human: false`, `replan: true`. One `calibrate` task depends on a `deferred` task. The `G0` replan adds one task to `calibrate`. A single `run --cycles 200` from a fresh queue finishes all four phases, uses one stuck replan to remove the bad dependency, runs the added task, and exits 0 with the queue reported complete. No task from a later phase runs before its gate passed.
2. **Negative result.** As above, but the `G1` command exits 1. The run finishes `orient` and `calibrate`, sets `G1` to `failed`, defers every `pending` task in `discover` and `close`, starts no replan, and exits 4. A second run exits 4 immediately. After `phases reopen --id G1` and a passing command, a third run continues into `discover`.
3. **Human gate.** `G0` has `human: true` and a passing command. `run --cycles 115` completes only `orient` and exits 3. After `phases decide --id G0 --decision continue`, a second run enters `calibrate` and does not select a `discover` task until `G1` passes.
4. **Stuck with no way out.** The stuck replan agent returns an empty patch every time. The run stops after three replans with exit 5 and a reason that names the phase and the blocked task.

## Documentation

Update in the same phase: a new `docs/tasks/phase-gates.md` with its line in `docs/index.md`; `docs/tasks/task-selection.md`, `docs/tasks/tasks-cli.md`, `docs/tasks/empty-queue-completion.md`, `docs/tasks/parse-prd.md`, `docs/runtime/cycle-orchestration.md`, and `docs/setup/cli-configuration.md` (`[phases]`, exit codes 3 to 5); the README command table; and both copies of the operator skill (`src/cyclopsctl/templates/skills/cyclopsctl/SKILL.md`, `.cursor/skills/cyclopsctl/SKILL.md`). The README and TOML-example content tests keep passing.
