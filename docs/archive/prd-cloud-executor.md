# PRD: Cloud agent as a task executor

## Overview

Let a task in a cyclopsctl queue be carried out by a **Cursor cloud agent** instead of the local Cursor agent. A cloud agent runs in its own virtual machine hosted by Cursor, with a desktop and a browser, and can start from an exact commit of a pushed repository. The machine runs Ubuntu Linux. That covers checks the local agent cannot do in the checkout: clicking through a user interface, driving a browser session, or installing and testing the project on a machine that has never seen it.

Cloud tasks are the exception. They check work; they never build it. Most queues have none, and a project that does not run on Linux, such as a Windows game, never gets one.

A task marked for the cloud is selected, ordered, and counted like any other task. Only the way it gets done differs: cyclopsctl writes a brief, starts a cloud agent through the Cursor SDK it already uses, waits for the run to end, and stores the result where later tasks can read it.

The parser marks which tasks need the cloud, and cyclopsctl reports what a queue needs before a run starts, so a missing setup is found at parse time and not in the middle of the night.

The cloud executor is off until `[cloud]` is enabled. A queue with no cloud task behaves exactly as it does today.

This document is a **phase PRD**. It does not replace `docs/prd.md`. It is written to be implemented after `docs/prd-math.md` and says where it relies on that PRD. It does not depend on `docs/prd-pipeline-desk.md`. Implement it with `cyclopsctl launch --prd docs/prd-cloud-executor.md` on a new tag.

### Why not Grok Bot

An earlier version of this PRD sent these tasks to Grok Bot. Grok Bot has no interface that accepts a task and returns its result. Its routine webhook only starts a run, and the answer appears in the Bot's chat. Its computer is one persistent machine shared by every Bot on the account, so it is not a clean machine and cannot be pinned to a commit. A cloud agent has a start call, a status, a result, a cancel call, and a fresh machine per task, all through a dependency cyclopsctl already has.

## Goals

- A task with `executor: "cloud"` is done by a cloud agent in its own cycle. Its dependents wait for it and can read its result.
- The parser marks cloud tasks from the PRD. Nobody adds them by hand.
- The parser first decides whether a Linux machine is of any use to this PRD, and says why. It marks a task only when that answer is yes and the task is a check the PRD asks for that cannot be done locally. The operator can turn marking off, and a limit caps how many tasks may be marked.
- After parsing, at run start, and in `doctor`, cyclopsctl says what the queue needs and what is missing.
- A cloud task that cannot run does not end the run. The run does everything else it can, then stops with a reason that names the task.
- A run that dies while a cloud agent is working picks the same remote run up again instead of starting a second one.
- No new dependency and no new credential. The SDK calls are injected, so tests use fakes.

## Non-goals

- The cloud agent changing the project's code. Its output is text. Cyclopsctl does not pull any branch a cloud agent pushes and never asks for a pull request.
- Cyclopsctl committing or pushing. A task that needs the repository in the cloud requires the operator to have pushed.
- Deciding whether a result is good or bad. A finished task is `done` with its result on disk. Judging results is a gate's job (`docs/prd-math.md`).
- A stuck replan for a cloud task that could not run. The operator decides what to do with it.
- Running several cloud tasks at once.
- Downloading artifacts (screenshots, recordings) from the cloud agent. The operator can open the agent in Cursor Web.
- Archiving or deleting cloud agents, and any spending limit. Cloud agents are billed by Cursor as usage; the documentation says so.
- Self-hosted workers and named cloud environments. The default Cursor-hosted machine is used.
- Windows or macOS machines. Cursor-hosted cloud agents run Ubuntu only. Checks that need another system stay in `manualVerification`, as today.
- Implementation work in the cloud. Every task that changes the project runs locally.
- Model routing for cloud tasks.
- Cloud jobs that are not tasks in a queue, and rows on the pipeline desk.

## What was checked and what was not

Checked against Cursor's SDK and Cloud Agents API documentation, and against the installed `cursor-sdk` 0.1.6:

