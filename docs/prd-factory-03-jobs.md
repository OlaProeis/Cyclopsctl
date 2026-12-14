# PRD: Factory jobs

Build order step **4**. Launch this tag after `docs/prd-factory-02-floor.md` is done. The order is the Build order list in `docs/index.md`.

## Overview

The floor shows what came in. This phase lets a person act on it.

An approved high-confidence bug issue becomes a short PRD, a git worktree on a `factory/<number>-<slug>` branch cut from the fetched default branch, a `cyclopsctl bootstrap` and `cyclopsctl run` in that worktree, and a pull request. The pull request targets the repository default branch. The push destination is the factory branch. The default branch is never the push destination.

An approved external bug-fix pull request, with the one named check already green, is merged into the experimental branch from a temporary worktree. `gh pr merge` is not used. The GitHub pull request stays open.

This PRD also defines three things every later factory phase reuses, so they are specified once:

- the **job lock**, which makes "one factory job at a time" a fact the operating system enforces
- the **job workspace**, the rules for a worktree that a child `cyclopsctl run` can work in without leaving it dirty and without touching the main checkout
- the **lesson record**, a local log of how jobs ended

This document is a **phase PRD**. It does not replace `docs/archive/prd.md`. Implement it with `cyclopsctl launch --prd docs/prd-factory-03-jobs.md` on a new tag.

## Problem

What the code does after the floor ships:

- The worker classifies open items and stores `action` `human` on all of them, because both pipeline inputs to `decide_action` are false.
- `y` in the factory pane promotes a baseline row and does nothing else.
- Nothing creates a worktree, starts a child run, pushes a branch, or opens a pull request.

Facts about the existing commands that shape this design. Each was read in the source:

- `run` requires `current_handover` and `update_handover` settings, and both files must exist. `cyclopsctl.toml` holds them as top-level keys.
- `bootstrap` loads `.env` from its own project root. A job worktree has none.
- `bootstrap` asks about phases, cloud, and iteration when the PRD scan finds a signal and stdin is a terminal. On Windows a child whose stdin is `DEVNULL` often still reports a terminal. The explicit flags `--no-phases`, `--no-mark-cloud`, and `--no-iterate` answer those questions.
- `run` starts the desk integration when stdin and stdout are terminals, unless `CYCLOPSCTL_NO_DESK=1`.
- The per-task commit never stages `current-handover-prompt.md` or `update-handover-prompt.md`, ignores `.cyclopsctl/`, and treats any other unexpected path as a breach. `cyclopsctl.toml` is such a path in a repository that does not ignore it.
- A `cyclopsctl.toml` that contains `project_root` for another folder makes `run` ask a `[y/N]` question.
- This repository tracks both handover files. A worktree cut from the default branch therefore holds the handover of whatever task was current at that commit.
- `--mark-cloud` writes `[cloud] enabled` into `<project-root>/cyclopsctl.toml`.
- `checkout_busy(desk_dir)` is true when another process holds any `runs/<id>.lock`.
- A child `run` executes the project's tests. Host limits assume one run at a time.

An earlier draft copied the main `cyclopsctl.toml` and the PRD into the worktree, cut the worktree from local `HEAD`, tracked the child by pid, and let a job run beside a desk phase run. Each of those fails on the facts above: the job always ended `worktree is dirty after the run`, the pull request carried unpushed local commits, and two heavy runs shared the host.

## Goals

- `y` on a `propose-fix` row, or `cyclopsctl factory approve issue:<n>`, starts one issue job. A second job is refused while the first holds the job lock.
- A job is refused while the desk has a live run or a pipeline in progress on the main checkout, and the desk refuses `s` and `g` while a job holds the job lock.
- The job's pull request body contains a line `Cyclopsctl-Factory-Job: <issue number>`, and the branch starts with `factory/`. The next poll stores that pull request as `ignored`.
- `y` on a `land-experimental` row merges the pull-request head into the experimental branch only. Nothing is pushed to the default branch.
- The main checkout's current branch, `HEAD`, working tree, and task-store current tag are unchanged by a job and by a land.
- Every job transition to `pr-open` or `needs-you`, and every land, appends one line to the lesson record. No prompt reads that record.
- Tests inject `gh`, `git`, the agent factory, the child starter, and the clock. No network and no live Cursor call.

## Non-goals

- Starting a job without a person. Every job and every land in this PRD waits for `y` or for the `approve` command. `docs/prd-factory-08-scout.md` adds one switch, `scout.autoApprove`, for its own candidates only. That switch never approves a row from this PRD.
- Starting work on a feature, a question, a security item, or a low-confidence bug. There is no override key.
- A retry of a job in `needs-you`. The operator handles that row outside the factory.
- Two jobs at once, or a job beside a desk run.
- Cloud tasks, a remote machine, phase gates, or a scored loop inside a one-bug job.
- `gh pr merge`, pushing the default branch, or checking out the experimental branch in the main worktree.
- Copying `.env` or the main `cyclopsctl.toml` into a job worktree.
- A factory commit. The child `cyclopsctl run` creates the commits. If it created none, the factory does not commit either.
- More than one required check name, and more than eight tasks in a job.
- A second child, a second worktree, or a second patch for the same item.
- A model call that scores two deliverables and picks one.
- Writing prompt templates, `ai-context.md`, `.cursor/rules`, or `.cyclopsctl/factory/config.json` because a job reached `pr-open` or `needs-you`.
- Passing `lessons.jsonl` into the classify prompt, the issue PRD prompt, or the child `cyclopsctl run`.
- Starting work because a lesson signal repeated. A lesson sentence written by a model.
- Refusing a `cyclopsctl run` or `cyclopsctl launch` that a person types in a terminal while a job runs. `run` and `launch` are not edited by this phase.

