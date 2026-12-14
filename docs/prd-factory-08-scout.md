# PRD: Factory scout

Build order step **9**. Launch this tag after `docs/prd-factory-03-jobs.md` is done. It does not wait for talk, plan, studio, or reports. The order is the Build order list in `docs/index.md`.

## Overview

The scout watches a configured list of other GitHub repositories with the `gh` CLI already logged in on the machine. Cyclopsctl stays the running project. The scout looks for a new issue that has a repro, states expected and actual behavior, and has no open pull request yet.

A first poll of a repository stores a baseline time and alerts nothing. A later poll stores a candidate that passes every code gate, then classifies it with the factory's classify prompt. Python decides. Only a high-confidence bug is shown. It appears as a row in the desk's factory pane. Nothing is cloned, nothing is forked, and no pull request is opened, until a person approves the row or `scout.autoApprove` is true.

Approve starts the issue pipeline for that repository: one short PRD, one `factory/` branch, at most eight tasks, one pull request onto that repository's default branch. When the operator cannot push to that repository, the branch goes to the operator's fork and the pull request comes from there. The default branch is never the push destination. This checkout's branch, `HEAD`, and task-store tag stay put.

This document is a **phase PRD**. It does not replace `docs/archive/prd.md`. Implement it with `cyclopsctl launch --prd docs/prd-factory-08-scout.md` on a new tag. The `gh` runner, `self_ignore_reason`, the worker, the classify prompt, the factory pane, the job lock, the job workspace, and `publish_factory_branch` already exist. This PRD adds the watch list, the candidate store, the pane rows, and the foreign-repository entry of the issue job.

## Problem

What the earlier phases do:

- The worker polls the origin of this checkout and writes `.cyclopsctl/factory/registry.json`. A registry whose `repo` is not that origin is an error. The cap is 200 issues and 200 pull requests.
- `approve` on a `propose-fix` row starts one issue job in a worktree of this checkout. It refuses when `viewerPermission` is not `WRITE`, `MAINTAIN`, or `ADMIN`.
- One job lock covers every job. A job does not run beside a desk run.
- A new issue on another repository stays on GitHub until a person pastes it into a PRD.

A popular repository's open list is larger than 200 and is full of old tickets. Listing that backlog is the wrong poll. The scout's job is the issue that opened after the baseline and has no pull request yet.

An earlier draft pushed the job branch to the watched repository itself. The example repository in its own config is one the operator cannot push to, so the push would fail with a permission error after the whole agent run was paid for. That draft also ran its own poll loop and its own lock beside the worker, and drew its own banner beside the factory pane.

## Goals

- The worker polls each configured repository on the scout interval. The first poll of a repository writes `baselineAt` and no candidates.
- A later issue becomes a pane row only when every code gate below passes and Python's class is `bug` with confidence `high`.
- The row shows the repository, the number, the title, and that it is waiting. Its detail block shows the body, the pass reasons, the configured verify command, and the link.
- `y` on that row starts one issue job for that repository. `n` stores the rejection. The same number is not shown again.
- Push access and the fork are settled before any agent runs.
- One factory job at a time, and never beside a desk run, whichever surface started it.
- `scout.autoApprove` defaults to false. When true, it may start that same issue job only for a candidate that already passed every gate in this PRD.
- Tests inject `gh`, `git`, the agent, and the process starter. No network, no real `gh`, no Cursor API key.

## Non-goals

- Writing `.cyclopsctl/factory/registry.json` or `.cyclopsctl/factory/events.jsonl` for a watched repository. The listener keeps that registry for the origin.
- Putting a candidate into `.cyclopsctl/desk/queue.json`. `s` and `g` do not start one.
- A pull request as a candidate. Landing onto an experimental branch. The plan gate, and the `m` key, on a scout row.
- Cloning, fetching, forking, or opening a worktree before approve. `autoApprove` true is the only path that starts the job without `y`.
- Commenting on GitHub. `docs/prd-factory-04-talk.md` does not comment on a candidate.
- Retrying a job in `needs-you`, or offering that number for approval again.
- Starting work on a feature, a question, a security item, a low-confidence bug, an enhancement, or a design note. There is no override key.
- A candidate that already has an open pull request mentioning that issue number.
- Treating the first snapshot as a pile of old issues.
- More than five repositories, more than eight tasks, or more than one pull request for one candidate.
- Pushing the target default branch, pushing this checkout's default branch, or moving this checkout's `HEAD`, branch, or task-store tag.
- Copying this checkout's `cyclopsctl.toml` or `.env` into the job worktree.
- Reading `.cyclopsctl/factory/lessons.jsonl`. Rewriting prompt templates, `ai-context.md`, `.cursor/rules`, or `.cyclopsctl/factory/config.json` because a job reached `pr-open` or `needs-you`. The scout job writes its one lesson line and nothing reads it back.
- Adding the factory label to a pull request on a repository the operator cannot label.
- A setup question. A person edits the `scout` object in the config file.