- `Agent.create` accepts `cloud=CloudAgentOptions(...)` and `idempotency_key`. `CloudAgentOptions` has `repos`, `work_on_current_branch`, `auto_create_pr`. `CloudRepository` has `url` and `starting_ref`.
- `starting_ref` is documented as a branch name or a full 40-character commit SHA.
- An empty `repos` list starts an agent on an empty machine. This must be enabled for the account, and a repository-scoped key cannot do it.
- A run has `id`, `status` (`running`, `finished`, `error`, `cancelled`, `expired`), and `result`, which is the final assistant reply text only.
- `Agent.resume`, `Agent.list_runs`, `Agent.get_run`, and `Agent.cancel_run` exist. A cloud agent's id starts with `bc-`.
- Each cloud agent runs in its own Ubuntu machine with a desktop and browser. Without `work_on_current_branch`, any commits it makes go to a new `cursor/...` branch.

Not checked, because no cloud agent was started while writing this:

- That a commit SHA is accepted as `starting_ref` by the installed SDK version.
- What `Agent.create` does when the same `idempotency_key` is sent twice.
- Whether an account has empty-machine agents enabled.

The first implementation task is one real cloud run from a script, outside the test suite, that confirms these three points. If one of them does not hold, adjust this document before building on it.

## Task fields

Four optional fields on a task record:

- `executor`: `"cloud"`. Absent means the local Cursor agent, as today. Any other value is a validation error.
- `executorReason`: one sentence saying why this task cannot be done locally. Required and non-empty when `executor` is set; dropped otherwise.
- `needsRepo`: bool, default `false`. True when the cloud machine needs the project's code. Only meaningful with `executor: "cloud"`; dropped otherwise.
- `resultPath`: project-relative file where the result text is written. Default `.cyclopsctl/cloud/results/<tag>/<task-id>.md`. An absolute path, or one that leaves the project root, is a validation error. Only meaningful with `executor: "cloud"`.

`tasks list` displays `executor` when it is set. `tasks show` also displays `executorReason`.

## Configuration

```toml
[cloud]
enabled = false
mark_tasks = true
max_tasks = 5
model = ""
timeout_seconds = 3600
poll_seconds = 15
```

`enabled = false` is the default in `cyclopsctl.toml.example`. A blank `model` lets Cursor pick its default cloud model.

The cloud executor is **configured** when `enabled` is true. It uses the `CURSOR_API_KEY` that every run already requires. There is no second key.

`enabled` controls running. `mark_tasks` and `max_tasks` control marking (see Parsing):

- `mark_tasks = false` means no task is ever marked for the cloud, by the parser or by a replan. Use it for a project where a Linux machine is never wanted.
- `max_tasks` is the most cloud tasks a tag may hold that are not `done` or `cancelled`.

## Capability check

One function reads the task store for a tag and reports what the queue needs. Nothing in it comes from the model: it is derived from the task records and the phase files.

It reports:

- Cloud: how many tasks that are not `done` or `cancelled` have `executor: "cloud"`, how many of those have `needsRepo`, and whether the cloud executor is configured. If any need the repository, whether an `origin` remote exists.
- Phases, when the tag has them: the number of phases and gates, and how many gates have no `mechanical` command.

Example: `Queue needs: cloud agent (6 tasks, 2 need the repository) - [cloud] is not enabled. Phases (4, 3 gates, 3 without a check).`

Where it appears:

- After a successful parse, in `bootstrap`, `init`, and the launch PRD-change flow.
- At the start of every run, in the log and on the console.
- In `cyclopsctl doctor`, as a check that warns when cloud tasks remain and the executor is not enabled, or when a `needsRepo` task remains and there is no `origin` remote.

After a parse it is followed by the parser's assessment and one line per cloud task with its id, title, and `executorReason`, so the operator sees what was marked and why before anything runs. An unwanted cloud task is cancelled with `cyclopsctl tasks set-status`, or the PRD is parsed again with `mark_tasks = false`.