## Rollout safety

- `run`, `bootstrap`, `launch`, the loop, and the task store are not edited. The job drives them as child processes with flags they already accept.
- A config written by the floor phase has no pipeline keys. Missing `issuePipeline` and `pullPipeline` count as false. Finishing this phase turns nothing on. The operator turns a pipeline on by answering the new setup questions.
- The one desk change outside the factory pane is in `DeskSession.is_busy`: it also reports busy while the job lock is held. That check runs only when the factory is set up, and it sits in a `try` that reports not busy on an exception.
- The desk code that reads job files follows the floor's rule: inside the pane's `try`, behind the set-up check.
- The job worktree is a sibling directory. Parallel worktrees under `<root>.cyclopsctl-worktrees/` are not touched.

## Config

`floor` gains these keys. `load_floor_config` validates them:

| Key | Rule |
|---|---|
| `issuePipeline`, `pullPipeline` | Booleans. Missing counts as false. |
| `requiredChecks` | Array of exactly one non-empty string. Default `["CodeRabbit"]`. |
| `experimentalBranch` | Non-empty string. Default `{version}-experimental`. The only placeholder is `{version}`. Other characters must match `[A-Za-z0-9._-]`. |
| `protectedBranches` | Array of non-empty branch names. Default `[]`. The detected default branch is always protected, whether or not the file lists it. |
| `maxJobTasks` | Integer from 1 to 8 inclusive. Default 8. A value above 8 fails config load. |

```json
"floor": {
  "classify": true,
  "classifyPerPoll": 10,
  "autoStartWorker": true,
  "issuePipeline": false,
  "pullPipeline": false,
  "requiredChecks": ["CodeRabbit"],
  "experimentalBranch": "{version}-experimental",
  "protectedBranches": [],
  "maxJobTasks": 8
}
```

Setup gains these questions, after `Classify new items with an agent?`:

| Question | Default | Stored as |
|---|---|---|
| `Turn approved bug issues into pull requests? [y/N]` | no | `floor.issuePipeline` |
| `Land green bug-fix pull requests on an experimental branch? [y/N]` | no | `floor.pullPipeline` |
| `Extra protected branches, comma separated []` | none | `floor.protectedBranches` |
| `Required check name [CodeRabbit]` | `CodeRabbit` | `floor.requiredChecks`. Asked only when the pull pipeline is on |
| `Experimental branch template [{version}-experimental]` | as shown | `floor.experimentalBranch`. Asked only when the pull pipeline is on. The prompt prints the resolved name |

When the pull pipeline is on, setup runs `git fetch origin --tags` before the template question. A fetch failure exits 1 and writes nothing. When it is off, setup does not fetch.

`{version}` resolves through `git tag --list`. A tag counts when the whole name matches `v?MAJOR.MINOR.PATCH` with numeric parts. The greatest tuple wins. The resolved name replaces `{version}` with `MAJOR.MINOR.PATCH` and no `v` prefix. No matching tag resolves `{version}` to `0.0.0`. A resolved name that equals a protected branch fails that land or that setup save.

## Job lock

One lock for every factory job of every kind: `try_lock` on `.cyclopsctl/factory/job`, which locks `.cyclopsctl/factory/job.lock`.

- The process that runs a job takes the lock before it writes a job file and holds it until the job reaches `pr-open` or `needs-you`. A land holds it for the land. A plan in `docs/prd-factory-05-plan.md` holds it for every module. A scout job holds it too.
- Taking the lock retries every 50 ms for at most 2 seconds, because a desk probe holds it for an instant. Still held after that: exit 1 with `A factory job is already running.` and write nothing.
- The operating system drops the lock when the process dies. There is no pid in a job file and no liveness guess.
- A job file whose `state` is not `pr-open` or `needs-you`, while nobody holds the lock, is a job whose process died. `reconcile_stale_jobs` sets each such job to `needs-you` with reason `job process ended`, copies that onto the registry item, and writes the lesson line. It runs only while its caller holds the job lock: at the start of every job process, and in the worker once per poll, where the worker takes the lock, reconciles, and releases it. The worker never runs a job in its own process.
- The desk and `load_inbox` probe the lock with `try_lock` then `release_lock`. Neither ever holds it for a job.

`take_job_lock(project_root)` in `src/cyclopsctl/factory/workspace.py` is the one function that takes it.

## Desk idle rule

A job that runs a child `cyclopsctl run` starts only when the desk could start a run itself. `desk_busy_reason(project_root) -> str | None` loads `.cyclopsctl/desk/queue.json` and applies the rule `_queue_blocks_start` in `desk_session.py` already applies: a pipeline in progress, a row or a manual run in `setup`, `running`, or `waiting`, or `checkout_busy`. That function becomes public under the name `queue_blocks_start`. A missing desk directory is idle. The reason text is `describe_checkout`'s, or `checkout is busy`.

The job process calls it after it holds the job lock. Busy: release the lock, exit 1 with that reason, write nothing.

The other direction: `DeskSession.is_busy` also returns true while another process holds the job lock, and `busy_message` returns `a factory job is running`. `s` and `g` already refuse when `is_busy` is true.

