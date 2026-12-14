# PRD: Iteration mode

## Overview

Add a scored loop to cyclopsctl. The loop runs a command, reads a number, and may add the next tasks from that number. It stays off unless the operator says yes.

The question is asked the same way phase gates and cloud checks are asked: a local read of the PRD, then one yes-or-no question, default no. `--yes` does not answer it. The parse agent does not ask.

This document is a **phase PRD**. It does not replace `docs/archive/prd.md`. It does not depend on `docs/prd-parallel.md` or `docs/archive/prd-audit.md`. Implement it with `cyclopsctl launch --prd docs/prd-iteration.md` on a new tag.

The desk gains no new screen. The question shows up only where the phase and cloud questions already show up.

## Problem

What the code does today:

- `prd_capabilities.py` scans a PRD for a phase list and for a check a local checkout cannot do. The answer is stored per tag in `.cyclopsctl/tasks/capability-choices.json`. A plain PRD is not asked anything. `--yes` does not answer either question.
- Parse writes a fixed queue. `phases/replan_gate.py` can add tasks once, after a gate, capped by `[phases] max_new_tasks`. The trigger is "the phase is finished" or "the phase is stuck". The signal is the queue and the repo. A mechanical gate is exit 0 or not.
- `_run_orchestrator_verification` treats a command as pass or fail. A higher number on a later run is invisible. A green suite ends the task.
- A cloud task is one remote attempt and a report. It does not keep a winning result across later attempts.
- Nothing in `loop.py` runs a project command, stores its number, and appends tasks from that number.

## Goals

- A PRD that matches the scan asks once. The loop is created only on an explicit yes (`y` / `yes`, or `--iterate`).
- A PRD that does not match the scan does not ask, and the queue is what it is today.
- With the loop on, parse writes scaffold tasks and one objective. It does not write the later attempts.
- After the scaffold is done, cyclopsctl runs the measure command, stores the number, and a planner agent may append the next attempt. The implementation agent does not touch the queue.
- A strictly better number moves `refs/cyclopsctl/best/<tag>`. `HEAD` does not follow it. Any other measurement leaves that ref where it is.
- From the first measurement on, a result that did not win restores project files to the winning tree when that tree exists. Ctrl+C does not restore.
- A failed measurement counts toward the attempt cap and the failure cap. It does not count toward the plateau.
- The loop stops on its own: attempt cap, failure cap, a target the new best has met, a run of scores that did not improve, a deadline, two planner replies that added nothing, or `cyclopsctl iterate stop`.
- Scaffold tasks keep today's implement, verification, update, and branch-commit cycle. Attempt tasks skip verification, the update phase, and the branch commit.

## Non-goals

- More than one objective on a tag.
- A planner that edits or defers tasks already in the queue.
- Attempt tasks with `executor: "cloud"`, or a measure or check command that runs on a cloud agent.
- Using a phase gate as the loop. Gates stay brakes. An objective can sit in a tag that also has gates; it does not start while any scaffold task is unfinished.
- Parallel attempts, worktrees, or picking a winner among concurrent agents.
- Deploying a service, opening a public URL, or packaging a contest entry.
- A client for any particular contest, API, or dataset.
- Moving `HEAD`. Project files are restored only as specified in The kept tree.
- A desk panel for the number. `cyclopsctl iterate status` is the view.
- A new `run` exit code. A finished loop is exit 0. Ctrl+C is still 130.
- Restricting the planner's SDK tool list. The patch apply is the guarantee, as it is for gate replan.
- A branch commit for a task that has an `attempt` field. The only commit this loop creates is the winning ref. Commit-per-task from `docs/prd-parallel.md` does not apply to a task that has `attempt`. Scaffold tasks are unchanged.
- Flake retry or path lists. Those belong to `docs/prd-parallel.md`.
- Changing model routing bands. Attempt implementation uses the task's complexity score. The planner uses `[iteration] model`.

## Terms