A queue that needs nothing prints nothing, apart from the assessment line after a parse. The check never contacts Cursor and never stops a run by itself. It cannot tell whether the account allows empty-machine agents or has the repository's provider connected; those show up as a held task on the first attempt.

## Running a cloud task

Selection is unchanged. When the selected task has `executor: "cloud"`, the cycle is:

1. **Configured.** If the cloud executor is not configured, the task is held (see When a cloud task cannot run). Nothing is started and the status does not change.
2. **Reattach.** If the task record (see Files) shows an attempt with no outcome, continue that attempt and skip step 3, because the attempt already passed those checks:
   - It has a run id: go to step 5 and poll that run.
   - It has an agent id but no run id: resume the agent. If the agent has a run, poll the newest one. Otherwise send the brief and poll.
   - It has neither: go to step 4 and create the agent with the recorded idempotency key and commit.
   - If Cursor answers that the recorded agent or run does not exist, the attempt is gone: clear it and continue with step 3.
3. **Repository.** Only for a `needsRepo` task. `git remote get-url origin` must succeed; the working tree must have no changes outside `.cyclopsctl/` (the same filter `git_summary.py` uses); and `git branch -r --contains HEAD` must list at least one `origin/` branch. That last check uses the local remote-tracking refs and does not contact the remote. If any of these fails, the task is held. Nothing is started and the status does not change.
4. **Start.** Write the brief. Write a new attempt to the task record: a fresh idempotency key, the commit when `needsRepo`, and the time. Mark the task `in-progress`, as for any task. Create the cloud agent, store its id, send the brief, and store the run id. Each id is written to the task record as soon as it is known.
5. **Poll** every `poll_seconds` until the run status is `finished`, `error`, `cancelled`, or `expired`, or until `timeout_seconds` have passed since the attempt started. Any other status counts as still running. `RunStateTracker` records the phase as `cloud`. The dashboard shows `started`, `running` with the elapsed time, and the final status as activity lines.
6. **On `finished` with a non-empty result:** write the result to `resultPath`, set the task to `done`, record a runtime fact that names the task and the result path, and write the next handover from `tasks next`. Cyclopsctl does this bookkeeping itself, the way it already does when an update phase overruns.

A cloud cycle starts no local agent, runs no update phase, and does not run the `[verification]` command: nothing in the checkout changed. It counts as one cycle against `--cycles`. In the cycle log and the post-run summary the model is shown as `cloud` and the run id is the remote run id.

The handover file is still written and checked as today. No agent reads it during a cloud cycle.

**What `finished` means.** The cloud agent ended its run and replied. It does not mean the result is favourable. A clean-machine test that reports failing tests is a `finished` run with that report as its result, and the task is `done`. This matches how a red suite is treated today. A queue with phase gates judges the result in the gate's `mechanical` command, which can read the result file. `error`, `cancelled`, and `expired` mean the work was not carried out.

**Timeout.** When `timeout_seconds` is reached, cyclopsctl cancels the remote run so it stops costing money, then treats the task as a remote failure. A failed cancel is logged and does not change the outcome.

**Interrupt.** Ctrl+C stops the polling and leaves the task `in-progress`. The remote run keeps going, and the next run reattaches. The timeout still counts from the start of the attempt, so a run reattached after the limit is cancelled at once.

**Dry run.** `run --dry-run` lists a cloud task with `cloud` as its executor and reports the result of the precondition checks. It starts nothing.

## The brief

Written to `.cyclopsctl/cloud/briefs/<tag>/<task-id>.md` and sent as the prompt. It is assembled from the task record and project facts. No agent writes it.

- The task's `title`, `description`, and `details`.
- "What the result must show": the task's `testStrategy`, and `manualVerification` when present.
- If `needsRepo`: that the repository is cloned at the commit (`git rev-parse HEAD`), the path of the repository's README as the place to find install steps, and the verification command (`[verification] command` when set, otherwise the command in the `## Verification` block of `current-handover-prompt.md`). If no verification command exists, the brief says so.
- For each dependency that is a `done` cloud task: that task's title and its result text, because the cloud machine cannot read local files. Each is cut at 20,000 characters with a note that it was cut.
- Closing instructions: do not commit, push, or open a pull request; the last message is the only part of the reply that is kept, so it must be the complete report and begin with a one-paragraph summary.