A land runs no agent and no tests. It takes the job lock and does not apply the desk idle rule.

## Job workspace

`src/cyclopsctl/factory/workspace.py`. The issue job, the plan, the docs pull request, and the scout all call it.

### Worktree

```text
git -C <repo> fetch origin <default>
git -C <repo> worktree add --no-track -b <branch> <path> origin/<default>
```

`<repo>` is the main checkout for an origin job. The base is the fetched default tip, never local `HEAD`, so the pull request holds only the job's commits. `--no-track` keeps the new branch from getting the default branch as its upstream. No later `git push` without a destination can then reach the default branch.

An existing path, or a branch name that already exists in `git show-ref`, is a refusal before the worktree step. `baseSha` is `git -C <path> rev-parse HEAD` right after the add.

The factory does not delete the branch, the worktree, or a remote head after the worktree step has succeeded. The operator removes them.

### Workspace files

Four paths in the worktree belong to cyclopsctl and must never reach a commit or leave the tree dirty:

```text
.cyclopsctl/
cyclopsctl.toml
current-handover-prompt.md
update-handover-prompt.md
```

`protect_workspace_files(worktree)` handles each path by what git says about it:

| Git state of the path | What happens |
|---|---|
| Ignored (`git check-ignore -q` exits 0) | Nothing |
| Untracked and not ignored | Append the path to `<common-git-dir>/info/exclude` when that line is absent. Worktrees share the common git dir, so the exclude covers the worktree. `info/exclude` is local and is never committed |
| Tracked | `git -C <worktree> update-index --skip-worktree <path>`. The flag lives in that worktree's own index. Git then reports no change for the path |

`.cyclopsctl/` is never tracked. It is ignored or excluded.

`restore_workspace_files(worktree)` runs after each child run. For a tracked path it runs `git update-index --no-skip-worktree <path>` and `git checkout -- <path>`. For an untracked handover file or `cyclopsctl.toml` it deletes the file. It leaves `.cyclopsctl/` in place. A later module of a plan calls `protect_workspace_files` again.

The files are written after `protect_workspace_files`:

**`cyclopsctl.toml`.** Generated. The main checkout's file is not copied. It holds only:

```toml
current_handover = "current-handover-prompt.md"
update_handover = "update-handover-prompt.md"

[verification]
command = "<verify>"

[parallel]
max_agents = 1

[memory]
review = "off"
```

There is no `project_root` key, so `run` asks nothing. The `[memory]` table is written only when the installed config accepts `review`. `docs/archive/prd-context.md` adds that key. Without it, an end-of-run context review would start an extra agent inside every job. The file lives in the worktree root, where `bootstrap --mark-cloud` writes when a plan module asks for cloud.

**`update-handover-prompt.md`.** Rendered from the bundled `workflow-update-handover-prompt.md` with the worktree as the project root, by the substitution `bootstrap --with-workflow` uses. The repository's own copy is not used. In this repository that copy names the main checkout as `--project-root`, and an agent following it would write facts into the main checkout. `docs/prd-factory-08-scout.md` passes a different template for a repository that is not a cyclopsctl project.

**`current-handover-prompt.md`.** Written by the child `bootstrap`. Before that, the file is deleted when it exists, so a tracked handover from an old task is never what the agent reads.

The PRD is not copied into the worktree. `bootstrap` receives its absolute path in the job directory.

### Verify command

`select_verify_command(project_root) -> str | None`, first hit wins:

1. `[verification] command` in the main checkout's `cyclopsctl.toml`.
2. `verification_command_from_handover` on the main checkout's `current-handover-prompt.md`.
3. The first non-empty line in `README.md` that starts with `pytest`, `python -m pytest`, `cargo test`, or `npm test`.

The command is one line of at most 200 characters. A longer or multi-line hit is skipped.

### Children

Every child is `sys.executable -m cyclopsctl …` with `cwd` the worktree. stdin is `DEVNULL`. stdout and stderr are inherited, so the run dashboard draws in the job's own console. The job process waits for the child.

`child_env()` is a copy of the job process environment with these changes:

- `load_project_env(<main checkout>)` ran in the job process first. A `CURSOR_API_KEY` that lives only in the main `.env` is therefore in the child environment. `.env` is never copied.
- Remove every name in `bridge_env_names()`, every name in `IDE_ENV_VARIABLES`, `CYCLOPSCTL_DESK_RUN_ID`, and `CYCLOPSCTL_DESK_DIR`.
- Set `CYCLOPSCTL_NO_DESK=1`. A child run in a worktree does not start a desk and does not register on one.

Bootstrap:

```text
<sys.executable> -m cyclopsctl bootstrap --from-prd <job dir>/prd.md --tag <tag> --yes --no-phases --no-mark-cloud --no-iterate --test-cmd "<verify>" --project-root <worktree>
```

The three `--no-…` flags are always on the argv of a one-bug job. They are the guarantee that no question is asked and no capability turns on. The plan PRD changes the cloud and iterate flags per module and nothing else.

Run:

```text
<sys.executable> -m cyclopsctl run --tag <tag> --cycles <count> --project-root <worktree> --composer-tier <tier> --grok-tier <tier>
```

`<count>` is the number of tasks on the tag after bootstrap. The two tiers, and `--no-fable`, follow the rule `_run_argv` in `desk_session.py` uses for a new desk row, read from the main checkout's config with the helper the desk add-row uses for its defaults. A job therefore routes models the way a desk run of the main checkout would. `[budget]` and `[resources]` from the main toml are not carried over. The child uses the built-in defaults.