- **Scaffold task:** a task written at parse time. It has no `attempt` field. It builds the program the measure command runs.
- **Objective:** the one loop record for a tag. It names the measure command, whether a higher number is better, and the stop rules. It may name a check command and a target.
- **Measurement:** one run of the measure command, stored whether or not it succeeded. When the objective has a check, that command runs first and can fail the measurement before the score is read.
- **Attempt:** the integer on tasks the planner adds for one round. Every task from one planner reply shares it. The measure command runs once after that whole round, not after each of those tasks.
- **Winning tree:** a commit on `refs/cyclopsctl/best/<tag>`. The current branch does not move.
- **Barren plan:** a planner reply that adds no task, or a reply that is still invalid after its one repair.

## Config

Add this block to `cyclopsctl.toml.example`, commented, and parse it in `src/cyclopsctl/config.py` the same way `[verification]` is parsed. Unknown keys and wrong types fail config load.

```toml
[iteration]
# Measurements before the loop stops. The PRD may set a higher number on the objective.
max_attempts = 3
# Measurements in a row with no strict improvement before the loop stops.
plateau = 2
# Failed measurements in a row before the loop stops.
max_failures = 2
# Tasks one planner reply may add.
max_new_tasks = 3
# Wall clock for one check command, one measure command, and the planner agent.
measure_timeout_seconds = 600
plan_timeout_seconds = 900
# auto uses resolve_replan_model (the Composer preset parse-prd uses).
model = "auto"
```

`CyclopsctlConfig` carries an `IterationConfig` with those fields and those defaults. `max_attempts`, `plateau`, `max_failures`, and `max_new_tasks` are integers of at least 1. The two timeouts are integers of at least 1. `model` is a non-empty string.

`max_attempts`, `plateau`, and `max_failures` are copied onto the objective at parse time. Later edits to the toml do not change an objective that already exists. `max_new_tasks`, both timeouts, and `model` are read from config each time the loop plans or measures. A check command uses `measure_timeout_seconds` as its own deadline.

## Asking before parse

`scan_prd_text` gains a third signal, `iteration`, using the same fence stripping as phases and cloud. A match is one line outside a fence. These patterns are the whole match list:

```text
(?im)^[ \t]{0,3}#{1,3}[ \t]+(?:Iteration|Score loop)[ \t]*$
(?i)\bleaderboard\b
(?i)\bbest score\b
(?i)\bscore loop\b
(?i)until the (?:score|metric)\b
(?i)\b(?:maximize|maximise|minimize|minimise) the (?:score|metric)\b
```

Evidence is the first matching line, clipped to 120 characters the way phase evidence already is. The word "score" on its own does not match. "The tests must pass" does not match.

`CapabilityChoice` gains `allow_iteration: bool`. The file version stays `1`. On load, a missing `allowIteration` is false, so files written before this phase still load. Save always writes the key. A non-boolean value is still a `PrdCapabilityError`.

`resolve_prd_capabilities` takes `allow_iteration: bool | None = None`. Flags, in their own mutually exclusive group, on `init`, `bootstrap`, and `launch`:

| Flag | Meaning |
|---|---|
| `--iterate` | Yes. Parse must write an objective. |
| `--no-iterate` | No. Parse must not write an objective. |
| (omitted) | Ask only when the scan matched and no stored answer applies. |

`--yes` does not set this flag. A non-TTY parse that matched, with no flag and no stored answer, raises `PrdCapabilityError` and names `--iterate` and `--no-iterate`. The question, default no:

```text
This PRD describes a scored loop (<evidence>). After the scaffold tasks, measure a command and add further tasks from the number? [y/N]:
```

Empty input, EOF, and anything other than `y` or `yes` are no. EOF raises `PrdCapabilityError` with `PRD capability choice cancelled.`

The stderr line grows a third clause, in this order:

```text
PRD capabilities: phases off, cloud marking off, iteration off.
```

`iteration on` when the answer was yes. The cloud clause keeps its existing `, execution on` suffix. Update `tests/test_prd_capabilities.py`, which asserts the old two-clause line.

A stored choice whose PRD hash still matches is reused when the flag is omitted, including a stored no. Desk row setup uses this same function and gains no second prompt.

`--iterate` on a PRD the scan did not match still requires an objective. `--no-iterate` on a PRD the scan did match parses as a normal queue.