## Rollout safety

- An absent `scout` object, or an empty `repos` list, means the scout is off. Finishing this phase therefore polls nothing new, shows no new row, and changes no worker step.
- The scout modules are imported only when `scout.repos` is non-empty. The worker and the pane check that with the config they already hold.
- No orchestrator module is edited.
- A scout job runs another repository's tests on this machine. That starts only after `y`, or after the operator has set `autoApprove` true by hand. See Auto-approve.

## Terms

- **Baseline:** the UTC time stored for one repository on its first successful poll. An issue with `createdAt` less than or equal to that time is not a candidate. The first poll does not fetch issue bodies.
- **Candidate:** one issue recorded in `scout.json`. It is not a factory job and not a desk queue row until approve starts the job.
- **Waiting:** a candidate that passed every code gate and classification, and has not been approved, rejected, or taken.
- **Taken:** an open pull request whose title or body mentions that issue number. Stored so the pane does not show it.
- **Verify command:** the one line configured for that repository. It is the test command the issue job hands to the PRD prompt and writes into the worktree's generated `cyclopsctl.toml`.

## Config

Path: `.cyclopsctl/factory/config.json`, version `1`. The scout never creates the file. A missing file, a missing `scout` object, or `scout.repos` of length 0 means the scout is off.

The listener ignores unknown top-level keys. Setup already copies a top-level `scout` object onto the document it writes.

```json
{
  "version": 1,
  "scout": {
    "intervalSeconds": 43200,
    "autoApprove": false,
    "repos": [
      {
        "name": "PowerShell/PowerShell",
        "verify": "the one command you accept as proof"
      }
    ]
  }
}
```

| Key | Rule |
|---|---|
| `scout` | Object. Missing means off. |
| `intervalSeconds` | Integer >= 3600. Default 43200. |
| `autoApprove` | Boolean. Default false. Missing means false. |
| `repos` | Array, length 0 to 5. Length 0 means off. |
| `repos[].name` | `owner/name`. Each segment matches `[A-Za-z0-9_.-]+`. No URL, no host, no `.git` suffix. Duplicate names fail the load. A name equal to this checkout's origin fails the load. |
| `repos[].verify` | One line, 1 to 200 characters, no newline. Required. |
| Any other key inside `scout` or inside a repo object | Load error that names the key. |

A scout load error does not stop the worker. The worker stores the message as `lastError`, keeps polling the origin, and runs no scout step.

`listen.ignoreAuthors`, `listen.ignoreSelf`, and the authenticated login feed `self_ignore_reason`. The scout does not read `floor.issuePipeline`.

## Commands

`factory` stays a `_KNOWN_COMMANDS` entry. `cyclopsctl factory scout` must not be rewritten to `launch`.

```text
cyclopsctl factory scout --once [--project-root PATH]
cyclopsctl factory scout status [--project-root PATH] [--format json|plain]
cyclopsctl factory scout approve OWNER/REPO NUMBER [--project-root PATH]
cyclopsctl factory scout reject OWNER/REPO NUMBER [--project-root PATH]
cyclopsctl factory scout promote OWNER/REPO NUMBER [--project-root PATH]
```

`OWNER/REPO` is the same shape as `repos[].name` and must be one of the configured names. `NUMBER` is an integer > 0.

| Invocation | Behavior |
|---|---|
| `scout --once` | One scout poll of each configured repository, then classification inside the cap, then exit. It takes the listener lock for that time, because the worker is the only poller. With a worker running it exits 1 with `factory listener already running` and the line `Press r on the desk to poll now.` Scout off prints `Scout is off.` and exits 0. |
| `status` | No lock, no `gh`, no agent. Plain text is the default. Missing file prints `No scout.` and exits 0. |
| `approve` | Start the issue job when the candidate is `waiting`. |
| `reject` | Store `rejected` for that number. |
| `promote` | Fetch that one issue, skip the baseline check, run every other gate. Do not start the job. |