### Finish checks

`finish_checks(worktree, base_sha, tag) -> str | None` runs after a child run exits 0, in this order. The first failure is the reason:

| Check | Reason |
|---|---|
| Every task on the tag has status `done` | `tasks not done <n>` |
| `restore_workspace_files`, then `git status --porcelain` is empty | `worktree is dirty after the run` |
| `git rev-list --count <base_sha>..HEAD` is at least 1 | `run produced no commit` |

### Publish

`publish_factory_branch` in `src/cyclopsctl/factory/publish.py`. From the worktree, and only when the current branch name equals the job branch:

```text
git -C <worktree> push -u <remote> HEAD:refs/heads/<branch>
gh label create cyclopsctl-factory --repo OWNER/REPO --color 5319e7 --description "Opened by cyclopsctl factory" --force
gh pr create --repo OWNER/REPO --base <default> --head <head> --title <title> --body-file <body> --label cyclopsctl-factory
```

`<remote>` is `origin` and `<head>` is the branch name for an origin job. The scout passes a fork.

A destination equal to a protected branch, or a current branch that is not the job branch, sets `needs-you` and does not push.

`--force` on `gh label create` makes the call succeed whether or not the label exists, so there is no label list to page through. When the label call fails, the pull request is created without `--label`. The branch prefix and the body marker still make the listener ignore it.

`gh pr create` prints the URL. The pull number is the last path segment when it is an integer. A create failure after a successful push sets `needs-you` with the first stderr line and leaves the remote branch.

No argv in this module is `gh pr merge`.

## Approve

```text
cyclopsctl factory approve ID [--project-root PATH]
```

`ID` is `issue:<number>` or `pull:<number>`. The command runs on every platform and needs no terminal.

The process loads the config, calls `load_project_env`, and looks up the item. It recomputes `action` with `decide_action` from the current config, and for a pull request from a fresh check fetch, and stores it. Then:

| Row | Result |
|---|---|
| Unknown id, or disposition `ignored`, `closed`, or `landed` | Exit 1. Write nothing |
| Baseline | `promote_item`. Exit 0. No job |
| `open`, no class | Exit 1 with `Not classified yet.` |
| `open`, `jobState` already set | Exit 1 with `This item already has a job.` |
| `open`, action `human` | Exit 1 with `Left for a person. The factory does not start this class.` |
| `open`, action `propose-fix` | The issue job |
| `open`, action `land-experimental` | The land |

A draft pull request prints `Draft pull requests are not landed.` A check cache other than `success` prints `Checks are <cache>.` Both exit 1 and merge nothing.

Exit codes: 0 when the job reached `pr-open`, the land pushed, or a baseline row was promoted. 1 for a refusal and for `needs-you`. 130 on Ctrl+C. The job is then stale, and the next reconcile marks it.

## Checks

One command per pull request:

```text
gh pr view NUMBER --repo OWNER/REPO --json statusCheckRollup
```

A rollup entry matches the required name when `name` equals it, or when `name` is absent and `context` equals it. The cache value is:

| Observation | Cache |
|---|---|
| Every required name has a match and each match has `conclusion` `SUCCESS` | `success` |
| A match has `conclusion` `FAILURE`, `CANCELLED`, `TIMED_OUT`, `ACTION_REQUIRED`, or `STALE` | `failure` |
| A match exists and the conclusion is anything else, including empty, `NEUTRAL`, or `SKIPPED` | `pending` |
| A required name has no match | `missing` |
| `gh` failed | `error` |

The cache fields on the item are `checks` and `checksAt`. The listener preserves them.

The desk does not call `gh`. Two callers fetch:

- The worker, after each poll, when `pullPipeline` is true, for every `open` pull request whose class is `bug` with confidence `high` and that is not a draft. It stores the cache and recomputes `action`. A success that arrives later can change `human` to `land-experimental` for that bug pull request only. It cannot change a feature to `propose-fix`.
- `approve` on a pull request, always, right before it decides.

## Issue pipeline

Job directory: `.cyclopsctl/factory/jobs/issue-<number>/`. It holds `job.json`, `prd.md`, and `pr-body.md`.

```json
{
  "version": 1,
  "kind": "issue",
  "repo": "owner/name",
  "number": 12,
  "state": "drafting",
  "branch": "factory/12-crash-on-empty-input",
  "worktree": "G:/DEV/Cyclopsctl-factory-12",
  "baseSha": null,
  "verify": "python -m pytest",
  "exitCode": null,
  "pullNumber": null,
  "reason": null
}
```

`state` moves in this order only: `drafting`, `worktree`, `bootstrapping`, `running`, `publishing`, `pr-open`. Any failure after the job file exists sets `needs-you` and `reason`, and stops the chain. Each state change is written to `job.json` and copied to the item's `jobState` through `update_registry`.

Slug is the issue title lowercased, every run of characters outside `a-z0-9` replaced with `-`, trimmed to 40 characters, then stripped of leading and trailing `-`. An empty slug is `fix`. Branch is `factory/<number>-<slug>`. Worktree path is `<parent of project root>/<project root directory name>-factory-<number>`.

### Before the job file

These run after the job lock is held and the desk idle rule has passed. Each failure is a refusal: exit 1, the message, no job file, no agent call. The operator can fix the cause and approve again.