## What parse writes

`templates/parse-prd-prompt.md` gains a `{{iteration_rules}}` placeholder, empty when the answer is no. When the answer is yes, the placeholder is the text in `templates/iteration-parse-rules.md`. That text tells the model:

- Return an `objective` object beside `tasks`.
- Copy `measure` from a command the PRD states. Do not invent one.
- Copy `check` from a command the PRD states. Do not invent one. Omit `check` when the PRD states none.
- Set `direction` to `max` when a higher number is better and `min` when a lower number is better. Do not guess when the PRD says neither.
- Copy `target` only when the PRD states a finite number. Do not invent one. Omit `target` otherwise.
- Copy `maxAttempts`, `plateau`, `maxFailures`, and `deadline` only when the PRD states them. Otherwise omit those keys.
- Write the scaffold that makes `measure` runnable, and `check` runnable when `check` is set. Do not write tasks whose job is to try again, improve the number, or re-run the measure command.
- Do not set `attempt`, `executor`, or any other cloud field on those tasks.

The reply shape when iteration is on:

```json
{
  "tasks": [],
  "objective": {
    "measure": "python score.py",
    "check": "python -m pytest",
    "direction": "max",
    "target": 0.95,
    "maxAttempts": 8,
    "plateau": 2,
    "maxFailures": 2,
    "deadline": "2027-02-10T23:00:00+01:00"
  }
}
```

`check`, `target`, `maxAttempts`, `plateau`, `maxFailures`, and `deadline` may be omitted. `deadline` may be JSON `null`. `null` is invalid for `check` and `target`.

Validation, then the existing one-shot repair retry. A second invalid reply raises `ParsePrdError` and writes nothing.

| Condition | Result |
|---|---|
| Iteration off and the reply contains `objective` | Invalid |
| Iteration on and `objective` is missing or not an object | Invalid |
| `measure` missing, blank, longer than 400 characters, or contains a newline | Invalid |
| `check` present and not a string, blank, longer than 400 characters, or contains a newline | Invalid |
| `direction` not `max` or `min` | Invalid |
| `target` present and not a finite number | Invalid |
| `maxAttempts`, `plateau`, or `maxFailures` present and not an integer >= 1 | Invalid |
| `deadline` present, not null, and not an ISO-8601 instant with a timezone | Invalid |
| Any other key on `objective` | Invalid |
| Iteration on and `tasks` is empty | Invalid |
| A task carries `attempt` | Invalid |

Omitted `maxAttempts`, `plateau`, and `maxFailures` become the config defaults at save time. Omitted `check` and `target` stay absent. A boolean, a string, `null`, or a non-finite number is an invalid `target`. A naive datetime is invalid. `Z` is valid.

Persist the tasks and the objective under the same `task_store_lock`. A failure after the model returns writes neither. Append mode, when this tag already has an objective and the answer is yes, fails before the model call: `Tag <tag> already has an iteration objective. Use a new tag, or --replace.` Replace mode overwrites the tag's objective when the answer is yes, and deletes the tag's objective when the answer is no.

`tasks.json` does not gain a copy of the objective.

## Objective file

`.cyclopsctl/tasks/objectives.json`, written with `write_atomic`. Version `1`. One object per tag.

```json
{
  "version": 1,
  "tags": {
    "master": {
      "measure": "python score.py",
      "direction": "max",
      "maxAttempts": 3,
      "plateau": 2,
      "maxFailures": 2,
      "deadline": null,
      "status": "pending",
      "reason": null,
      "barrenPlans": 0,
      "measurements": [],
      "best": null
    }
  }
}
```

`status` is `pending`, `running`, `done`, or `stopped`. `reason` stays null until a terminal status, then one of `attempts`, `failures`, `target`, `plateau`, `deadline`, `planner`, `operator`.

`check` and `target` are stored only when parse copied them. Absent means there is no check, or no target. `maxFailures` is always stored.

A measurement record:

```json
{
  "n": 0,
  "ok": true,
  "score": 0.81,
  "parts": { "checks": 4 },
  "log": "scores/last.txt",
  "at": "2026-11-30T12:00:00+00:00",
  "tree": null
}
```