There is no `factory scout` loop of its own. The worker is the loop.

### Exit codes

| Code | When |
|---|---|
| 0 | `--once` finished. `status` ran. `reject` stored the rejection. `promote` stored a candidate or left an already-decided number unchanged. `approve` reached `pr-open`. |
| 1 | `gh` missing, auth failed, bad config, usage error, lock held, repository not in the list, `approve` refused, `approve` ended `needs-you`, `promote` of a closed, missing, or `rejected` issue. |
| 130 | Ctrl+C. During `approve` the job is then stale, and the next reconcile marks it. |

`approve`, `promote`, and `--once` call `load_project_env` on this checkout. `status` and `reject` do not.

## Store

`src/cyclopsctl/factory/scout_store.py`. No SDK, no `gh`.

`update_scout(project_root, mutate, *, now)` is the only writer of `scout.json` and `scout.jsonl`. It takes `try_lock` on `.cyclopsctl/factory/scout`, retrying every 50 ms for at most 5 seconds, then raises `ScoutBusy`. It loads the file, calls `mutate`, writes with `write_atomic`, appends the returned log lines, and releases. The lock is held for that read-modify-write only. A nested call raises `RuntimeError`. Readers take no lock.

No caller holds the lock across a `gh` call, an agent call, or a clone. The poll fetches first and writes after.

### `scout.json`

`.cyclopsctl/factory/scout.json`, version `1`. A missing file is an empty document. Invalid JSON, a non-object, or `version` other than 1 is a load error that does not overwrite the file.

```json
{
  "version": 1,
  "repos": {
    "PowerShell/PowerShell": {
      "baselineAt": "2026-12-07T16:00:00Z",
      "lastPollAt": "2026-12-08T04:00:00Z",
      "truncated": false,
      "candidates": [
        {
          "number": 12,
          "title": "Empty input crashes the parser",
          "url": "https://github.com/PowerShell/PowerShell/issues/12",
          "body": "",
          "bodyTruncated": false,
          "author": "octocat",
          "createdAt": "2026-12-08T01:00:00Z",
          "status": "waiting",
          "class": "bug",
          "confidence": "high",
          "summary": "Empty input crashes the parser.",
          "reasons": ["created after baseline", "repro", "expected", "actual", "no open pull request", "bug high"],
          "verify": "the one command you accept as proof",
          "pullNumber": null,
          "jobState": null,
          "reason": null,
          "passedAt": "2026-12-08T04:00:00Z"
        }
      ]
    }
  }
}
```

| Status | Pane | Next poll |
|---|---|---|
| `pending` | hidden | classify, inside the cap of three |
| `waiting` | row | keep, unless the issue is absent from a non-truncated open list, which sets `gone` |
| `dropped`, `ignored`, `taken`, `rejected`, `gone`, `dismissed` | hidden | do not classify and do not show |
| `approved` | row, with its job state | keep |
| `needs-you` | row, with the reason | keep. It is not retried |

A second poll does not delete a hidden candidate. `rejected` stays rejected.

An `approved` row whose job reached `pr-open`, and a `needs-you` row, stay until the operator presses `n` on them. That sets `dismissed`. Without it the operator would never see that a job failed, and finished rows would pile up.

### `scout.jsonl`

Append-only `.cyclopsctl/factory/scout.jsonl`. One JSON object per line, UTF-8, newline terminated, appended under the same lock after the `scout.json` write.

```json
{"version":1,"at":"2026-12-08T04:00:00Z","type":"passed","repo":"PowerShell/PowerShell","number":12,"title":"Empty input crashes the parser","url":"https://github.com/PowerShell/PowerShell/issues/12","reasons":["created after baseline","repro","expected","actual","no open pull request","bug high"]}
```

| `type` | When |
|---|---|
| `baseline` | First poll stored `baselineAt`. No `number`. |
| `passed` | Status became `waiting`. |
| `taken` | Includes `pullNumber`. |
| `dropped`, `ignored` | Stored and not shown. `reason` is the class line or the self-filter reason. |
| `rejected`, `approved` | `n` or `y`, or the auto-approve child. |
| `dismissed` | `n` on a finished row. |
| `promoted` | `promote` stored a new `pending` or `waiting` row. |
| `error` | `message` is one line, newlines replaced by spaces, clipped to 300 characters. No `number` required. |