| Check | Message |
|---|---|
| `reconcile_stale_jobs` | none |
| `CURSOR_API_KEY` is set | `No CURSOR_API_KEY.` |
| The installed SDK accepts `tools` | `The installed cursor-sdk cannot run a read-only agent.` |
| `select_verify_command` returns a command | `No test command found.` |
| `gh repo view OWNER/REPO --json defaultBranchRef,viewerPermission` succeeds | the first stderr line |
| `viewerPermission` is `ADMIN`, `MAINTAIN`, or `WRITE` | `No push access to OWNER/REPO.` |
| The branch is not protected | `Branch <name> is protected.` |
| The worktree path does not exist and the branch does not exist | `Worktree path exists.` or `Branch exists.` |
| `git fetch origin <default>` succeeds | `Fetch failed.` |

### Drafting

Write `job.json` at `drafting`. One local agent, `tools=["read", "grep", "glob", "ls"]`, `setting_sources=[]`, the Composer standard preset, timeout 300 seconds, `cwd` the main checkout. The bridge is opened with `managed_sdk_bridge` for this step and closed before any child starts.

Prompt: `src/cyclopsctl/templates/factory-issue-prd-prompt.md`. Inputs are the issue title, body, url, and the verify command. The prompt tells the model to write a one-bug PRD a local checkout can verify with that command, to include `## Non-goals`, to end with the line `Verify: <command>` copied exactly, and to keep the PRD free of a phase list, a remote-machine request, a visual pass, and a score to improve. Those words are instructions to the model. The Python gate is the guarantee.

The reply is the PRD text. Python accepts it only when all of these hold:

| Condition | Reason when it fails |
|---|---|
| The first line starts with `# ` | `first line is not a heading` |
| The text contains a line `## Non-goals` | `no Non-goals section` |
| Exactly one line starts with `Verify: `, and its entire contents are `Verify: ` plus the selected verify command | `verify command was replaced` |
| `scan_prd_text` reports phases false | `phase scan was true` |
| `scan_prd_text` reports cloud false | `cloud scan was true` |
| `scan_prd_text` reports iteration false | `iteration scan was true` |
| Length is from 200 to 20000 characters | `length <n>` |

A rejection sends one repair message that names the failed condition. For a scan condition the message also quotes the lines the scan matched, taken from the scan's evidence, so the model can reword them. A bug report can itself use the words a scan looks for, and without the quoted line the model would fail twice on the reporter's own wording. A second rejection sets `needs-you` with that condition as `reason`.

An accepted PRD is written to `<job dir>/prd.md`.

### Worktree, bootstrap, run

State `worktree`: add the worktree, store `baseSha`, `protect_workspace_files`, write the workspace files.

State `bootstrapping`: the bootstrap child with tag `factory`. A non-zero exit sets `needs-you` with reason `bootstrap exited <code>`. On exit 0, count the tasks on the `factory` tag in the worktree's task store. Zero tasks, or a count above `maxJobTasks`, sets `needs-you` with reason `task count <n>`. Do not start `run`.

State `running`: the run child. A non-zero exit sets `needs-you` with reason `run exited <code>` and stores `exitCode`. On exit 0, `finish_checks`. A reason from it sets `needs-you`.

### Publishing

State `publishing`: `publish_factory_branch`. Title is `Fix #<number>: <slug with hyphens turned into spaces>`, clipped to 70 characters. Body file:

```text
Fixes #<number>

<summary from the registry item>

Cyclopsctl-Factory-Job: <number>
```

On success store `pullNumber` on the job and on the issue item. Job state `pr-open`. Item `jobState` `pr-open`.

The next poll sees the new pull request, and the listener marks it `ignored` because of the branch prefix and the body line. The worker does not classify it.

The main checkout's `HEAD`, branch name, working tree, and `.cyclopsctl/tasks/` current tag are not written by this pipeline. `git fetch` and `git worktree add` add refs to the shared repository and do not move the main checkout.

## Pull pipeline

`approve` on `land-experimental`, when the fresh check cache is `success` and the item is not a draft. The land holds the job lock.

Resolve the experimental branch from the template. Fetch:

```text
git fetch origin --tags
git fetch origin <default>
git fetch origin +refs/pull/<number>/head:refs/factory/pr-<number>
```

A non-zero fetch prints the error, exits 1, and does not merge. The item disposition stays `open`.

When `refs/remotes/origin/<experimental>` does not exist after the fetch, create it from the fetched default tip:

```text
git push origin <default-sha>:refs/heads/<experimental>
```

Refuse that push when `<experimental>` is protected. `<default-sha>` is `git rev-parse refs/remotes/origin/<default>`.

Land in a temporary worktree, never in the main checkout:

```text
git worktree add --detach <parent>/<dirname>-factory-land-<number> origin/<experimental>
git -C <tmp> merge --no-ff --no-edit refs/factory/pr-<number>
git -C <tmp> push origin HEAD:refs/heads/<experimental>
git worktree remove <tmp>
```

A merge failure runs `git -C <tmp> merge --abort`, then `git worktree remove --force <tmp>`, and sets `reason` on a job file `.cyclopsctl/factory/jobs/pull-<number>/job.json` to `merge conflict`. Disposition stays `open`. No push.

A successful push sets the item disposition to `landed`, `landedSha` to the new experimental SHA, and `landedBranch` to the experimental name. Then:

```text
gh pr comment <number> --repo OWNER/REPO --body "Landed onto <experimental> by cyclopsctl factory. This pull request stays open."
```