`n` starts at 0 and follows the array. `parts` is an object of at most 20 string keys to numbers or strings. `log` is a project-relative path or null. `tree` is a commit sha when this measurement moved the winning ref, otherwise null. A failed measurement has `ok: false`, no `score`, and an `error` string. A check failure uses the error string `check failed`. `best` is null or `{ "n", "score", "tree", "at" }`.

Load rejects a bad version, a second objective shape, a non-numeric `score`, or a missing or invalid `maxFailures`. `maxFailures` is an integer of at least 1. A present `check` is a non-empty string of at most 400 characters with no newline. A present `target` is a finite number. Missing `check` and `target` are valid. Missing file means the tag has no objective.

`tasks show` prints `attempt: <n>` when the field is present. `tasks list` gains no column. The store accepts `attempt` as an optional integer >= 1. A boolean, a string, zero, or a float is a `TaskStoreValidationError`. Parse and the planner are the only writers. A hand-edited value still has to validate.

## When the loop runs

`advance_iteration` in `src/cyclopsctl/iteration.py` is the only place that measures, plans, or promotes an attempt task.

Call it from `run_cycles` in two places:

1. After a successful attempt implementation, before the handover is written.
2. When the selector found nothing runnable, and only after phase-hold and cloud-hold checks have declined to stop the run. Exit 3, 4, 5, and 6 do not measure.

Rules, in order:

1. No objective, or status `done` or `stopped`: return `idle`.
2. Any task without `attempt` whose status is not `done` and not `cancelled`: return `idle`. Deferred, blocked, review, pending, and in-progress scaffold tasks all wait.
3. An attempt task is `pending` or `in-progress`: return `idle`. The selector runs it.
4. A `deferred` attempt task exists whose dependencies are done. If the deadline is in the past, set `done`, reason `deadline`, restore project files as in The kept tree, and return `finished`. Do not promote and do not measure. Otherwise set the lowest such id to `pending` and return `promoted`.
5. Otherwise run one measurement, including when the deadline passed while the round was running. Apply the stop rules. A stop restores as in The kept tree, returns `finished`, and does not call the planner. When no stop rule fires, capture the diffstat, restore unless this measurement became `best`, then call the planner. A planner stop (`planner`) restores as in The kept tree and returns `finished`. A patch that promotes a task returns `promoted`. A barren reply that leaves `barrenPlans` below 2 returns `idle`. The caller must not invoke `advance_iteration` again in that run until an attempt implementation has finished. The next run may measure again.

`promoted` writes the handover for that task and the run continues. The promotion does not consume `--cycles`. `finished` writes a `# Task ID: 0` handover that names the status, the reason, and the winning score, then the run ends exit 0 the way an empty queue already does. `idle` keeps today's empty-queue and blocked-queue behavior.

Attempt tasks are added as `deferred`. `get_next_task` already skips `deferred`. A `deferred` attempt task is not a reason to treat the queue as blocked.

Ctrl+C during a measurement kills the subprocess, writes no measurement, does not restore, and exits 130. Ctrl+C during the planner cancels the agent, applies no patch, does not restore, and exits 130. `barrenPlans` is unchanged on interrupt.

## One measurement

Run `measure` the way `verification.py` runs its command: `shell=True`, cwd at the project root, stdin closed, stdout and stderr together, timeout `measure_timeout_seconds`. The log file is `.cyclopsctl/logs/iteration-measure-<n>.log`. This path does not call `run_verify_fix` and does not use `[verification]`.

When the objective has `check`, run that command first, with the same subprocess rules and its own `measure_timeout_seconds` deadline. Exit 0 lets `measure` run. Any other result records `ok: false` and error `check failed`, and stores the check output in the log file. The score is not read. The ref does not move. `target` is not met. That record then follows the same streak and stop rules as any failed measurement.

The first status change from `pending` to `running` happens when the first measurement starts. A check counts as that start.