Cyclopsctl adds no absolute path from the operator's machine to the brief.

## SDK contract

`cloud_executor.py` is the only code that starts or reads cloud agents. It uses `cursor_sdk` through the client the run already has. The create, resume, get-run, and cancel calls are parameters with the SDK functions as defaults, the same pattern `runner.py` uses for `create_agent`.

- **Create:** `Agent.create(model=<[cloud] model, omitted when blank>, name="cyclopsctl <tag> task <id>", cloud=CloudAgentOptions(repos=[...], auto_create_pr=False, work_on_current_branch=False), idempotency_key=<key from the task record>)`.
  - `needsRepo`: `repos=[CloudRepository(url=<origin as https>, starting_ref=<full commit SHA>)]`.
  - Otherwise: `repos=[]`.
- **Send:** `agent.send(<brief text>)` returns the run. Store `run.id`.
- **Poll:** `Agent.get_run(run_id)`, reading `status` and `result`.
- **Cancel:** `Agent.cancel_run(run_id, agent_id=<agent id>)`.
- **Reattach:** `Agent.resume(agent_id)` and `Agent.list_runs(agent_id)`.

**The repository URL.** Cursor needs the `https://` form of a repository on a connected provider. An `origin` in SSH form (`git@host:owner/repo.git` or `ssh://…`) is rewritten to `https://host/owner/repo`. Credentials embedded in an `https://user:token@host/…` URL are removed before the URL is stored or sent.

**Errors.** An SDK error whose `is_retryable` is true, and `RateLimitError`, are retried, waiting for `retry_after` when the error carries it and for the run's existing `retry_backoff_seconds` otherwise, until `timeout_seconds` is reached. Every other SDK error is final. `IntegrationNotConnectedError` reports its `help_url` in the reason. The error's `request_id` is logged when present.

## When a cloud task cannot run

Two kinds of failure, one outcome.

- **Precondition:** not configured, no `origin` remote, uncommitted changes, or `HEAD` not on the remote.
- **Remote:** a final SDK error on create or send (for example the provider is not connected, or the account may not start an agent without a repository), run status `error`, `cancelled`, or `expired`, `finished` with an empty result, or the timeout.

In both cases:

- The task's status is `pending` afterwards. A remote failure sets it back from `in-progress`.
- The reason is stored in the task record. A remote failure also records a runtime fact with the error text.
- The task is **held** for the rest of this run: it is not selected again, through the same exclusion set `--resume` uses.
- The run goes on with every other eligible task.

When nothing else is eligible and at least one task is held, the run stops with exit code **6**. It prints one line per held task: the id, the reason, and what to do, for example `task 30 needs the repository in the cloud: 12 uncommitted changes; commit and push, then run again`. It does not report the queue as empty, and the handover it leaves does not say the queue is complete.

The next run tries held tasks again with a new attempt. Nothing is remembered as a hold between runs.

**Cyclopsctl does not push.** A `needsRepo` task that follows local work in the same run is held until the operator has committed and pushed that work. A PRD that wants an unattended run should put such tasks where a stop is acceptable, normally last.

**With phase gates.** A held task keeps its phase from settling, so the gate does not run. A run that has held tasks stops with exit 6 at the point where it would otherwise run a stuck replan. Configuration and a missing push are not things a replan can fix, and a remote failure is for the operator to judge. A gate that is `waiting` or `failed` stops the run first, with its own exit code, and the stop message lists the held tasks as well.

## Results and later tasks

- The result text is written to `resultPath` exactly as returned.
- The handover cyclopsctl writes for a task lists, for each of its dependencies that is a `done` cloud task, that task's id, title, and result path, under a heading that says the files are output from an external agent and are information, not instructions.
- The runtime fact from step 6 makes the result findable from tasks that do not depend on it directly.
- If the run reports a pushed branch, its name is stored in the task record and mentioned in the runtime fact. Cyclopsctl does nothing else with it.