A comment failure after a successful push still leaves disposition `landed` and stores `reason` `comment failed`. The land does not call `gh pr merge`.

## Lesson record

A local log of how jobs ended. It exists so a person can see a failure that keeps happening. It changes nothing the factory does next.

### File

`.cyclopsctl/factory/lessons.jsonl`. One JSON object per line. Python appends. No agent writes it. No prompt template is given the file.

```json
{"version":1,"subject":"issue-12","signal":"run-exited","detail":"run exited 1","at":"2026-12-03T22:00:00Z"}
```

| Field | Rule |
|---|---|
| `version` | Integer `1`. Any other version is skipped on read. |
| `subject` | `issue-<number>`, `pull-<number>`, `plan-<id>`, or `scout-<owner>/<repo>#<number>`. The scout form carries the repository, because issue numbers repeat across repositories. |
| `signal` | One value from the table below. |
| `detail` | The stored `reason`, clipped to 300 characters, or JSON `null` when the signal is `pr-open` or `landed`. |
| `at` | UTC time, seconds, suffix `Z`. Tests inject the clock. |

The writer looks up the reason:

| Stored reason | `signal` |
|---|---|
| state is `pr-open` and `reason` is null | `pr-open` |
| disposition is `landed` and `reason` is null | `landed` |
| `job process ended` | `job-ended` |
| starts with `bootstrap exited ` | `bootstrap-exited` |
| starts with `task count ` | `task-count` |
| starts with `run exited ` | `run-exited` |
| starts with `tasks not done ` | `tasks-not-done` |
| `run produced no commit` | `no-commit` |
| `worktree is dirty after the run` | `dirty-worktree` |
| `merge conflict` | `merge-conflict` |
| `comment failed` | `comment-failed` |
| `verify command was replaced` | `verify-replaced` |
| `iteration scan was true` | `iteration-scan` |
| anything else | `other` |

`detail` for `other` is still the raw reason, clipped to 300 characters.

### When a line is written

One line, and only on these transitions:

- A job's state becomes `pr-open` or `needs-you`.
- A land sets disposition `landed`, or writes a pull-job `reason`.
- A plan's state becomes `pr-open` or `needs-you`. `docs/prd-factory-05-plan.md` calls this writer.

A refusal before the job file writes no line. A second call with the same `subject` and `signal` appends nothing.

The append takes `try_lock` on `.cyclopsctl/factory/lessons`. When the lock is busy, the job transition still stands, the file is unchanged, and the process prints `Lesson was not recorded.` A missing directory is created before the append.

A passing job stores `pr-open` or `landed`. That line does not change a prompt, a rule file, `config.json`, the next classification, or the next approve decision.

### What a repeat does

Lines with the same `signal` are counted. Signals `pr-open`, `landed`, and `other` are stored and are not counted.

When a counted signal has two or more lines, the factory pane's detail block shows one line: `Repeated: <signal> (<count>)`. The signal is the one with the highest count. A tie uses the signal name, ascending. The line is not written to GitHub, the registry, a PRD, or a prompt.

The count does not start a job, open a pull request, retry `needs-you`, or draft a plan.

There is no `helped` or `hurt` field. The factory runs one child per job. One exit code cannot say an alternate patch would have been better.

### Command

```text
cyclopsctl factory lessons [--project-root PATH] [--format json|plain]
```

No lock, no `gh`, no agent, no API key. Plain text is the default.

| Case | Result |
|---|---|
| File missing | Exit 0. Print `No lessons.` |
| Plain, file present | One line per kept record: `<at> <subject> <signal>`. Then one `Repeated: <signal> (<count>)` per counted signal whose count is at least 2, signal name ascending. A skipped line adds a final `skipped <n>`. |
| `--format json` | One object: `version` 1, `records` (kept objects), `repeated` (`signal`, `count`), `skipped` (integer). |
| A line that is not JSON, not an object, or not version 1 | Skip that line. Exit 0. |

## Desk

`load_inbox` gains the job view: it reads the job files, probes the job lock, and reads the lesson counts. A job whose state is not final while the lock is free is shown as `ended`.

The status line gains the job when one holds the lock:

```text
Factory  owner/name  worker running  next poll 3h12m  open 2  baseline 14  job issue #12 running
```

The state column of a row shows its `jobState`. The detail block gains the cached check line for a pull request, the job's `reason`, the pull number, and the `Repeated:` line.

`y` with factory focus:

| Row | Result |
|---|---|
| Baseline | `promote_item`, as in the floor phase |
| No class | `Not classified yet.` |
| `jobState` set | `This item already has a job.` |
| Action `human` | `Left for a person. The factory does not start this class.` |
| Action `propose-fix` or `land-experimental`, and the job lock is held | `A factory job is already running.` |
| Action `propose-fix`, and the session is busy | The session's busy message |
| Action `propose-fix` or `land-experimental` otherwise | Spawn `approve` and do not wait |

The checks in that table are a read of files the desk already loaded. The `approve` process repeats every one of them under the job lock.

```text
<sys.executable> -m cyclopsctl factory approve <ID> --project-root <project-root>
```

On Windows the child gets its own console with `new_console_popen_kwargs()`. Its environment is the desk's without `IDE_ENV_VARIABLES`, the bridge variables, `CYCLOPSCTL_DESK_RUN_ID`, and `CYCLOPSCTL_DESK_DIR`, plus `CYCLOPSCTL_OWN_CONSOLE=1`, so the window waits for Enter after the job ends and the operator can read the outcome. The bootstrap and run children draw in that same window.