Take the score from the captured measure output, not from a file the command might have written. Use the last JSON object that contains a numeric `score`. Booleans and strings do not count. Non-finite numbers do not count. `parts` is kept when it is a small object of numbers or strings; otherwise store `{}`. `log` is kept when it is a relative path with no `..` and no drive letter; otherwise null. Missing file at that path is still stored.

| Outcome | Record |
|---|---|
| Check does not exit 0 | `ok: false`, `error` `check failed`, score unread, ref unchanged |
| Measure exit 0 and a finite `score` | `ok: true` |
| Measure exit non-zero, timeout, or no usable `score` | `ok: false`, `error` set, winning score unchanged |

Exit non-zero is a failure even when a score was printed.

A success is a strict improvement when `best` is null, or when `direction` is `max` and `score > best.score`, or when `direction` is `min` and `score < best.score`. Compare against `best` from before this measurement. An improvement remembers the previous `best.tree`, then updates `best` and the winning ref, as in The kept tree. An equal score or a worse score leaves `best` and the ref where they are.

Neither streak is stored. Compute them from the saved measurements after `best` is updated or left in place. The plateau streak is the number of `ok: true` measurements after `best.n`. When `best` is null, it is the number of `ok: true` measurements. A failed measurement is left out of that count and does not reset it. The failure streak is the number of trailing `ok: false` measurements. Any `ok: true` measurement ends that trail.

After the record is saved, the first matching rule wins:

| Rule | Status | Reason |
|---|---|---|
| `len(measurements) >= maxAttempts` | `done` | `attempts` |
| failure streak >= `maxFailures` | `done` | `failures` |
| this measurement updated `best`, `target` is set, and the new score has met `target` | `done` | `target` |
| plateau streak >= `plateau` | `done` | `plateau` |
| `deadline` is set and now is past it | `done` | `deadline` |

`target` is met when `direction` is `max` and `best.score >= target`, or `direction` is `min` and `best.score <= target`. A worse later score does not stop the loop when it is still past `target`. The attempt cap wins when it fires on the same measurement as another rule.

A stop does not call the planner. Restore project files as in The kept tree. The winning score of the measurement that hit the cap is kept.

Example. `maxAttempts` 3, `plateau` 2, `direction` max. Scores 1.0, then 0.5, then 0.5. The third measurement sets the plateau streak to 2 and also reaches the cap. Reason is `attempts`. No planner call.

Example. `maxAttempts` 5, `maxFailures` 2, `direction` max. Score 1.0, then a failed measurement, then another. The plateau streak stays 0. The second failure stops with reason `failures`. No planner call.

On the path that calls the planner, capture a diffstat first, while this attempt is still on disk. Compare the worktree with `best.tree` as it was before this measurement. When that tree is null, compare with `HEAD`. Capture a diffstat, not a full diff. Cap it at 100 lines. Use the same path denylist as the winning commit. When git is unavailable, the diffstat is empty and one warning is logged. Cyclopsctl computes this diffstat and the score series defined in The planner.

Then restore project files as in The kept tree, unless this measurement became `best`. Then call the planner.

## The kept tree

On a strict improvement, and only then, update `refs/cyclopsctl/best/<tag>`.

If `git rev-parse --is-inside-work-tree` fails and `git` can be run, run `git init` in the project root and continue the snapshot. `HEAD` stays unborn; the best ref holds the commit. If `git` cannot be run or `git init` fails, log one warning and store `tree: null`. The number is still kept, and a missing tree does not discard the measurement. If the tag contains `/` or `..`, skip the ref the same way.

When git works:

- Use a temporary `GIT_INDEX_FILE`. Do not read or write the operator's index.
- Start that index from `HEAD` when `HEAD` exists.
- Apply `git status --porcelain -uall` into that index, both the staged half and the unstaged half of each line, so the private index matches the worktree. Skip a path whose first component is `.cyclopsctl`, and skip a path `_is_secret_path` in `cloud_executor.py` would skip (`.env`, `.env.*` other than `.env.example`, and the existing secret filenames).
- `git write-tree`, then `git commit-tree`. Parent is `HEAD` when it exists. Message:

```text
iteration <tag> measurement <n>: <score>

Cyclopsctl-Iteration: <tag>
```