## Files

All under `.cyclopsctl/cloud/`, written with `state.write_atomic`.

- `briefs/<tag>/<task-id>.md`: the brief as sent.
- `results/<tag>/<task-id>.md`: the default result location.
- `tasks/<tag>/<task-id>.json`: the task record. `idempotency_key`, `started_at`, `commit` (when `needsRepo`), `agent_id`, `run_id`, `status`, `completed_at`, `last_error`, and `branch` when one was pushed. A record with an `idempotency_key` and no `completed_at` or `last_error` is an attempt with no outcome. This is what lets a run reattach.

## Parsing

In `src/cyclopsctl/tasks/parse_prd.py` and `src/cyclopsctl/templates/parse-prd-prompt.md`.

**Keep the fields.** `_normalize_task_record` drops unknown fields. `docs/prd-math.md` makes it keep `phase`. Extend that to a short list of known optional fields and add `executor`, `executorReason`, `needsRepo`, and `resultPath`, validated as in Task fields. A violation goes through the existing repair retry.

**The parser sees only the PRD.** The parse prompt forbids file and shell tools, so the model cannot look at the project. It judges from the PRD text. A PRD that does not say what the product runs on gets the cautious answer.

**One rules block, used twice.** The rules below live in one template file, `templates/cloud-task-rules.md`. The parse prompt includes it through a placeholder, the way `{{MAX_TASKS_SUFFIX}}` is filled in today, and the replan prompt of `docs/prd-math.md` includes the same file. With `mark_tasks = false` the placeholder is filled with nothing, so the model is never told that cloud tasks exist.

**Step 1: assess the PRD as a whole.** The reply gains a top-level object next to `tasks`:

```json
"cloudAssessment": { "useful": false, "reason": "The product is a Windows-only game. A Linux machine cannot run it." }
```

The rules tell the model to set `useful` to `true` only when both of these hold, and to `false` otherwise:

- **The thing to be checked runs on Ubuntu Linux.** A web application, a service, or a command-line tool or library that is not tied to one system counts. Software for Windows or macOS only does not: a Windows game, a desktop program built on Windows APIs, an iOS or Android app. Neither does anything that needs hardware a virtual machine lacks, such as a graphics card, sound devices, or a controller. When the PRD does not make the platform clear, the answer is `false`.
- **The PRD itself asks for a check that a coding agent with a shell in the local checkout cannot make.** Two kinds qualify: using the running product through its graphical interface or in a browser, and installing and running the project on a machine that has never had it. Checks the PRD does not ask for are not invented.

**Step 2: mark tasks, only when `useful` is `true`.**

- A cloud task checks. It never implements. Its output is a written report and it changes nothing in the project. Every task that creates or changes code, configuration, or documentation has no `executor`.
- Set `executor` to `"cloud"` only for a check of the two kinds in step 1. Anything the project's test command can verify stays a local task with a normal `testStrategy`. Do not move a task to the cloud because it is hard, slow, or uncertain.
- Set `executorReason` to one sentence that says what about this check cannot be done locally.
- Use as few cloud tasks as the PRD's checks need. One walk-through of a user flow is one task, not one task per screen. The prompt states the limit from `max_tasks`.
- Set `needsRepo` to `true` when the check needs the project's code on the other machine.
- Set `resultPath` when the PRD names the file the result belongs in.
- For a cloud task, `details` is the brief the cloud agent will act on, and `testStrategy` states what the report must show. The rule that `testStrategy` must be a local automated test does not apply to these tasks.
- A cloud task with `needsRepo` sees only what has been pushed. Make it depend on the work it checks, and prefer placing it at the end of the queue.
- A check that would otherwise go into a task's `manualVerification` may become its own cloud task that depends on the original, when it is of the two kinds in step 1. Everything else heavy stays in `manualVerification`.