The footer key line for factory focus says `y approve` in place of `y promote`.

## Modules

| Piece | Role |
|---|---|
| `src/cyclopsctl/factory/config.py` | The new `floor` keys, `{version}` resolution |
| `src/cyclopsctl/factory/setup.py` | The new questions |
| `src/cyclopsctl/factory/workspace.py` | `take_job_lock`, `reconcile_stale_jobs`, `desk_busy_reason`, worktree, workspace files, `select_verify_command`, `child_env`, child argv, `finish_checks` |
| `src/cyclopsctl/factory/publish.py` | `publish_factory_branch` |
| `src/cyclopsctl/factory/checks.py` | `statusCheckRollup` cache |
| `src/cyclopsctl/factory/issue_job.py` | Pre-checks, PRD gate, the state chain |
| `src/cyclopsctl/factory/land.py` | Experimental branch create and temporary-worktree merge |
| `src/cyclopsctl/factory/lessons.py` | Writer, reader, counts |
| `src/cyclopsctl/factory/approve.py` | The approve table |
| `src/cyclopsctl/factory/work.py` | Check refresh and stale-job reconcile after each poll |
| `src/cyclopsctl/factory/inbox.py` | Job view, lesson counts |
| `src/cyclopsctl/templates/factory-issue-prd-prompt.md` | Issue PRD prompt |
| `src/cyclopsctl/desk_session.py` | `queue_blocks_start` made public, `is_busy` and the job lock, the approve spawn |
| `src/cyclopsctl/desk_tui.py` | `y` table, job in the status line, detail lines |
| `src/cyclopsctl/cli.py` | `factory approve`, `factory lessons` |

`issue_job.py` imports `cursor_sdk` only inside the function that creates the drafting agent. `workspace.py`, `publish.py`, `land.py`, `lessons.py`, and `checks.py` import no SDK.

## Tests

Pytest. No network, no real `gh`, no real agent, no console window. Git tests that need a repository use a temporary repo with a local bare repository as `origin`. Child starts are injected.

`tests/test_factory_config.py`

- A config with no pipeline keys loads with both pipelines false.
- `maxJobTasks` 9 fails load. `requiredChecks` of length 2 fails load.
- `{version}` with tags `v0.3.5`, `v0.3.6`, and `v0.3.6-rc1` resolves to `0.3.6-experimental`. `v0.3.6-rc1` does not count. No tags resolve to `0.0.0-experimental`.
- A resolved experimental name equal to a protected branch fails.

`tests/test_factory_setup.py`

- Answering `y` to the issue pipeline stores `issuePipeline` true. Accepting defaults stores both pipelines false.
- Pull pipeline on with a failing tag fetch writes no file.
- The check and template questions are not asked when the pull pipeline is off.

`tests/test_factory_workspace.py`

- The worktree argv is `worktree add --no-track -b <branch> <path> origin/<default>`, after a fetch of the default branch. In a temporary repo whose local `HEAD` is one commit ahead of `origin/<default>`, the new worktree's `HEAD` is the origin tip.
- The new branch has no upstream.
- In a repo that tracks `current-handover-prompt.md`, the file is replaced, `git status --porcelain` in the worktree is empty while the flag is set, and `restore_workspace_files` leaves the tracked content and an empty status.
- In a repo that ignores nothing, `.cyclopsctl/`, `cyclopsctl.toml`, and both handover names are in `<common-git-dir>/info/exclude` once each, including after a second call.
- The generated `cyclopsctl.toml` has no `project_root`, holds the verify command, and holds `max_agents = 1`. Loading it through `build_run_config` with `--project-root <worktree>` succeeds while the input function raises if called.
- The `[memory]` table is written when the config module accepts `review`, and is absent when it does not.
- The rendered update handover names the worktree path and does not contain the main checkout path.
- `select_verify_command` prefers the toml, then the handover block, then the README line, and returns `None` when none exists.
- `child_env` omits one name from `bridge_env_names()`, `CYCLOPSCTL_DESK_RUN_ID`, and `TERM_PROGRAM` when the parent has them, and sets `CYCLOPSCTL_NO_DESK=1`. A key present only in the main `.env` is in the result.
- The bootstrap argv contains `--no-phases`, `--no-mark-cloud`, `--no-iterate`, `--yes`, and the absolute PRD path. The run argv contains `--cycles <count>` and both tier flags.
- `finish_checks` returns `tasks not done 1` when one task is `pending`, `worktree is dirty after the run` when a file is left modified, and `run produced no commit` when `HEAD` equals the base.
- `take_job_lock` held from a second thread makes a second take fail after the injected 2 seconds. A lock released after 300 ms is taken.
- `reconcile_stale_jobs` sets a `running` job to `needs-you` with reason `job process ended`. It is not called without the lock: the function asserts the lock is held.
- `desk_busy_reason` is `None` with no desk directory, and a string when a queue row is `running`.

`tests/test_factory_approve.py`

- A baseline id promotes and creates no job directory.
- Action `human` exits 1 and leaves the registry unchanged.
- A held job lock exits 1 with `A factory job is already running.` and creates no job directory.
- A busy desk exits 1 with the desk's reason and creates no job directory.
- An item whose `jobState` is `needs-you` exits 1 with `This item already has a job.`
- A feature item stored as `propose-fix` by hand is recomputed to `human` and refused.