- `git update-ref refs/cyclopsctl/best/<tag> <commit>`.
- Do not move `HEAD`. This step does not change the worktree.

A git failure logs one warning, leaves any previous ref in place, and stores `tree: null`. The measurement itself stays `ok`.

`cyclopsctl iterate status` prints the ref and the sha.

Restoring project files is separate from the commit above. A measurement that did not become `best` must not remain the code the next attempt edits. Restore in these cases:

- Before the planner runs, when this measurement did not become `best`.
- When a stop rule fires on a measurement that did not become `best`.
- When step 4 stops for `deadline` and does not measure.
- When a planner stop follows a measurement that did not become `best`.
- When `iterate stop` sets `stopped` and `best.tree` is set.

Do not move `HEAD`. Do not touch the operator's index. Skip the restore when this measurement became `best`. The worktree is already the winner.

Skip the restore when `best.tree` is null or git is unavailable. If the restore itself fails, log one warning and leave the files as they are. Ctrl+C does not restore. A refused `stop`, and an already terminal `stop`, do not restore.

When the restore runs:

- Write project files so they match `best.tree`, including a file the attempt deleted.
- Remove a file the attempt added when a name-status diff or porcelain against the winning tree shows it, the winning tree does not contain it, and the path is not on the denylist.
- Do not walk the worktree. Gitignored files stay.
- Leave `.cyclopsctl/` and secret paths untouched, and do not delete them. The denylist is the one the winning commit uses.

The loop owns the worktree from the first measurement onward. A lost attempt, including a tie, is discarded on purpose.

## The planner

`src/cyclopsctl/iteration_plan.py` and `templates/iterate-prompt.md`.

The agent is local, cwd at the project root, model from `resolve_replan_model([iteration] model)`, timeout `plan_timeout_seconds`. The prompt says it is not the implementation agent, must not edit files, and must reply with one JSON object. Inputs, and nothing else from the queue: the objective fields, `best`, the latest measurement, the score series, the pre-restore diffstat, the last 200 lines of `.cyclopsctl/logs/iteration-measure-<n>.log`, and the id, title, status, and `attempt` of every task.

Cyclopsctl computes the score series and the diffstat. The series is one entry per stored measurement, including the one just saved: `n`, `ok`, and `score` or `error`. The diffstat is the one captured in One measurement, capped at 100 lines. The planner must not edit files.

The model may only return `add` ops, at most `max_new_tasks`:

```json
{
  "summary": "one line",
  "ops": [
    {
      "op": "add",
      "ref": "new-1",
      "reason": "why this change follows from the measurement",
      "task": {
        "title": "...",
        "description": "...",
        "details": "...",
        "testStrategy": "...",
        "priority": "medium",
        "dependencies": [],
        "complexity": 5
      }
    }
  ]
}
```

Python sets `attempt` on every added task to one more than the highest `attempt` already in the queue, or `1` when none exist. Python sets `status` to `deferred`. A dependency may name a `ref` in this patch only. A cycle among those refs rejects the patch. Any other dependency, a cloud field, a `phase`, an `attempt` the model tried to set, an `edit`, or a `defer` rejects the whole patch.

`complexity` is optional, integer 1–10, and is merged into the complexity report the way a replan `add` merges it. Omit it and the task has no score. Routing's missing-score fallback applies.

Before the agent starts, snapshot `tasks.json` and `objectives.json` the way `capture_replan_snapshot` snapshots the phase files. If either file changes under the agent, restore both and reject the patch.

Invalid JSON or a rejected patch gets one repair retry on the same agent, with the error text in the follow-up. A valid retry clears `barrenPlans` and applies. A second rejection adds one to `barrenPlans`. An empty `ops` list is valid and adds one to `barrenPlans` with no retry. Timeout and agent error add one to `barrenPlans` with no retry.

When `barrenPlans` reaches 2, set status `stopped` and reason `planner`. Restore project files as in The kept tree. Write a runtime fact. Do not start a measurement. The run then takes the `finished` path and exits 0. Stderr names the reason.