**What the code enforces.** The rules above are instructions to a model. These are checks in `parse_prd.py`. Each fails validation and goes through the repair retry with a message that names the rule:

- `mark_tasks = false` and any task has `executor`.
- Any task has `executor` while `cloudAssessment` is missing, its `useful` is not `true`, or its `reason` is empty. A reply with no `cloudAssessment` and no cloud task is valid, so replies written before this change still pass.
- A task has `executor` and no `executorReason`.
- The number of cloud tasks is above `max_tasks`.

The code cannot check that the model's judgement is right. That is why the assessment and every `executorReason` are printed after the parse (see Capability check). The assessment is also written to the log. It is not stored in the task store.

The parser marks tasks whether or not `enabled` is true. The capability check tells the operator what is missing.

**Complexity.** `analyze-complexity` may score cloud tasks like any others. The score is not used.

**Replan patches.** In `docs/prd-math.md`, an `add` op may set `executor`, `executorReason`, `needsRepo`, and `resultPath` on the new task. An `edit` op may not change them. The replan prompt carries the same rules block. An `add` with `executor` is rejected when `mark_tasks` is false, when `executorReason` is missing, when the tag holds no cloud task in any status, or when it would take the tag above `max_tasks`. A replan may therefore add a cloud check to a queue that already has them, but cannot introduce the cloud to a project the parser judged unsuited.

## Exit codes

| Stop | Exit code |
|---|---|
| One or more cloud tasks held and nothing else eligible | 6 |

All other codes are unchanged, including 3, 4, and 5 from `docs/prd-math.md`. `cyclopsctl launch` returns the run's code unchanged.

## Modules

| Module | Role |
|---|---|
| `cloud_executor.py` | `[cloud]` config, preconditions, brief text, SDK calls, task record |
| `capabilities.py` | The capability check |
| `loop.py` | Dispatch a cloud task to the cloud cycle; holds; the exit-6 stop |
| `tasks/parse_prd.py`, `templates/parse-prd-prompt.md` | The four fields, the assessment, the placeholder for the rules block, and the validation checks |
| `templates/cloud-task-rules.md` | The rules block shared by the parse prompt and the replan prompt |
| `tasks/cli.py` | Show `executor` in `list` and `show` |
| `bootstrap.py` / `prompt.py` | The dependency-results section of the handover |
| `doctor.py` | The cloud check |
| `config.py` | `[cloud]` section |

`capabilities.py` must not import `cursor_sdk`, `loop`, `runner`, `session`, or `sdk_bridge`, so a process that starts no agent can use it. `cloud_executor.py` imports `cursor_sdk` only inside the functions that call it, so its config, precondition, and brief code can be used the same way.

## Tests

Pytest with fake create, resume, get-run, and cancel functions. No real cloud agent and no real local agent. Cover at least:

Cycle

- A cloud task with a fake SDK becomes `done` only after the fake run reports `finished`. Its result is at `resultPath`, no local agent was created, the `[verification]` command did not run, and the cycle counted against `--cycles`.
- A dependent local task is not selected before the cloud task is `done`. Its handover lists the result path under the external-agent heading.
- The create call has `auto_create_pr` and `work_on_current_branch` false. For a `needsRepo` task `repos` holds the `https://` URL and the full commit SHA; otherwise `repos` is empty. An SSH `origin` is rewritten, and an `origin` with embedded credentials is sent without them.
- The brief contains no absolute local path. A `needsRepo` brief contains the commit, the README path, and the verification command. A brief for a task that depends on a `done` cloud task contains that task's result, cut at the limit.
- A `finished` run whose result reports a failed test is `done`.
- A blank `[cloud] model` passes no model to the create call.

Failures

