# PRD: Parse warnings, task commits, and parallel tasks

## Overview

Add four behaviors to cyclopsctl:

1. When a PRD is parsed, print any vague spots and ask the operator to pick an answer, leave the sentence, or cancel.
2. After a local task finishes and its verification passed, make one git commit for that task.
3. When orchestrator verification fails, run the same command once more before asking the agent to fix anything.
4. Optionally run more than one local task at a time, only when their file lists do not overlap and neither depends on the other.

This document is a **phase PRD**. It does not replace `docs/archive/prd.md`. Implement it with `cyclopsctl launch --prd docs/prd-parallel.md` on a new tag.

Do not implement any of this inside the pipeline desk. The desk keeps starting one `cyclopsctl run` per checkout. Parallelism happens inside that one run.

Implement the warnings, the flake retry, and the per-task commit before any worktree work. The first parallel task is a spike: two local agents on the one bridge a cyclopsctl process already starts, with two different working directories outside the main checkout. If that spike cannot run both agents, stop the parallel work. `max_agents` other than 1 stays a config error, and the other three behaviors still ship. If the spike works, the rest of [Parallel local tasks](#parallel-local-tasks) is the spec.

## Problem

What the code does today:

- `src/cyclopsctl/tasks/parse_prd.py` sends `templates/parse-prd-prompt.md` and persists every task that validates. The prompt tells the model to be concrete, but a vague PRD still becomes a queue. Nothing stops to show what was unclear. `report_parse_outcome` in `src/cyclopsctl/capabilities.py` prints queue and cloud lines only.
- A finished local cycle does not create a git commit. The only commit cyclopsctl makes is in `cloud_executor.py`, and that one publishes the tree so a cloud agent has a ref. Local history stays whatever the human committed.
- `_run_orchestrator_verification` in `src/cyclopsctl/loop.py` runs the suite once. A non-zero exit goes straight to `CycleSession.run_verify_fix` (up to `[verification] max_fix_attempts`, default 1), then the suite runs again. A failure that would have passed on a second run still spends a fix round.
- `run_cycles` runs one task at a time. `checkout_busy` in the desk refuses a second run on the same checkout. Nothing in one run starts a second agent.

## Goals

- A parse on a TTY asks one question per vagueness warning. Enter leaves that sentence and still saves the tasks. A numbered answer rewrites that sentence in the PRD and in the tasks that came from it. Cancel leaves the task store and the current tag as they were.
- A parse with no warnings, a `--yes` parse, or a non-TTY parse does not ask. Warnings are still printed.
- A local task whose verification passed becomes one git commit containing the files that task changed, including `CHANGELOG.md` and `README.md` when the update phase edited them, with the task id and title in the message.
- A red verification run that is a normal non-zero exit is repeated once. A pass on that repeat skips the fix agent. A second failure uses the fix path that already exists. Timeout, interrupt, and a failure to launch are not flakes.
- With parallel agents enabled, two or three local tasks whose path lists do not overlap can be in implementation at the same time. Verification, the update phase, the commit, and the handover advance stay one at a time, on the main checkout.
- A task with no path list, a cloud task, or a task that overlaps a task already in the batch runs alone, the way every task runs today.
- Each task that enters a batch consumes one remaining `--cycles` slot. `--cycles 1` is a batch of one.

## Non-goals

- A second model that reviews an agent while it works, injects advice, or decides whether the code matches the PRD.
- Cancelling a parse only because warnings exist. The operator decides. Unattended parses continue.
- Showing warnings in the desk TUI, or making a desk row wait for an answer. Desk setup already runs non-interactively and keeps doing that.
- Changing model routing, complexity bands, or which of Composer and Grok a score selects.
- A commit for a cloud task. `cloud_executor.py` keeps its own publish commit. This phase does not add another.
- A commit when verification failed, including when `[verification] on_failure` is `"continue"`. Those files stay in the working tree for the operator. A later task does not stage them. The existing cloud publish commit may still pick up publishable leftovers.
- Empty commits, `git commit --no-verify`, or cyclopsctl setting `user.name` / `user.email`. A missing identity skips the commit and the task still finishes.
- More than one flake retry, and a flake retry after a verify-fix re-run.
- More than one verification command at a time, or a second `cyclopsctl run` on the same checkout.
- A second SDK bridge. Parallel agents share the one bridge `managed_sdk_bridge` already starts.
- Parallel cloud tasks, parallel phase gates, or parallel replans.
- The update phase, `cyclopsctl memory add`, or `tasks set-status` running inside a worktree. Bookkeeping runs on the main checkout, where `.cyclopsctl/` exists.
- Globs in path lists. A directory is listed as that directory.
- Rewriting queues that already exist. Tasks with no `paths` field stay valid and run one at a time.

## Terms

- **Warning:** one quote from the PRD plus one sentence on why it is vague or still an open choice. The parse model writes them. Cyclopsctl does not invent them.
- **Path list:** the `paths` array on a task. Repo-relative files or directories that task may create, change, or delete.
- **Exclusive task:** a task that must run alone. It has no path list, an empty path list, a path of `.`, a cloud executor, or it overlaps a task already chosen for this batch.
- **Batch:** the set of tasks one run has in implementation together. Size is 1 unless parallel agents are enabled and a compatible partner exists.
- **Worktree:** a detached `git worktree` used only when a batch has more than one task. It sits beside the project, not inside it. Implementation runs there. Verification of that task runs there. The update phase, the commit, and `.cyclopsctl/` stay on the main checkout.
- **Baseline:** the `git status --porcelain` recorded before a task's first implementation attempt. Later attempts of the same unfinished task reuse it.

## Config

Add these blocks to `cyclopsctl.toml.example`, commented, and parse them in `src/cyclopsctl/config.py` the same way `[verification]` is parsed. Unknown keys and wrong types fail config load.

```toml
[git]
# One commit per finished local task after verification passes.
commit_per_task = true

[parallel]
# How many local implementation agents may run at once. 1 keeps today's loop.
# 2 or 3 are allowed only after the bridge spike in this PRD has passed.
# Until then, 2 or 3 are a config error. Anything else is always a config error.
max_agents = 1
```

`CyclopsctlConfig` carries `commit_per_task: bool` (default `true`) and `max_agents: int` (default `1`). Until the spike passes, a value other than 1 fails config load. After it passes, 2 and 3 are accepted.

## Parse warnings

### What the model returns

Extend the JSON object in `templates/parse-prd-prompt.md`. The object gains a `warnings` array beside `tasks`. Each task gains `paths`.

```json
{
  "warnings": [
    {
      "prdExcerpt": "short quote copied from the PRD",
      "reason": "One sentence: what decision or file is missing."
    }
  ],
  "tasks": [
    {
      "id": 1,
      "title": "Add the warning prompt before tasks are saved",
      "paths": ["src/cyclopsctl/tasks/parse_prd.py"],
      "description": "...",
      "details": "...",
      "testStrategy": "...",
      "priority": "high",
      "dependencies": [],
      "status": "pending"
    }
  ]
}
```

`warnings` may be `[]`. A missing `warnings` key is treated as `[]`. Each item must have non-empty `prdExcerpt` and `reason` strings. Anything else fails validation and uses the existing one-shot repair retry in `parse_prd.py`. A second invalid reply raises `ParsePrdError` and writes nothing.

After schema validation, keep a warning only when `prdExcerpt` is a substring of the PRD. Newlines are normalized (`CRLF` and `CR` become `LF`) and trailing whitespace on each line is ignored. A warning that fails that check is dropped. It does not fail the parse and it does not spend the repair retry. If every warning drops, treat `warnings` as empty.

Extend the prompt. Do not remove the phase, cloud, or granularity instructions already in it.

`paths` is optional on old task records and required on tasks this parse creates. Each entry is a non-empty string. Reject an entry that is absolute, has a drive letter, starts with `/`, contains `..` or `\`, or is `.env`, `.cyclopsctl`, or anything under those. Store forward slashes, no trailing slash, duplicates removed, order kept. An empty array is valid and means the task is exclusive.

The prompt tells the model to emit a warning when any of these is true:

- The PRD states a real choice and does not pick one (`either A or B`, `TBD`, `decide later`, `something like`, `maybe`).
- A requirement that is in scope names no file, module, command, endpoint, or field an implementer could open.
- Two in-scope sentences contradict each other.
- A task cannot be tied to any repo-relative file or directory an implementer could open.

The prompt tells the model not to warn about items listed as out of scope, about a choice the PRD already resolved, or about a task whose path list has more than one entry. It tells the model to put every file the implementation may create, change, or delete into `paths`, including tests. Prefer specific files over a top-level directory. A directory is allowed when the task owns everything under it. The model still returns the full `tasks` array in the same reply. It does not stop early and it does not drop a requirement because it also warned about it.

### When the operator is asked

`parse_prd.py` collects warnings from the validated reply. It does not write `tasks.json` yet.

If `warnings` is empty, persist as today.

If `warnings` is not empty, ask one question per warning. Show the excerpt, the reason, the replacement sentences from `choices`, then Leave it as written and Cancel the parse.

| Caller | What happens |
|---|---|
| stdin is a TTY and `assume_yes` is false | Enter, `y`, or `yes` leaves that sentence. A choice number rewrites the excerpt in the PRD and in the matching tasks. `n`, `no`, or Cancel declines. EOF declines. |
| `assume_yes` is true, or stdin is not a TTY | Do not ask. Print one line that the warnings were accepted because nobody was there to answer, leave every sentence as written, then continue. |

`assume_yes` is an argument on `parse_prd` and on `NativeTaskBackend.parse_prd`. `run_new_tag_pipeline` passes `config.assume_yes`. Bootstrap and launch pass their `--yes` flag through. Desk setup already sets `assume_yes=True` on the pipeline config; that flag has to reach `parse_prd`, which it does not today.

Decline raises `ParseCancelled` (a new exception, not `ParsePrdError`). Callers in `bootstrap.py` and `project_setup.py` catch it. No repair retry, no second model call. The process prints `Parse cancelled; task store unchanged.` and exits **1**.

`run_new_tag_pipeline` calls `add_tag` and then `use_tag` before `parse_prd`. `add_tag` copies the current tag's tasks into a new tag key when that key is new. On `ParseCancelled`, do not write `last-parsed-prd.json`. If this run inserted the tag key, remove that key. Restore the previous `currentTag` in `.cyclopsctl/tasks/state.json`. A reparse of a tag that already existed does not delete the tag, and that tag's tasks are unchanged because parse has not written yet.

Continue persists tasks as today, then writes `.cyclopsctl/tasks/parse-warnings/<tag>.json`. `<tag>` is the tag with path separators and `..` removed. The JSON still records the real tag:

```json
{
  "prd": "docs/prd-parallel.md",
  "tag": "master",
  "accepted": true,
  "warnings": [
    { "prdExcerpt": "...", "reason": "...", "decision": "leave" }
  ]
}
```

Overwrite that tag's file on each accepted parse. Do not copy warnings into `tasks.json`, the desk queue, or the handover. Another tag keeps its own file.

Desk setup calls the new-tag pipeline with `assume_yes` already set, so a vague PRD queued from the desk prints the warnings into the setup log and saves the tasks. The desk gains no new state and no new key.

`tasks show` does not grow a warnings section. The file above is the record.

## Path lists on a task

`paths` is an optional list of strings on the task record, next to the cloud fields in `KNOWN_OPTIONAL_FIELDS` (`src/cyclopsctl/tasks/parse_prd.py`). Load and save in `src/cyclopsctl/tasks/store.py` accept it. Missing means exclusive. A non-list, or a list containing a non-string, is a `TaskStoreValidationError`.

`tasks show` prints the path list when it is present and non-empty. `tasks list` does not gain a column.

Overlap is a pure function, for example `paths_overlap(a, b) -> bool` in a new `src/cyclopsctl/tasks/paths.py`:

- Compare normalized paths.
- They overlap when they are equal, or when one is a directory prefix of the other (`src` overlaps `src/app.py`; `src/app.py` does not overlap `src/app2.py`).
- A task overlaps a set when its list overlaps any list in the set.

No I/O in that function.

## One commit per finished local task

This applies to a local cycle (not a cloud cycle) when `commit_per_task` is true. The denylist is the one `cloud_executor._publishable_paths` already uses: `.cyclopsctl/**` (see `git_summary._is_orchestrator_state_line`) and secret paths from `_is_secret_path` (`.env`, `.env.*` except `.env.example`, `credentials.json`, `id_rsa`, `*.pem`, `*.key`). Also never stage `current-handover-prompt.md` or `update-handover-prompt.md`. Compare paths with forward slashes, the way `_porcelain_path` does. Gitignored files do not appear in porcelain and are not breaches.

The update prompts tell the agent not to run `cyclopsctl tasks set-status`. Cyclopsctl sets the status after the commit step. Change all three templates: `update-handover-prompt.md`, `src/cyclopsctl/templates/update-handover-prompt.md`, and `src/cyclopsctl/templates/workflow-update-handover-prompt.md`. The implementation agent and the update agent are still told not to commit. Cyclopsctl is the only committer for this feature.

### Baseline

Before the implementation agent runs, if `.cyclopsctl/commit-baseline/<tag>/<task-id>.txt` is missing, write `git status --porcelain --untracked-files=all` there. `<tag>` uses the same sanitizing as parse-warnings. If the file exists, reuse it and do not overwrite it. A retry of an unfinished task therefore still sees the dirt from the first attempt as committable.

If `git rev-parse --is-inside-work-tree` fails, skip the baseline and skip the commit later. Log one warning. The task still finishes. Delete nothing, because there is no file.

### Order

1. Implementation.
2. Path-breach check, before verification and before the update phase.
3. Verification, including the flake retry.
4. Update phase.
5. Path-breach check again. The update phase may have edited bookkeeping files, and it may also have edited something it should not have.
6. The commit, after the update phase returns and before `write_next_handover`. Do not call `_reconcile_task_status_after_update` until this step has decided.
7. On an allowed finish, reconcile the task to `done`, write the next handover, then `verify_handover_advanced`.
8. On a breach or a failed `git commit`, set the task back to `in-progress` if anything marked it `done`, do not call `write_next_handover`, and do not call `verify_handover_advanced`.

A commit is attempted only when verification passed or verification was not run this cycle (`run_by` is `off`, it was not due, or no command is configured). If the suite is still red, do not commit. Log `Task <id>: verification failed; not committing.` and continue under the existing `on_failure` rule. With `on_failure = "continue"` the task is still marked `done` and the handover advances. Delete that task's baseline so the leftover dirty files become the next task's pre-existing dirt and are not staged by the next task. `on_failure = "stop"` already raises before the update phase, so this step is not reached.

### What may be staged

Paths that differ from the baseline (content changes, new files, deletions, renames), minus the denylist.

- When the task's `paths` is non-empty: a changed path must sit inside that list, or under `docs/`, or be exactly `ai-context.md`, `CHANGELOG.md`, or `README.md`, or be a companion lockfile of a manifest in that list. Anything else is a **path breach**.
- Companion lockfiles use repo-relative forward slashes. Any allowed `Cargo.toml`, including a member such as `services/ais-fusion/Cargo.toml`, allows the repo-root `Cargo.lock` and does not allow a lockfile beside the member. An allowed `package.json` allows a sibling `package-lock.json`, `npm-shrinkwrap.json`, `pnpm-lock.yaml`, `yarn.lock`, `bun.lock`, or `bun.lockb`. An allowed `pyproject.toml` or `requirements.txt` allows a sibling `uv.lock` or `poetry.lock`. An allowed `Pipfile` allows a sibling `Pipfile.lock` only. An allowed `go.mod` allows a sibling `go.sum`. An allowed `composer.json` allows a sibling `composer.lock`. An allowed `Gemfile` allows a sibling `Gemfile.lock`. A lockfile whose manifest is not in `paths` stays a breach. A source-only task does not pick up an unrelated lockfile.
- A new Rust file beside a listed `lib.rs`, `main.rs`, or `mod.rs` is allowed (`services/radar-collector/src/lib.rs` allows a new `stream.rs` there). A tracked edit of another existing file in that directory is not. Paths from done dependencies are part of the allowlist. An allowlisted path that still differs from `HEAD` is staged even when its porcelain status matched the baseline.
- When `paths` is missing or empty: every changed path outside the denylist may be staged. Old queues keep working.

A path breach does not commit and does not advance the handover. The task stays `in-progress`. The baseline file stays. Stderr gets one line listing the paths. For a batch of one, the run exits **1** and the working tree is left as the agent left it. A later run of the same task reuses the baseline, so those files are still eligible for the next commit.

If `git var GIT_AUTHOR_IDENT` exits non-zero, skip the commit. Log `Task <id>: git has no user.name or user.email; not committing.` Finish the task and delete the baseline. Do not exit 1. Do not change git config.

If nothing remains to stage, do not create an empty commit. Log `Task <id>: no file changes to commit.` and finish the task. Delete the baseline.

Otherwise `git add` only those paths and `git commit` with no `--no-verify` and no git-config changes. A hook that exits non-zero is a failed commit. The message is:

```text
task <id>: <title>

Cyclopsctl-Task: <id>
```

`<title>` is the task title with newlines replaced by spaces, truncated so the subject line is at most 72 characters.

If `git commit` exits non-zero, the task stays `in-progress`, the baseline stays, the handover is not advanced, stderr prints git's output, and the run exits **1**. A later run of the same task starts from that tree and reuses the baseline. It does not assume the commit succeeded.

After a successful commit, delete the baseline.

## Flake retry

Change `_run_orchestrator_verification` only. Cloud cycles do not run this function and are unchanged.

After the first `run_verification_command` (attempt 0), check `timed_out`, `interrupted`, and `launch_error` before the exit code. A timed-out process can also have a non-zero code.

- If it passed, continue as today.
- If it was interrupted, timed out, or failed to launch, do not retry. Existing interrupt and failure handling stays.
- If it finished with a non-zero exit code and none of those three flags are set, run the same command once more before `run_verify_fix`.

A real failure then runs the suite twice before the fix agent. A fix that still fails runs it a third time. That is the cost of this behavior.

The repeat writes `.cyclopsctl/logs/verify-cycle-<N>-flake.log` (the unique-path helper may append `-r2` when that name exists). The dashboard suite step shows that this run is the one repeat, not a fix attempt.

If the repeat passes, treat verification as passed. Record a runtime fact, tags `verification` and `flaky`:

```text
Task <id>: verification failed once and passed on an immediate rerun with no agent fix.
```

Do not call `run_verify_fix` for that failure.

If the repeat fails, the failure that enters the existing fix loop is the repeat's result (its exit code, tail, and log path). The re-run that follows a fix attempt does not get another flake retry.

`[verification] run_by = "agent"` and `"off"` do not retry.

## Parallel local tasks

### Spike

One cyclopsctl process starts one bridge in `managed_sdk_bridge`, and that bridge is the process inside the Windows memory cap. This phase does not start a second bridge.

The spike starts two local agents on that bridge. Their `cwd` values are two different directories outside the main checkout. Both must finish a one-line prompt, and the main checkout must be unchanged. The automated test injects the agent factory and asserts the two cwd values and that neither is the main checkout. The manual check runs two real agents once.

If the real run cannot host both agents, stop. Do not implement the rest of this section. `max_agents` other than 1 remains a config error.

### When a batch has one task

`max_agents = 1`, no cycles remain beyond the anchor, `--task-id` is set, or no compatible partner exists. The cycle is the current `loop.py` cycle plus the commit and the flake retry. No worktree is created. A dirty main checkout is allowed. The baseline covers it.

### Choosing a batch

When `max_agents` is 2 or 3, after the run has selected the anchor the way it does today (handover, `--task-id`, phase eligibility, dependencies):

1. `--task-id` forces a batch of one.
2. A cloud anchor forces a batch of one.
3. An exclusive anchor forces a batch of one.
4. Otherwise walk the other eligible pending tasks in the same order `tasks next` would. The batch holds at most `min(max_agents, cycles remaining)`. Each task that enters it consumes one `--cycles` slot.
5. Add a candidate while the batch has room, the candidate is a local task with a non-empty path list, its dependencies are already `done` or `cancelled`, it is eligible in the current phase, and `paths_overlap` is false against every task already in the batch.
6. A candidate that overlaps is skipped. Keep walking. Log `skip <id>: paths overlap <other>`.
7. Stop the walk, and do not take a later task, when a candidate's dependencies are not satisfied, it is outside the current phase, or it is a cloud task. Log that reason (`dependencies`, `phase`, `cloud task`).

Also log the batch as task ids, or `running one at a time` with the reason (`no path list`, `pinned task`, `cycles`).

Before adding a second task, read host memory once, using the same floor as `host.wait_for_memory_headroom` (`MEMORY_HEADROOM_MIN_FRACTION`). If free RAM is below that floor, do not add the partner. Log `not enough free memory for a second agent`. The partner stays pending. Do not wait.

If the main checkout has any porcelain path outside the denylist, a batch of two or more exits **1** before creating worktrees. One stderr line names the dirty paths. `max_agents = 1` does not have this check.

Mark every task in the batch `in-progress` before any agent starts.

### Worktrees

For a batch of two or more, create a detached worktree per task before any implementation agent starts:

```text
git worktree add --detach <path> HEAD
```

`<path>` is a sibling of the project root: `<parent>/<project-dir-name>.cyclopsctl-worktrees/<task-id>`. It is not inside the project and not under `.cyclopsctl/`. If that sibling path sits inside a different git repo, or `git worktree add` fails because git is missing, exit **1** before any agent starts.

If a worktree for that task already exists from an earlier run, reuse it. Do not add a second one.

Record `.cyclopsctl/parallel/<tag>/<task-id>.json` with the worktree path, the task id, a phase (`implementing`, `ready-to-land`, or `parked`), and when parked a reason (`breach` or `conflict`). `<tag>` uses the same sanitizing as parse-warnings. The record starts as `implementing`.

### Prompts

Every task in the batch, including the anchor, gets an implementation prompt from `compose_agent_prompt` for that task. The body is a handover rendered in memory for that task id, with the same sections `write_next_handover` writes (task id, details, test strategy, test budget, path list), plus `ai-context.md` and the usual facts. Do not point a partner at the on-disk `current-handover-prompt.md`. That file names the anchor until bookkeeping advances it.

The prompt lists that task's `paths` and says: edit only those paths; do not edit `.cyclopsctl/`; do not commit; if `current-handover-prompt.md` on disk names a different task, ignore it. Agent `cwd` is the worktree. Agents must not create a task store and must not run `cyclopsctl memory add` or `tasks set-status`.

### Verification

Implementation agents run concurrently. As each one finishes, it takes the single verification lock, in finish order, and verifies alone.

The path-breach check looks at the worktree diff against the commit the worktree was created from. In the worktree, only the task's `paths` are allowed, plus a companion lockfile when its manifest is in `paths` (same map as "What may be staged"). `docs/`, `CHANGELOG.md`, `README.md`, and `ai-context.md` are breaches there unless they are in `paths`. Bookkeeping happens later, on the main checkout. A breach leaves the task `in-progress`, leaves the worktree, sets the record to `parked` with reason `breach`, logs the paths, and does not apply. Other tasks continue.

Orchestrator verification runs inside the worktree, including the flake retry and any verify-fix on that same agent. The command string is unchanged. cwd is the worktree. For that subprocess only, prepend `<worktree>/src` (when that directory exists) and then `<worktree>` to `PYTHONPATH`, in front of the existing value. An editable install of the main checkout must not hide the worktree. Logs still go under the main checkout's `.cyclopsctl/logs/`, named `verify-task-<id>-cycle-<N>.log` plus the flake suffix.

When verification passes, or was not run, set the record to `ready-to-land`. Do not update and do not commit yet. A red suite follows the same `on_failure` rule as a one-task cycle. `stop` cancels the other agents in the batch, leaves every worktree, leaves the records at `implementing`, leaves the tasks `in-progress`, and exits with the existing verification failure. It does not apply. `continue` finishes the other verifications, then lands. The red task's commit is skipped, as in [One commit per finished local task](#one-commit-per-finished-local-task).

### Landing

After every member has reached `ready-to-land` or `parked`, land the ready tasks in ascending task-id order, on the main checkout:

1. Apply the worktree diff onto main: paths that differ from the worktree's start commit, limited to the task's `paths` and companion lockfiles of those manifests, including untracked files and deletions under those paths. Do not apply denylist paths. `git apply` the tracked diff and copy untracked files.
2. If the apply conflicts, restore the touched paths on main to `HEAD`, leave the worktree, set the record to `parked` with reason `conflict` and `conflictPaths` listing those paths, leave the task `in-progress`, and continue with the other tasks. Do not mark it done. Stderr lists the paths. Tasks have no `last_error` field; the parallel record is the record.
3. Run the update phase on the main checkout. The prompt is the normal update prompt plus one line: the implementation is already on the main checkout; do not edit files outside `docs/`, `ai-context.md`, `CHANGELOG.md`, and `README.md`.
4. The per-task commit on main, under the staging rules above. The baseline is the main checkout's baseline for this task, taken before the batch applied anything and then reused. Task 1's commit removes its files from the tree before task 2's update edits `CHANGELOG.md`, so the two changelog edits do not share a commit and do not conflict. Paths left dirty by an earlier task in this batch whose commit was skipped are not staged and are not a breach for a later task.
5. On an allowed finish, including a commit that was skipped because verification was red or git has no identity: mark the task `done`, write the runtime fact if the flake retry fired, advance `current-handover-prompt.md` the way a normal cycle does, `git worktree remove` the worktree, and delete the parallel record and that task's baseline.

A batch does not start the next batch until every member has landed or been parked.

If any member was parked or a commit failed, finish the other members first, then exit **1**.

Ctrl+C cancels every active agent, leaves every worktree and record in place, leaves those tasks `in-progress`, does not apply or commit, and exits **130**.

### Resume

The next run treats an `in-progress` task with a parallel record as a batch of one:

- `implementing`, or `parked` with reason `breach`: reuse the worktree and start a new implementation agent there. Keep the original baseline. Set the record back to `implementing` before the agent starts.
- `ready-to-land`: do not start an implementation agent. Continue at the apply step.
- `parked` with reason `conflict`: do not start an implementation agent and do not create another worktree. Retry the apply once. If it conflicts again, leave the record parked, log the paths, and exit **1** without retrying again in the same run.

If the operator has deleted the worktree, delete the record and start a normal implementation on the next cycle.

Phase gates and replans run between batches, including when a worktree is still parked. A parked task blocks only itself. `tasks next` already prefers `in-progress`, so the next cycle resumes that task. Gates are not frozen.

## Tests

Pytest only. No live Cursor API, no cloud agent, no desk window. Git tests use a temporary repo.

- `tests/test_parse_warnings.py` — warnings plus tasks validate; a bad warning retries once then errors; an excerpt that is not in the PRD is dropped and does not retry; empty warnings skip the prompt; TTY cancel writes nothing, raises `ParseCancelled`, restores the previous tag, and removes a tag key this run created; Enter, `yes`, and `assume_yes` write tasks and `.cyclopsctl/tasks/parse-warnings/<tag>.json` with `decision: leave`; a numbered choice rewrites that PRD sentence and the matching task text.
- `tests/test_task_paths.py` — normalization rejects `..`, absolute paths, and `.env`; overlap cases above; exclusive when `paths` is missing or empty.
- `tests/test_task_commit.py` — a temp repo: the baseline ignores a file that was already dirty; a clean change under `paths` becomes one commit with the trailer; `CHANGELOG.md` and `README.md` are staged when `paths` is non-empty; a change outside `paths` and outside the bookkeeping allowlist does not commit, does not run verification, and reports the path; a failed `git commit` leaves the task `in-progress`, keeps the baseline, and the same file is committed on the next attempt; denylist files are not staged; missing `user.email` skips the commit and the task still finishes; a red suite with `on_failure = "continue"` does not commit, and the next task does not stage those files; no repo skips the commit.
- `tests/test_flake_retry.py` — a command that exits 1 then 0 does not call the fix agent and records a flaky fact; a command that exits 1 twice does call it; timeout, interrupt, and launch failure do not repeat, including a timeout that also has a non-zero exit code.
- `tests/test_parallel_schedule.py` — batch building: an overlapping candidate is skipped and a later non-overlapping task is taken; a dependency or a cloud task stops the walk; `--task-id`, `max_agents`, and remaining `--cycles` cap the batch; low free memory keeps a batch of one; worktree paths are outside the project root; two fake agents receive `compose_agent_prompt` bodies for their own task ids; verification is invoked with the worktree on `PYTHONPATH`; a `CHANGELOG.md` edit in the worktree is a breach; apply, update, and the one commit happen on the main repo; a conflict parks the worktree and does not mark the task done; a `ready-to-land` resume does not create an agent.

## Acceptance

From a checkout of this repo, with `pip install -e .` already done:

```bash
python -m pytest tests/test_parse_warnings.py tests/test_task_paths.py tests/test_task_commit.py tests/test_flake_retry.py tests/test_parallel_schedule.py
```

Manual checks, not part of the agent test budget:

- Parse a short PRD that contains one `TBD` on a TTY, confirm the warning quotes it, cancel, and confirm `tasks.json` and the current tag are unchanged. Parse again, pick a replacement, and confirm that sentence changed in the PRD and in the task that quoted it. Enter on another warning leaves that sentence and still saves.
- Run one local task with `commit_per_task` true and confirm one commit whose subject starts with `task <id>:` and whose diff includes `CHANGELOG.md` when the update phase added an entry.
- Run the two-agent spike once with a real key. If both agents finish and the main checkout is unchanged, the rest of the parallel section may be implemented. If they do not, leave `max_agents` other than 1 as a config error.

## Documentation

Update in the same phase: `docs/setup/cli-configuration.md` for `[git]` and `[parallel]`; the README command and behavior notes (one commit per finished local task when verification passed, `commit_per_task = false` turns it off, the cloud publish commit is unchanged); a line in `docs/index.md` if the phase summary changes; and a short paragraph in both copies of the operator skill. State that cyclopsctl is the committer, that agents are still told not to commit, and that a missing git identity skips the commit instead of failing the run.