A valid patch applies in one locked save. New ids are the current maximum plus one, in op order. `barrenPlans` returns to 0. The lowest new task whose dependencies are done is promoted to `pending`.

Append one line to `.cyclopsctl/logs/iteration.jsonl` for every measurement and every plan: tag, kind (`measure` or `plan`), outcome, score when present, and the rejection reason when present.

## Attempt cycles

When the selected task has `attempt`, `loop.py` does not call `_run_orchestrator_verification` and does not send the update prompt. It also skips the commit baseline, both path-breach checks, and `_commit_verified_local_task`. A skipped verification is not permission to commit. The only commit this loop creates is the winning ref. Commit-per-task from `docs/prd-parallel.md` does not apply to a task that has `attempt`. Scaffold tasks are unchanged.

The implementation prompt is the handover cyclopsctl already composes for that task, plus a section:

```markdown
## Iteration

Measure command: `python score.py`
Check command: `python -m pytest`
Direction: higher is better
Attempt: 1
Winning score: 0.81
Latest measurement: { ... }

The worktree matches the winning tree at the start of this attempt when a winning tree exists.
Cyclopsctl runs the measure command after this task and marks the task done.
Do not commit. Do not edit `.cyclopsctl/`. Do not run `cyclopsctl tasks set-status`.
```

`higher is better` when `direction` is `max`, otherwise `lower is better`. Omit the check line when the objective has no `check`. The latest measurement is the stored JSON. The agent may run the measure command itself. The run that counts is the one `advance_iteration` performs after the whole attempt round.

On implementation success, cyclopsctl marks the task `done`, records a runtime fact `iteration attempt <n> task <id>`, and calls `advance_iteration`. The handover written afterwards is the next promoted task, or the Task ID 0 finish handover. Handover verification still requires that write to change the file.

On implementation failure, keep today's `AgentRunError` path. Do not measure and do not plan.

`--cycles` counts implementations of tasks already in the queue. It does not count the measure or the planner. When the count covers the scaffold and the objective is still open, later attempt implementations continue under the objective caps.

A round with three deferred tasks measures once, after the third implementation, because `advance_iteration` promotes the next deferred sibling at step 4 before it can reach the measurement at step 6.

## Commands

`iterate` is a `_KNOWN_COMMANDS` entry. `cyclopsctl iterate` must not be rewritten to `launch`.

```text
cyclopsctl iterate status [--project-root PATH] [--tag TAG] [--format json|plain]
cyclopsctl iterate stop   [--project-root PATH] [--tag TAG] [--yes]
```

`status` prints the measure command, direction, status, reason, measurements used, `maxAttempts`, the plateau streak, the consecutive-failure streak, the winning score, and the winning ref. `--format json` prints the tag's objective object. No objective: exit 1 and `No iteration objective for tag <tag>.` No API key required.

`stop` sets status `stopped` and reason `operator`, sets every `pending` or `in-progress` attempt task to `deferred`, and restores project files as in The kept tree. Scaffold tasks are left alone. A later run does not promote or measure. A TTY asks `Stop the iteration loop? [y/N]`. `--yes` skips that question. Non-TTY without `--yes` exits 1 and changes nothing. This `--yes` is not the parse-time `--yes`.

`stop` is refused while `CYCLOPSCTL_AGENT_SESSION` is set or `cyclopsctl status` would report `running`, same as `phases decide`. Exit 1, objective unchanged.

An already terminal objective is a no-op, exit 0, one line naming the current status. It does not restore.

## Tests

Pytest only. No live Cursor API, no cloud agent, no desk window. Git tests use a temporary repo. Measure and planner subprocesses are injected.