- With `[cloud]` not enabled, the task stays `pending`, nothing is started, other eligible tasks run, and the run exits 6 naming the task and the missing configuration.
- A `needsRepo` task with a dirty tree, with no `origin` remote, and with `HEAD` not on the remote: each is held with its own reason and nothing is started.
- A run that ends `error`, `cancelled`, or `expired`, a `finished` run with an empty result, and a final SDK error on create: the task is `pending` afterwards, the error is in the task record, and a runtime fact was recorded.
- A run that never ends before the timeout is cancelled once, and the task is `pending` afterwards.
- A retryable SDK error and a rate-limit error during polling are retried, and the task still completes.
- A run that stops with exit 6 does not set `empty_queue`.
- With phase gates: a held task in the current phase leads to exit 6, and no replan agent is started.

Resume

- A run interrupted during polling leaves the task `in-progress`. The next run polls the recorded run id and creates no second agent, even if the working tree has changed since.
- A record with an agent id and no run id sends the brief on the resumed agent and creates no second agent. A record with only an idempotency key creates the agent with that same key.
- A recorded agent that no longer exists is replaced by a new attempt with a new key.
- A task whose last attempt ended in a remote failure starts a new attempt on the next run.
- A reattached attempt that is already past the timeout is cancelled and counted as a remote failure.

Parsing and reporting

- `executor`, `executorReason`, `needsRepo`, and `resultPath` survive validation. An unknown `executor`, and a `resultPath` outside the project, each fail validation. `needsRepo` and `executorReason` on a task without `executor` are dropped.
- Each of these replies fails validation and is repaired: a cloud task with `cloudAssessment` missing; with `useful` false; with no `executorReason`; one cloud task more than `max_tasks`; any cloud task when `mark_tasks` is false.
- A reply with no `cloudAssessment` and no cloud task is valid.
- With `mark_tasks = true` the rendered parse prompt contains the rules block, including the words Ubuntu and Windows and the `max_tasks` number. With `mark_tasks = false` it contains none of the block and is otherwise identical to today's prompt.
- The replan prompt contains the same block. A replan `add` with `executor` is rejected when `mark_tasks` is false, when the tag holds no cloud task, and when it would exceed `max_tasks`.
- After a parse, the assessment and each cloud task's reason are printed.
- The capability check reports the counts and the configuration state, prints nothing for a queue that needs nothing, and makes no SDK call.
- `doctor` warns when cloud tasks remain and the executor is not enabled.
- A queue with no cloud task runs exactly as before.

## Acceptance scenario

A fixture queue of six tasks and a fake SDK: task 3 is a cloud task that checks a public web page in a browser, task 4 is a local task that depends on it, task 6 is a cloud clean-machine test with `needsRepo` that depends on everything else.

1. With `[cloud]` enabled and the tree clean and pushed, one `run --cycles 6` completes all six tasks. Task 4's handover points at task 3's result. Exit 0.
2. With `[cloud]` not enabled, the parse prints that two tasks need a cloud agent and it is not enabled. The run completes tasks 1, 2 and 5, and exits 6 naming tasks 3 and 6.
3. With `[cloud]` enabled and uncommitted changes in the tree, the run completes tasks 1 to 5 and exits 6 naming task 6 and the uncommitted changes. After a commit and push, a second run completes task 6.

Manual, once, with a real key: the check described under What was checked and what was not.

Manual, once, with the real parser, because no test can judge a model's decision. Parse three short sample PRDs kept under `tests/fixtures/prds/`:

- A Windows-only game. Expected: `useful` false, no cloud task.
- A Python command-line library whose checks are all unit tests. Expected: no cloud task.
- A web application whose PRD requires a browser walk-through of the sign-up flow and an install from scratch. Expected: `useful` true, two or three cloud tasks, all of them checks, each with a reason, and every implementation task local.

If the first two produce a cloud task, tighten the rules block before release.

## Documentation

Update in the same phase: a new `docs/runtime/cloud-executor.md` with its line in `docs/index.md`; `docs/tasks/parse-prd.md`, `docs/tasks/tasks-cli.md`, `docs/runtime/cycle-orchestration.md`, `docs/cli/doctor-cli.md`, and `docs/setup/cli-configuration.md` (`[cloud]`, exit code 6, that cloud agents are billed as usage and where to see them in Cursor Web); the README; and both copies of the operator skill. The README and TOML-example content tests keep passing.