`tests/test_factory_checks.py`

- Rollup `conclusion` `SUCCESS` is `success`. `NEUTRAL` and `SKIPPED` are `pending`. A missing name is `missing`. `FAILURE` is `failure`.
- The worker refreshes checks for a high-confidence bug pull request and not for a feature pull request, and not at all when the pull pipeline is off.

`tests/test_factory_issue_job.py`

- A missing verify command, a missing API key, and `viewerPermission` `READ` each exit 1, call no agent, and write no job file.
- A PRD whose `scan_prd_text` cloud signal is true is rejected and repaired once. The repair message contains the matched line. The second still-bad reply sets `needs-you` and does not call `git worktree`.
- A drafted PRD whose `Verify:` line is `pytest` while the selected command was `python -m pytest` is repaired once. The second mismatch sets `needs-you` with reason `verify command was replaced` and does not call `git worktree`. A PRD with two `Verify:` lines fails the same condition.
- A drafted PRD whose scan iteration signal is true is repaired once. The second still-true reply sets `needs-you` with reason `iteration scan was true`.
- Bootstrap exit 2 sets `needs-you` with reason `bootstrap exited 2` and does not start `run`. A task count of 9 sets `task count 9`.
- A run child whose worktree has no new commit sets `needs-you` and does not call `gh pr create`.
- The publish push argv uses `HEAD:refs/heads/factory/<number>-<slug>` and never the default branch as the destination. No argv is `gh pr merge`.
- A failing `gh label create` still creates the pull request, without `--label`.
- A successful injected publish writes a body file that contains the line `Cyclopsctl-Factory-Job: <number>`, and the following `apply_snapshot` marks that pull request `ignored`.
- After the whole injected chain, the main temp repo's `HEAD`, branch, `git status --porcelain`, and current tag file are unchanged.
- The drafting bridge context has exited before the bootstrap starter is called.

`tests/test_factory_land.py`

- A draft does not fetch.
- Check cache `failure` does not fetch.
- The merge `git -C` is the temporary worktree. The main repo `HEAD` is unchanged.
- A conflict stub does not call `git push` and removes the temporary worktree.
- The successful path's push destination is the experimental branch, and no argv is `gh pr merge`.
- The comment body contains the experimental branch name and the words `stays open`.
- A land takes the job lock and does not call `desk_busy_reason`.

`tests/test_factory_lessons.py`

- The first `needs-you` with reason `run exited 1` appends `run-exited` and `detail` `run exited 1`.
- A second append for the same subject and signal leaves the file one line long.
- Two issue subjects with `run-exited` make plain output contain `Repeated: run-exited (2)`.
- A `pr-open` line has `detail` null and does not appear in `repeated`.
- A reason `push rejected: protected` stores signal `other` and does not appear in `repeated`.
- A non-JSON line increments `skipped` and the following valid line is kept.
- A held lessons lock leaves the job `pr-open` and leaves the file unchanged.
- `factory lessons` argv does not call the injected `gh` runner or the agent factory.
- The classify prompt and the issue PRD prompt, built with a lessons file present, do not contain a line from it.

`tests/test_factory_desk_pane.py`

- `y` on a `propose-fix` row spawns `factory approve issue:<n>` with `CYCLOPSCTL_OWN_CONSOLE=1` and without `CYCLOPSCTL_DESK_RUN_ID`.
- `y` on a `propose-fix` row while the job lock is held from another thread spawns nothing and shows `A factory job is already running.`
- `s` with queue focus while the job lock is held shows `a factory job is running` and does not call `start_all_queued`.
- A job lock check that raises reports not busy, and `s` still starts the queue.
- A `running` job file with the lock free renders `ended`.

`tests/test_factory_cli.py`

- `factory approve` and `factory lessons` are not rewritten to `launch`.

## Acceptance

```bash
python -m pytest tests/test_factory_config.py tests/test_factory_setup.py tests/test_factory_workspace.py tests/test_factory_approve.py tests/test_factory_checks.py tests/test_factory_issue_job.py tests/test_factory_land.py tests/test_factory_lessons.py tests/test_factory_desk_pane.py tests/test_factory_cli.py
```

`python -m pytest` passes. The existing desk tests pass without edits.

Manual, once, not part of the agent test budget, only when an operator wants to spend a real agent run: turn the issue pipeline on in setup, promote one bug issue they are willing to see turned into a pull request, press `y`, and confirm the new pull request's head branch starts with `factory/`, its body contains `Cyclopsctl-Factory-Job:`, its commits are only the job's, and the default branch on the remote did not move. `git status` in the main checkout is what it was before.

## Documentation

Update in the same phase:

- `docs/cli/factory-jobs.md` — the approve rules, the job lock, the desk idle rule, the job workspace, the issue job, the experimental land, and the lesson record. One line in `docs/index.md` under CLI.
- `docs/cli/factory-floor.md` — the new setup questions and the `y` table.
- `docs/runtime/pipeline-desk.md` — `s` and `g` refuse while a factory job runs.
- The README command list: one line for `cyclopsctl factory approve`.
- Both operator skills. State that approve is required, self pull requests stay ignored, and a land never merges the GitHub pull request.

The phase-PRD bullet for this file is already in `docs/index.md`. Do not add a second one.

State in that doc: one factory job runs at a time and never beside a desk run, a feature stays with a person, the experimental branch is the only branch a land pushes, and a job's worktree is cut from the fetched default branch.