- `tests/test_prd_capabilities.py` — the new line patterns match; a fenced copy of those lines does not; "the tests must pass" does not. A missing `allowIteration` loads as false. The capability line has three clauses. Non-TTY without a flag names `--iterate`.
- `tests/test_iteration_parse.py` — a yes answer persists tasks and one objective under one failure domain (a crash stub writes neither). An empty measure command repairs once, then writes nothing. Iteration off rejects an `objective` key. Append against an existing objective does not call the model. Replace with `--no-iterate` deletes the objective. Omitted `maxFailures` is stored as the config default. A null `target` repairs once, then writes nothing.
- `tests/test_iteration_measure.py` — exit 0 with a trailing JSON object stores the last `score`; a boolean `score` is a failure; exit 1 does not move `best`; `max` and `min` comparisons; the attempt cap beats the plateau, the failure cap, and `target` when both fire on the same run; a fake clock passes the deadline. A failed measurement does not increment the plateau streak. Two consecutive failed measurements stop with reason `failures`. An `ok: true` measurement resets that streak. A check failure records `ok: false`, error `check failed`, and does not move the ref. Crossing `target` stops with reason `target` after updating `best`. A worse score that is still past `target` does not stop and does not move `best`.
- `tests/test_iteration_tree.py` — a temp repo: an improvement creates `refs/cyclopsctl/best/<tag>` and leaves `HEAD` and the worktree where they were; a worse score restores project files and leaves `HEAD` unmoved; a tie does too; the restore removes an added project file, puts an edited project file back, and leaves `.env` and `.cyclopsctl/` in place; `.env` and `.cyclopsctl/` are absent from the winning tree; a directory with no repository is initialized and the best ref is stored without creating `HEAD`; a missing `git` binary stores a null tree; `iterate stop` with a winning tree restores project files.
- `tests/test_iteration_plan.py` — an `add` promotes one deferred task and sets `attempt`; a cloud field and a dependency on an existing id reject the patch and leave `tasks.json` unchanged; the second barren reply sets reason `planner`; a snapshot change restores both files. The planner prompt contains the score series and the pre-restore diffstat.
- `tests/test_iteration_loop.py` — with fake agents, scaffold tasks run the normal verify and update path; an attempt task does not; an attempt task does not create a branch commit when `commit_per_task` is on; three tasks that share an `attempt` produce one measurement; a stopped objective does not promote; phase-hold and a held cloud task do not measure.
- `tests/test_iteration_cli.py` — `iterate` is not rewritten to `launch`. `stop` on a non-TTY without `--yes` writes nothing. `stop` during a fake running state writes nothing.

## Acceptance

From a checkout of this repo, with `pip install -e .` already done:

```bash
python -m pytest tests/test_prd_capabilities.py tests/test_iteration_parse.py tests/test_iteration_measure.py tests/test_iteration_tree.py tests/test_iteration_plan.py tests/test_iteration_loop.py tests/test_iteration_cli.py
```

`python -m pytest` passes.

Manual, once, not part of the agent test budget. A toy PRD whose heading is the iteration heading, with a measure command that prints a JSON score, parsed with the question answered yes. Confirm the queue has scaffold tasks and no `attempt` field, and `objectives.json` has `status: pending`. Run long enough for one measurement and one planned task. Confirm `iterate status` shows the number, and `git rev-parse HEAD` is unchanged while `refs/cyclopsctl/best/<tag>` exists after an improvement. A later worse score leaves that ref in place, leaves `HEAD` unmoved, and restores the winning tree's project files.

## Documentation

Update in the same phase:

- `docs/tasks/iteration.md` — the question, the objective file, the stop rules, the winning ref, the worktree restore, and `iterate status` / `iterate stop`. One line in `docs/index.md`.
- `docs/setup/cli-configuration.md` — the `[iteration]` table and the two flags.
- `src/cyclopsctl/templates/prd.example.md` and the repo-root `prd.example.md` (they are kept identical). Add an iteration section in the same style as phase gates and cloud checks: the trigger lines live in a fence, the question defaults to no, `--yes` does not answer, and `--iterate` / `--no-iterate` are the flags. The capability sentence in that file names iteration.
- Both operator skills, `src/cyclopsctl/templates/skills/cyclopsctl/SKILL.md` and `.cursor/skills/cyclopsctl/SKILL.md`. A short section next to phase gates and cloud checks.
- The README command list, one line for `cyclopsctl iterate status`.

State in that doc: the loop is off until the operator says yes, scaffold tasks are the ones parse writes, later tasks exist only because a measurement came back, and a result that did not win puts project files back on the winning tree without moving `HEAD`.