`status` prints, for each repository, `baselineAt`, then one line per `waiting` candidate: `OWNER/REPO #NUMBER TITLE`. Then the hidden counts. `--format json` prints the document.

## Worker steps

The worker loop gains three steps when the scout is on. They sit after the origin poll and after the origin classification step, so the origin is never starved.

| Condition | Step |
|---|---|
| The scout deadline has passed, or the origin poll that just ran was asked for by `poll.request` | One scout poll of every configured repository. Set the scout deadline to now plus `scout.intervalSeconds`. Reset each repository's classification budget to three. |
| A `pending` candidate exists in a repository whose budget is above zero | Classify one. Subtract one from that budget. |
| `autoApprove` is true, a `waiting` candidate exists, no `pending` candidate can still be classified, and no approve child was spawned since the last scout poll | Spawn one approve child. See Auto-approve. |

The first scout poll of a new worker is due at once.

## Poll

Login is the registry `login` the listener stored. A missing registry makes the scout poll wait for the next origin poll.

Repositories are polled in listed order. For one repository:

1. When `baselineAt` is absent, set it to the clock's UTC time, seconds, suffix `Z`. Append a `baseline` line. Do not call `gh issue list`. Do not write candidates.
2. When `baselineAt` is present, fetch:

```text
gh issue list --repo OWNER/REPO --state open --limit 20 --search "created:>=YYYY-MM-DD" --json number,title,body,author,createdAt,updatedAt,labels,url
```

`YYYY-MM-DD` is the UTC calendar date of `baselineAt`. GitHub's date search is day granularity. Python then drops a row whose `createdAt` is less than or equal to `baselineAt`.

The limit 20 is fixed. It is not `listen.openLimit`. When the returned list length is 20, that repository's poll is `truncated`. A truncated poll still runs the gates on the rows it has. It does not mark a stored candidate `gone`.

A non-zero `gh` exit or invalid JSON appends an `error` line for that repository, leaves its candidates unchanged, and continues with the next repository.

Each kept row uses the listener's field rules: `author` is `author.login`, `body` is the first 20000 characters, `bodyTruncated` is true when the source was longer, `labels` is the sorted name list. A missing or non-integer `number` fails that repository's poll the same way invalid JSON does.

## Code gates

`gates(row, login, ignore_authors, ignore_self, pulls) -> outcome` is pure. No I/O. The pull-request list is fetched only after the body gate passes, one issue at a time:

```text
gh pr list --repo OWNER/REPO --state open --search "NUMBER" --limit 20 --json number,title,body
```

A `gh` failure, or a returned list of length 20, appends an `error` line and leaves that issue unstored. It is retried on the next poll. It is not `taken` and not `waiting`.

| Order | Outcome | Rule |
|---|---|---|
| 1 | `ignored` | `self_ignore_reason` returns `author`, `label`, or `body`. The branch rule does not apply to an issue. The four match rows stay the whole filter. |
| 2 | skip | The body fails the repro rule below. The number is not stored, so a later edit of the body can pass. |
| 3 | `taken` | An open pull request's title or body contains `#NUMBER` as its own token: not preceded by a letter or digit, and not followed by a digit. `#12` does not match issue 123. Store `pullNumber`. |
| 4 | classify | Every gate above passed. Store the row `pending`. |

The repro rule passes only when all three hold:

- The body, after stripping leading and trailing whitespace, is at least 80 characters.
- A line is a fenced-block opener (the line starts with `` ``` ``), or a line matches `^(#{1,6}\s*)?(steps to reproduce|repro|reproduction|to reproduce)\b` with case ignored.
- The body matches `\bexpected\b` and `\bactual\b`, case ignored.

An enhancement, a question, or a design note that happens to contain those words can pass this rule. Classification is the next gate. The code rule is what runs before any agent starts.

## Classification

Use the factory classifier unchanged: prompt `src/cyclopsctl/templates/factory-classify-prompt.md`, read-only tools, empty `setting_sources`, Composer standard preset, timeout 180 seconds, one repair, then `unclear` / `low` / `classifier reply was not valid JSON`. `cwd` is this checkout. The target repository is not cloned for the call.

At most three calls per repository per scout poll. Pending candidates go lowest issue number first. A row past the cap stays `pending` with its body and is not shown.

No API key, or an SDK without `tools`: do not call the agent. Leave those rows `pending`. `worker.json` already says `needs key` or `needs sdk`.

Python sets the status and ignores any `action` field on the model object:

| Condition | Status |
|---|---|
| class `bug`, confidence `high` | `waiting` |
| anything else | `dropped` |

`dropped` stores `class`, `confidence`, `summary`, and `reason` `class <class> <confidence>`. It is not shown and is not classified again.

`floor.issuePipeline` is not an input. A high-confidence bug becomes `waiting` while the origin issue pipeline is off.

## Pane

`load_inbox` adds the `waiting`, `approved`, and `needs-you` candidates through `scout_store`, oldest `passedAt` first, after the origin rows. The pane does not call `gh`.

A scout row shows kind `scout`, `OWNER/REPO#NUMBER` in the number column, the title, class `bug`, action `propose-fix`, and state `waiting`, the job state, or `needs-you`.

With queue focus, the factory status line gains `scout waiting <n>` when `n` is above zero.

| Key | On a scout row |
|---|---|
| Enter | Detail: url, verify command, the reason list, the job reason when there is one, and the first 20 lines of the stored body |
| `y` | `waiting`: spawn the approve command in its own console, as the approve spawn does, and do not wait. Any other status: `This candidate already has a job.` |
| `n` | `waiting`: `reject_candidate` on the session thread. `needs-you`, or `approved` with job state `pr-open`: `dismiss_candidate`. `approved` with a job still running: nothing |
| `m`, `p` | `Not available for a scout row.` |

The approve process is the authority. It repeats every check.

```text
<sys.executable> -m cyclopsctl factory scout approve OWNER/REPO NUMBER --project-root <project-root>
```

## Approve

In order. Each row before the job file is a refusal: exit 1, the message, no job file, the candidate stays `waiting`.

| Check | Message |
|---|---|
| Repository configured, number stored, status `waiting` | `Not a waiting candidate.` |
| `take_job_lock` | `A factory job is already running.` |
| `desk_busy_reason` | that reason |
| `reconcile_stale_jobs`, which this phase extends to `jobs/scout/` and to the candidate | none |
| `CURSOR_API_KEY`, and the SDK accepts `tools` | the issue job's messages |
| `gh repo view OWNER/REPO --json defaultBranchRef,viewerPermission` | the first stderr line |
| Push target. See below | the message there |
| The worktree path is free, and the branch does not exist in an existing clone | `Worktree path exists.` or `Branch exists.` |
| Clone or fetch. See below | `Clone failed.`, `Clone path is not OWNER/REPO.`, or `Fetch failed.` |

Then set the candidate `approved`, append `approved`, write the job file at `drafting`, and run the job. The lock is held to the end.

### Push target

Decided before any agent runs.

| `viewerPermission` | Push remote | Pull request head | Label |
|---|---|---|---|
| `ADMIN`, `MAINTAIN`, or `WRITE` | `origin` of the clone | `<branch>` | yes |
| anything else | `fork` | `<login>:<branch>` | no |

For the fork row:

```text
gh repo fork OWNER/REPO --clone=false --default-branch-only
gh repo view LOGIN/REPO --json isFork,parent
```

`gh repo fork` succeeds when the fork already exists. The second call must show `isFork` true and a `parent` whose owner and name are `OWNER/REPO`. Otherwise refuse with `LOGIN/REPO is not a fork of OWNER/REPO.` A fork failure refuses with its first stderr line.

Creating the fork is the one thing approve does on GitHub before the pull request. It happens only after `y` or under `autoApprove`.

### Job file

`.cyclopsctl/factory/jobs/scout/<owner>/<repo>/issue-<number>/job.json`

```json
{
  "version": 1,
  "kind": "issue",
  "repo": "PowerShell/PowerShell",
  "number": 12,
  "state": "drafting",
  "branch": "factory/12-empty-input-crashes-the-parser",
  "clone": "G:/DEV/PowerShell-PowerShell",
  "worktree": "G:/DEV/PowerShell-PowerShell-factory-12",
  "pushRemote": "fork",
  "head": "someone:factory/12-empty-input-crashes-the-parser",
  "baseSha": null,
  "exitCode": null,
  "pullNumber": null,
  "reason": null,
  "verify": "the one command you accept as proof"
}
```

There is no pid. The job lock says whether the job is alive.

`state` moves in the issue job's order only: `drafting`, `worktree`, `bootstrapping`, `running`, `publishing`, `pr-open`. Any failure sets the job and the candidate to `needs-you` and `reason`, and stops the chain. The factory does not delete the clone, the fork, the branch, the worktree, or a remote head. A `needs-you` candidate is not retried and never becomes `waiting` again.

Slug and branch name follow the issue job. The branch is created in the clone, not in this checkout.

### Clone and worktree

Clone path: `<parent of project root>/<owner>-<repo>`. Worktree path: `<parent of project root>/<owner>-<repo>-factory-<number>`.

When the clone path is absent:

```text
git clone --branch <default> --single-branch https://github.com/OWNER/REPO.git <clone>
```

`GIT_TERMINAL_PROMPT=0`. A partial directory is not deleted.

When the clone path exists, `git -C <clone> remote get-url origin` must be that repository. Accept the three `github.com` shapes the listener accepts for an origin, with an optional `.git` suffix.

For the fork row, the clone gets a second remote: `git -C <clone> remote add fork https://github.com/LOGIN/REPO.git`, or `remote set-url fork` when a `fork` remote with another url exists.

The worktree comes from the workspace helper with the clone as `<repo>`: fetch `origin <default>`, then `worktree add --no-track -b <branch> <worktree> origin/<default>`. No git command in this job uses this checkout as its working tree.

`protect_workspace_files`, then the workspace files:

- `cyclopsctl.toml` is the generated file with the candidate's verify command.
- `update-handover-prompt.md` is rendered from `src/cyclopsctl/templates/factory-foreign-update-handover-prompt.md`. That template tells the update agent to change no file: no changelog entry, no README edit, no `cyclopsctl memory add`, no `ai-context.md`. The repository is not a cyclopsctl project, and those edits would end up in someone else's pull request.

### Draft, children, publish

Drafting, the PRD gate, bootstrap, run, finish checks, and publish are the issue pipeline, with these inputs:

- The drafting agent's `cwd` is the clone, so it reads the target code. It is read-only.
- The test command is `job.verify`. The PRD's `Verify:` line must equal it.
- The summary in the pull-request body is the candidate `summary`.
- `--repo` on every `gh` command is `job.repo`.
- The model tiers come from this checkout's config, as for an origin job.
- `maxJobTasks` comes from `floor.maxJobTasks` when that key is valid, otherwise 8.
- The protected branch for this job is the target default branch. This checkout's `protectedBranches` list is not the target list.

One more finish check, after the issue job's three: no path in `git diff --name-only <baseSha>..HEAD` is `ai-context.md`, `cyclopsctl.toml`, a handover file, or under `.cursor/` or `.cyclopsctl/`. A hit sets `needs-you` with reason `run committed cyclopsctl files` and does not push.

Publish calls `publish_factory_branch` with the job's `pushRemote` and `head`. That function gains a `label` argument, true by default. The fork row passes false, so there is no label call and no `--label`.

After `pr-open`, copy `pullNumber` and `jobState` `pr-open` onto the candidate. The candidate stays `approved`.

The job writes one lesson line through the jobs phase's writer, subject `scout-<owner>/<repo>#<number>`.

This checkout's `HEAD`, branch name, and `.cyclopsctl/tasks/` current tag are the same before and after.

## Auto-approve

When `scout.autoApprove` is false, a `waiting` candidate stays in the pane until `y` or `n`.

When it is true, the worker spawns the approve command for the oldest `waiting` candidate. It does not run the job in its own process and it does not wait. On Windows the child gets its own console. Elsewhere its output is appended to `.cyclopsctl/logs/factory-scout-job.log`. The child's environment is the worker's, with the rule the desk uses for the approve spawn.

The child applies every approve check itself. A refusal, such as a held job lock or a busy desk, writes nothing, and the candidate is offered again after the next scout poll. At most one child is spawned per scout poll.

The auto path does not approve an origin row, a `dropped` row, a `taken` row, a feature, a security item, or a low-confidence bug. It does not post a GitHub comment. It does not push a default branch.

What `autoApprove` true means, stated in the docs for this phase: an issue written by a stranger becomes the task text of an agent that can edit files and run commands on this machine, and that repository's test command runs here, with no person reading the issue first. The gates in this PRD check the shape of the issue. They do not check its intent. The switch is off unless the operator edits the file.

## Reject and promote

`reject_candidate` sets a `waiting` candidate `rejected` and appends `rejected`. Any other status is an error and writes nothing.

`dismiss_candidate` sets a `needs-you` candidate, or an `approved` candidate whose `jobState` is `pr-open`, to `dismissed` and appends `dismissed`. Any other status is an error and writes nothing. The job file, the worktree, and the pull request are not touched.

Promote:

```text
gh issue view NUMBER --repo OWNER/REPO --json number,title,body,author,createdAt,updatedAt,labels,url,state
```

`state` other than `OPEN` exits 1 with `issue is closed`. A `rejected` candidate exits 1 with `already rejected`. An already `waiting` candidate exits 0 and writes nothing.

Otherwise run the code gates and one classification, ignoring `createdAt` against `baselineAt`. A body failure exits 0, writes nothing, and prints `no repro`. A competing pull request stores `taken` and prints `taken`. A high-confidence bug stores `waiting` and appends `promoted`. Any other class stores `dropped`. Promote does not clone and does not start a job. It takes no lock except inside `update_scout`.

## Modules

| Piece | Role |
|---|---|
| `src/cyclopsctl/factory/config.py` | `load_scout_config` |
| `src/cyclopsctl/factory/scout_store.py` | `update_scout`, load, `reject_candidate`, `dismiss_candidate`. No SDK, no `gh` |
| `src/cyclopsctl/factory/scout.py` | Poll, gates, classify cap, promote |
| `src/cyclopsctl/factory/scout_job.py` | Approve checks, push target, clone, the foreign entry of the issue job |
| `src/cyclopsctl/factory/work.py` | The three worker steps |
| `src/cyclopsctl/factory/inbox.py` | Scout rows |
| `src/cyclopsctl/factory/workspace.py` | `reconcile_stale_jobs` walks `jobs/scout/`. The update template is an argument |
| `src/cyclopsctl/factory/publish.py` | The `label` argument |
| `src/cyclopsctl/desk_tui.py` | Scout rows, `y` and `n` on them |
| `src/cyclopsctl/cli.py` | `factory scout` subcommands |
| `src/cyclopsctl/templates/factory-foreign-update-handover-prompt.md` | The no-edit update prompt |

`scout.py` imports `cursor_sdk` only inside the function that creates the classifier. `scout_store.py` does not import it. The desk imports `scout_store` through `inbox.py` and never imports `scout` or `scout_job`.

## Tests

Pytest. No network, no real `gh`, no real agent, no console window. Git tests that need a repository use a temporary repo with a local bare `origin`. Process starts and the clock are injected.

`tests/test_factory_scout.py`

- A missing `scout` object means off: the worker runs no scout step and `scout.json` is not created. `--once` prints `Scout is off.`
- `intervalSeconds` 60 fails the load. `autoApprove` missing loads as false. A scout load error leaves the worker polling the origin and sets `lastError`.
- A sixth repository, a URL in `name`, a duplicate name, the origin's own name, or a missing `verify` fails the load and names the key.
- The first poll writes `baselineAt` and does not call the injected issue-list runner.
- A row with `createdAt` before `baselineAt` stores nothing. A row after it with no `expected` stores nothing.
- A fenced body that contains `expected` and `actual`, and an empty pull list, is stored `pending`, then classified. Model JSON `bug` / `high` stores `waiting` and appends `passed` with `no open pull request` in `reasons`.
- The same body with model JSON `feature` / `high` and `action` `propose-fix` stores `dropped` and is not `waiting`.
- A pull whose body contains `#12` stores `taken` for issue 12. A pull whose body contains `#123` does not.
- A pull list of length 20 stores neither `taken` nor `waiting` and appends `error`.
- Author login equal to the `gh` login stores `ignored`. A body line `Cyclopsctl-Factory-Job: 12` stores `ignored`.
- A missing API key does not call the agent factory and leaves the row `pending`.
- The fourth gated issue in one poll stays `pending` and is the first classification after the next poll.
- `update_scout` held from a second thread makes a second call raise `ScoutBusy` after the injected 5 seconds. No `gh` call happens while the lock is held.
- `autoApprove` false does not call the process starter. `autoApprove` true spawns one approve child for the oldest `waiting` row and no second child before the next scout poll.
- `reject` then a later poll does not set `waiting` for that number.
- `promote` of an old `createdAt` still requires the repro rule and does not call `git clone`. `promote` of `rejected` exits 1.
- `--once` with the listener lock held exits 1 and does not call `gh`.

`tests/test_factory_scout_job.py`

- Approve while the job lock is held does not call `gh repo fork` or `git clone`, and the candidate stays `waiting`.
- Approve while the desk is busy leaves the candidate `waiting`.
- `viewerPermission` `READ` calls `gh repo fork OWNER/REPO --clone=false --default-branch-only` before the agent factory is called. The push remote is `fork`, the pull request head is `<login>:<branch>`, and no argv contains `--label` or `gh label create`.
- `viewerPermission` `WRITE` calls no fork command. The push remote is `origin`.
- A `LOGIN/REPO` that is not a fork of the target refuses, writes no job file, and calls no agent.
- The worktree argv is `git -C <clone> worktree add --no-track -b factory/<number>-<slug> <worktree> origin/<default>`. No argv uses this checkout as the git working tree. This checkout's `HEAD` is unchanged.
- The worktree `cyclopsctl.toml` contains the configured verify line. The update handover is the foreign template and contains no `cyclopsctl memory add`.
- A run whose commits include `ai-context.md` sets `needs-you` with reason `run committed cyclopsctl files` and does not push.
- The publish push destination is `factory/<number>-<slug>` and is not the target default branch.
- A PRD whose `Verify:` line differs from `job.verify` is repaired once. The second mismatch sets `needs-you`.
- A finished job appends one lesson line with subject `scout-<owner>/<repo>#<number>`.
- A `running` scout job file with the job lock free is reconciled to `needs-you`, and its candidate with it.
- After the injected bootstrap argv runs, this checkout's current tag file is unchanged. The bootstrap `--project-root` is the worktree.

`tests/test_factory_desk_pane.py`

- A `waiting` candidate is a pane row with kind `scout`. A `dropped` candidate is not.
- With factory focus, `y` on that row spawns `factory scout approve` with that owner, repo, and number. `n` sends a reject command.
- A `needs-you` candidate is a row that shows its reason. `n` on it sets `dismissed`, and the row is gone on the next draw. `n` on an `approved` row whose job is `running` writes nothing.
- With queue focus, `y` spawns nothing, and `a` still adds a queue row.
- With the scout off, the pane output equals the output before this phase.
- Importing `cyclopsctl.factory.scout_store` in a subprocess does not put `cursor_sdk` in `sys.modules`.

`tests/test_factory_cli.py`

- `factory scout` is not rewritten to `launch`.

## Acceptance

```bash
python -m pytest tests/test_factory_scout.py tests/test_factory_scout_job.py tests/test_factory_desk_pane.py tests/test_factory_cli.py tests/test_factory_registry.py tests/test_factory_issue_job.py
```

`python -m pytest` passes.

Manual, once, not part of the agent test budget. With `scout.repos` set and `autoApprove` false, press `r` on the desk. Confirm `cyclopsctl factory scout status` prints a baseline and no waiting line. `git status` in this checkout shows no branch change and no change outside `.cyclopsctl/factory/`.

A second manual pass, only when an operator wants to spend a real agent run, a real clone, and a fork on their account: after a later poll shows a waiting row, press `y` and confirm the new pull request's head branch starts with `factory/`, the target default branch did not move, and this checkout's branch did not move.

## Documentation

Update in the same phase:

- `docs/cli/factory-scout.md` — the commands, the baseline, the gates, the pane rows, the fork, auto-approve and what it means, and the foreign worktree. One line in `docs/index.md` under CLI.
- The README command list: one line for `cyclopsctl factory scout`.
- Both operator skills, next to the factory subsection. State that the scout watches the configured repositories, the first poll is a baseline, approve is required unless `autoApprove` is true, and a true switch still uses the gates in this PRD.
- `docs/runtime/pipeline-desk.md` and `docs/tasks/desk-tui.md` gain the scout rows. The queue key table stays. `queue.json` gains no candidate fields.

Do not add a second Build order bullet.

State in that doc: the scout does not clone or fork on a poll, the desk `a` key does not approve a candidate, the job worktree is cut from the target clone's default tip, and a repository without push access gets the pull request from a fork.
