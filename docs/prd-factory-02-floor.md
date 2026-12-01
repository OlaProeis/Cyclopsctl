# PRD: Factory floor

Factory sequence **2 of 8**. Launch this tag after sequence 1. The order table is the Factory sequence list in `docs/index.md`.

## Overview

Add the factory window: a setup checklist, then a floor that shows GitHub items the listener has marked `open`, classifies them, and waits for a key before it does anything else.

An approved high-confidence bug issue becomes a short PRD, a git worktree on a `factory/<number>-<slug>` branch, a `cyclopsctl bootstrap` and `cyclopsctl run` in that worktree, and a pull request. The pull request targets the repository default branch. The push refspec is the factory branch. The default branch is never the push destination.

An approved external bug-fix pull request, with the one named check already green, is merged into the experimental branch from a temporary worktree. `gh pr merge` is not used. The GitHub pull request stays open.

This document is a **phase PRD**. It does not replace `docs/archive/prd.md`. Implement it with `cyclopsctl launch --prd docs/prd-factory-02-floor.md` on a new tag, after the `docs/prd-factory-01-listener.md` tag is done. The poll, the registry, the self filter, and `listen_once` already exist. This PRD calls them. It does not replace them.

## Problem

What the code does after the listener ships:

- `cyclopsctl factory listen` writes `.cyclopsctl/factory/registry.json` and `.cyclopsctl/factory/events.jsonl`. The first snapshot is baseline. Self items are `ignored`. Unknown item keys are preserved across polls. `listen_once` does not take the listener lock. The CLI holds `try_lock` on `.cyclopsctl/factory/listener`.
- Bare `cyclopsctl factory` prints help and exits 0.
- Nothing classifies an item, nothing asks the operator which factory actions are on, and nothing opens a pull request or updates an experimental branch.
- `run --cycles` is an integer. An empty queue ends the run with exit 0. `--tag` selects a tag without a separate `tasks use-tag`. A worktree has its own working tree, so a gitignored `.cyclopsctl` there is not the main checkout's queue.

## Goals

- First Windows TTY launch of `cyclopsctl factory` runs setup, writes `.cyclopsctl/factory/config.json`, and opens the floor.
- The floor lists disposition `open` only. Baseline items stay out of that list until the operator promotes one.
- A local read-only agent may set `class` and `summary`. Python sets `action`. The model cannot set `action` to `propose-fix` for a feature, a question, a security item, an unclear item, or a low-confidence bug.
- Approve on a `propose-fix` row, and only then, starts one job. A second job is refused while the first is unfinished.
- The job's pull request body contains a line `Cyclopsctl-Factory-Job: <issue number>`, the branch starts with `factory/`, and the label is `cyclopsctl-factory`. The next poll stores that pull request as `ignored`.
- Approve on a `land-experimental` row fast-forwards nothing onto the default branch. It merges the pull-request head into the experimental branch only.
- The main checkout's current branch, `HEAD`, and task-store current tag are unchanged by a job and by a land.
- Tests inject `gh`, `git`, the agent factory, and the child process. No network and no live Cursor call.

## Non-goals

- Auto-approve. Every job and every land waits for the `a` key.
- Starting work on a feature, a question, a security item, or a low-confidence bug. There is no override key.
- A retry of a job in `needs-you`. The operator handles that row outside the factory.
- Cloud tasks, a remote machine, a scored loop, parallel workers, label edits on other people's items, deduplication, review agents, visual checks, check repair, chat intake, and error-tracker intake.
- Binding a port or calling Grok.
- `gh pr merge`, pushing the default branch, or checking out the experimental branch in the main worktree.
- Copying `.env` into a job worktree.
- A factory commit. The child `cyclopsctl run` creates the commits. If it created none, the factory does not commit either.
- More than one required check name, and more than eight tasks in a job.
- Floor keys on macOS or Linux. `listen` and `status` stay as the listener PRD defined them.

## Config the wizard writes

`.cyclopsctl/factory/config.json` version `1`. The listener reads `listen` and ignores every other top-level key. The floor reads the whole file. The wizard is the only writer.

Missing file, or `setupComplete` not true, means setup runs before the floor. An existing `listen` object is the starting point for the interval and the watch flags. The wizard does not reset the registry.

```json
{
  "version": 1,
  "setupComplete": true,
  "listen": {
    "intervalSeconds": 14400,
    "watchIssues": true,
    "watchPulls": true,
    "openLimit": 200,
    "ignoreAuthors": []
  },
  "floor": {
    "classify": true,
    "issuePipeline": false,
    "pullPipeline": false,
    "requiredChecks": ["CodeRabbit"],
    "experimentalBranch": "{version}-experimental",
    "protectedBranches": ["main"],
    "maxJobTasks": 8
  }
}
```

Floor validation, after the listener validation of `listen` has passed:

| Key | Rule |
|---|---|
| `setupComplete` | Boolean. Missing counts as false. |
| `floor` | Object required once setup is complete. |
| `classify`, `issuePipeline`, `pullPipeline` | Booleans. |
| `requiredChecks` | Array of exactly one non-empty string. Default `CodeRabbit`. |
| `experimentalBranch` | Non-empty string. The only placeholder is `{version}`. Other characters must match `[A-Za-z0-9._-]`. |
| `protectedBranches` | Array of non-empty branch names. The detected default branch is always included, even when the file omitted it. |
| `maxJobTasks` | Integer from 1 to 8 inclusive. Default 8. A value above 8 fails config load. |
| Any other key inside `floor` | Exit 1, name the key. |

`{version}` resolves through `git tag --list` after `git fetch origin --tags` when a land or a setup with `pullPipeline` true needs it. A tag counts when the whole name matches `v?MAJOR.MINOR.PATCH` with numeric parts. The greatest tuple wins. The stored branch name replaces `{version}` with `MAJOR.MINOR.PATCH` and no `v` prefix. No matching tag resolves `{version}` to `0.0.0`. A resolved name that equals a protected branch fails that land or that setup save.

## Wizard

`cyclopsctl factory setup` always runs the wizard. Bare `cyclopsctl factory` on a Windows TTY runs it when `setupComplete` is not true, then enters the floor. Non-Windows `factory` and `factory setup` exit 1 with `The factory floor requires Windows.` They do not write config. Non-TTY Windows bare `factory` keeps the listener behavior: help text, exit 0.

The wizard uses Rich prompts. It is not the run dashboard. Keys for the checklist follow the desk pattern: a poll function injected in tests, default implementation reading `msvcrt` on Windows.

Startup calls `detect_repo` and the login request from the listener modules. A failure prints that error and exits 1. Nothing is written.

**Checklist.** Space toggles only the five enabled rows. Enter continues. `q` exits 0 and writes nothing.

| Row | Default | Effect |
|---|---|---|
| Watch issues | on | `listen.watchIssues` |
| Watch pull requests | on | `listen.watchPulls` |
| Classify new items | on | `floor.classify` |
| Issue pipeline | off | `floor.issuePipeline` |
| Pull pipeline | off | `floor.pullPipeline` |

Enter with both watch rows off does not continue. The footer is `Watch issues or pull requests.`

These rows are visible and space does nothing. They are not written to config:

```text
Deduplicate reports
Write GitHub labels
Batch planning
Remote reproduction
Parallel workers
Scored loop inside a factory job
Second agent reviewing a diff
Visual checks on a preview
Repair a failed GitHub check
Error tracking, chat intake, docs after merge, fleet migrations
```

**Fields after the checklist.** Empty Enter keeps the default. `q` exits 0 and writes nothing.

| Field | When | Input |
|---|---|---|
| Interval hours | always | Integer 1 through 168. Stored as `intervalSeconds = hours * 3600`. Default 4. |
| Extra protected branches | always | Comma-separated names added to the default branch. The default branch is shown and cannot be removed. |
| Required check | pull pipeline on | One check name. Default `CodeRabbit`. |
| Experimental template | pull pipeline on | Default `{version}-experimental`. The prompt shows the resolved name. |

When the pull pipeline is on, setup runs `git fetch origin --tags` before the experimental prompt. A fetch failure exits 1 and writes nothing. When the pull pipeline is off, setup does not fetch.

The last screen prints the five booleans, the interval, the protected names, and, when the pull pipeline is on, the check name and the resolved experimental branch. Enter writes `config.json` with `setupComplete` true via `write_atomic`. The write includes the previous `listen.ignoreAuthors` and `openLimit` when the file existed, otherwise the listener defaults.

The default branch comes from `gh repo view OWNER/REPO --json defaultBranchRef`. The name is `defaultBranchRef.name`. A failure exits 1 and writes nothing.

## Floor

Windows TTY only. Rich Live, redrawn on a tick. The tick callback and the key reader are injected in tests. The default key reader matches the desk: non-blocking `msvcrt`. The default tick sleeps 100 ms.

On entry the floor takes the listener lock. Failure exits 1 with `factory listener already running`. The lock is held until the process exits. Polls call `listen_once` on this same thread. `listen_once` must not release a lock it did not acquire. The listener CLI is the other holder, so a floor and a `factory listen` process cannot run together.

The first paint always runs one poll, including when a registry is already there, then sets the next deadline to now plus `intervalSeconds`. Later polls run when the clock reaches that deadline. `r` runs one poll and sets the next deadline to now plus the interval. The floor passes its injected `gh` and `git` runners into `listen_once`. A missing default branch name at startup calls `gh repo view` once. That failure exits 1 and releases the lock. Tests pass the branch name in and do not call `gh`.

Header line: `owner/name`, login, seconds until the next poll, and counts of baseline, open, ignored, and closed.

The main table is registry items with disposition `open`, ordered by `kind` then `number`. Columns: kind, number, title, class, action, job state. `b` toggles the table to disposition `baseline` and back. Ignored and closed items are not rows. The header count is their only presence.

Detail for the selected row: url, author, labels, class, confidence, summary, action, and, for a pull request, the cached check line.

| Key | Action |
|---|---|
| `j` / `k` / Up / Down | Move the selection |
| Enter | Toggle the detail pane |
| `b` | Toggle baseline rows |
| `a` | The actions in the table below |
| `i` | On an `open` or `baseline` row, set disposition `ignored` and `ignoreReason` `operator`. Append an events line `type` `ignored` with `reason` `operator` |
| `r` | `listen_once` |
| `c` | Leave the Live view, run the wizard, return to the floor. The registry is kept |
| `q` | Quit. See the running-job rule below |

`a` by row:

| Row | Result |
|---|---|
| Baseline | Set disposition `open`. Append `type` `queued`. Do not start a job |
| `open`, no class, classify on | `Still classifying.` |
| `open`, no class, classify off | `Classification is off.` |
| `open`, action `human` | `Left for a person. The factory does not start this class.` Write nothing |
| `open`, action `propose-fix`, issue pipeline off | `Issue pipeline is off.` |
| `open`, action `propose-fix`, issue pipeline on | Start the issue job when no job is unfinished |
| `open`, action `land-experimental`, pull pipeline off | `Pull pipeline is off.` |
| `open`, action `land-experimental`, pull pipeline on | Land when the check cache says success |
| `ignored` | Not a row, so `a` cannot reach it |

An unfinished job is one whose `job.json` `state` is `drafting`, `worktree`, `bootstrapping`, `running`, or `publishing`. `a` then prints `A factory job is already running.`

`q` while a job is in `bootstrapping` or `running` prints `A job is still running. Press q again to leave it running.` A second `q` within two seconds releases the lock and exits 0. The child process keeps its pid. Any other key clears the pending quit. `q` with no such job exits 0.

On the next floor start, a `bootstrapping` or `running` job with a live pid is watched again. A dead pid and no stored `exitCode` sets the job to `needs-you` with reason `child ended while the floor was closed`. The floor does not look at GitHub to guess success.

## Classification

When `classify` is true, the floor classifies a disposition `open` item that has no `class`, one item per tick, on the same thread as the keys. Ignored, baseline, and closed items are not classified.

The agent is local. `create_local_agent` gains no new default. The call passes `tools=["read", "grep", "glob", "ls"]`, `setting_sources=[]` when the installed SDK accepts an empty value, and the Composer standard preset `run` uses for scores 1–5. The target repo's `[routing]` is not read. Timeout 180 seconds, then cancel. `cwd` is the project root. No API key: skip the call, leave `class` unset, and show `needs key` in the class column. The floor stays open.

Prompt file: `src/cyclopsctl/templates/factory-classify-prompt.md`. It includes the kind, number, title, body, labels, and, for a pull request, the head and base branch names. It asks for one JSON object and no other text:

```json
{"class":"bug","confidence":"high","summary":"Empty input crashes the parser."}
```

`class` is `bug`, `feature`, `question`, `security`, or `unclear`. `confidence` is `high` or `low`. `summary` is one sentence, at most 240 characters.

Invalid JSON, an unknown class, or a missing summary sends one repair message that quotes the error. A second failure stores `class` `unclear`, `confidence` `low`, `summary` `classifier reply was not valid JSON`.

Python then sets `action` and ignores any `action` field on the model object:

| Condition | `action` |
|---|---|
| class `bug`, confidence `high`, kind `issue`, `issuePipeline` true | `propose-fix` |
| class `bug`, confidence `high`, kind `pull`, `pullPipeline` true, item is not a draft, cached check is `success` | `land-experimental` |
| anything else | `human` |

The check cache may be empty when classification runs. A bug pull request then stays `human` until the operator opens the detail or presses `a`, which refreshes checks and recomputes `action` before the approve table runs. Recompute uses the same table. A success that arrives later can change `human` to `land-experimental` for that bug pull request only. It cannot change a feature to `propose-fix`.

Store `class`, `confidence`, `summary`, `action`, and `classifiedAt` on the registry item through the same save path as the listener, so a later poll keeps them.

## Checks

Checks are fetched only when the operator opens detail or presses `a` on a pull row, and when the cache is older than 15 minutes or missing. One command:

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

`a` lands only on `success`. Other caches print `Checks are <cache>.` and do not merge. Drafts print `Draft pull requests are not landed.` before the check command.

The cache fields on the item are `checks` and `checksAt`. The listener preserves them.

## Issue pipeline

Approve on `propose-fix` creates `.cyclopsctl/factory/jobs/issue-<number>/job.json` and moves the item's `jobState` with the job.

```json
{
  "version": 1,
  "kind": "issue",
  "number": 12,
  "state": "drafting",
  "branch": "factory/12-crash-on-empty-input",
  "worktree": "G:/DEV/owner-factory-12",
  "pid": null,
  "exitCode": null,
  "pullNumber": null,
  "reason": null
}
```

`state` moves in this order only: `drafting`, `worktree`, `bootstrapping`, `running`, `publishing`, `pr-open`. Any failure sets `needs-you` and `reason`, and stops the chain. The factory does not delete the branch, the worktree, or a remote head after `worktree` has succeeded.

**Drafting.** A second local agent, same tool allowlist and Composer preset as classification, timeout 300 seconds. Prompt: `src/cyclopsctl/templates/factory-issue-prd-prompt.md`. Inputs are the issue title, body, url, and a test command chosen as follows, in order: `[verification] command` from the main repo `cyclopsctl.toml` when that key exists, otherwise the first non-empty line in `README.md` that starts with `pytest`, `python -m pytest`, `cargo test`, or `npm test`. When none of those exist, the job goes `needs-you` with reason `no test command found` and the agent is not called.

The reply is the PRD text. The floor writes `prd.md` in the job directory. Python accepts it only when all of these hold:

- The first line starts with `# `.
- The text contains a line `## Non-goals`.
- The text contains a line `Verify: <command>` whose command has no newline and is at most 200 characters.
- `scan_prd_text` from `src/cyclopsctl/prd_capabilities.py` reports phases false and cloud false.
- Length is from 200 to 20000 characters.

A rejection sends one repair message that names the failed condition. A second rejection sets `needs-you` with that condition as `reason`.

The prompt text tells the model to write a one-bug PRD a local checkout can verify with the supplied test command, to include `## Non-goals`, and to keep the PRD free of a phase list, a remote-machine request, and a visual pass. Those words are instructions to the model. The Python scan is the gate.

**Worktree.** Slug is the issue title lowercased, every run of characters outside `a-z0-9` replaced with `-`, trimmed to 40 characters, then stripped of leading and trailing `-`. An empty slug is `fix`. Branch is `factory/<number>-<slug>`.

Worktree path is `<parent of project root>/<project root directory name>-factory-<number>`. When that path exists, or the branch name already exists in `git show-ref`, set `needs-you` and do not run `git worktree add`.

Otherwise:

```text
git worktree add -b <branch> <path> HEAD
```

Copy the job `prd.md` to `<path>/prd.md`. Copy `<project root>/cyclopsctl.toml` to the worktree when the file exists. Do not copy `.env`.

**Bootstrap child.** One process, `cwd` the worktree:

```text
<sys.executable> -m cyclopsctl bootstrap --from-prd prd.md --tag factory --yes --project-root <worktree>
```

Environment: a copy of the parent environment, `bridge_env_names()` removed, `CYCLOPSCTL_OWN_CONSOLE=1`. Windows uses `new_console_popen_kwargs()` so the run dashboard has a window. Stdin is `DEVNULL`. Stdout and stderr are not redirected on Windows. On other platforms the tests inject the process starter. The production non-Windows path is not used by the floor, because the floor already exited.

The floor stores `pid` and keeps ticking keys. When the process exits non-zero, `needs-you` with reason `bootstrap exited <code>`.

On exit 0, read `<worktree>/.cyclopsctl/tasks/tasks.json` for the `factory` tag. Count tasks. Zero tasks, or a count above `maxJobTasks`, sets `needs-you` with reason `task count <n>`. Do not start `run`.

**Run child.** Same environment and console rules:

```text
<sys.executable> -m cyclopsctl run --tag factory --cycles <count> --project-root <worktree>
```

`<count>` is the task count from the previous step. On a non-zero exit, `needs-you` with reason `run exited <code>`.

On exit 0, inspect the worktree. `git status --porcelain` must be empty. `git rev-parse HEAD` must differ from `git rev-parse <branch>@{upstream}` only when no upstream exists yet, in which case `HEAD` must differ from the SHA the worktree was created at (store that SHA on the job as `baseSha` at `git worktree add` time). No new commit means `needs-you` with reason `run produced no commit`. A dirty tree means `needs-you` with reason `worktree is dirty after the run`. The factory does not run `git commit`.

**Publish.** From the worktree, and only when the current branch name equals `job.branch`:

```text
git push -u origin HEAD:<branch>
gh label list --repo OWNER/REPO --limit 100
gh pr create --repo OWNER/REPO --base <default> --head <branch> --title <title> --body-file <job>/pr-body.md
gh pr edit <pull> --repo OWNER/REPO --add-label cyclopsctl-factory
```

The push argv destination is `<branch>`. A destination equal to a protected branch, or a current branch that is not `job.branch`, sets `needs-you` and does not push.

Create the label only when the list output does not contain `cyclopsctl-factory`:

```text
gh label create cyclopsctl-factory --repo OWNER/REPO --color 5319e7 --description "Opened by cyclopsctl factory"
```

Title is `Fix #<number>: <slug with hyphens turned into spaces>`, clipped to 70 characters. Body file:

```text
Fixes #<number>

<summary from the registry item>

Cyclopsctl-Factory-Job: <number>
```

`gh pr create` prints the URL. The pull number is the last path segment when it is an integer. Store it on the job and on the issue item as `pullNumber`. Job state `pr-open`. Item `jobState` `pr-open`. A create failure after a successful push sets `needs-you` with the stderr line and leaves the remote branch.

The next `listen_once` sees the new pull request and the listener marks it `ignored` because of the label, the branch prefix, and the body line. The floor does not classify it and does not start a job from it.

The main repo `HEAD`, branch name, and `.cyclopsctl/tasks/` current tag are not written by this pipeline. Bootstrap and run receive the worktree as `--project-root`.

## Pull pipeline

Approve on `land-experimental` when the check cache is `success` and the item is not a draft.

Resolve the experimental branch from the template. Fetch:

```text
git fetch origin --tags
git fetch origin <default>
git fetch origin +refs/pull/<number>/head:refs/factory/pr-<number>
```

A non-zero fetch sets the row message and does not merge. The item disposition stays `open`.

When `refs/remotes/origin/<experimental>` does not exist after the fetch, create it from the fetched default tip:

```text
git push origin <default-sha>:refs/heads/<experimental>
```

Refuse that push when `<experimental>` is protected. `<default-sha>` is `git rev-parse refs/remotes/origin/<default>`.

Land in a temporary worktree, never in the main checkout:

```text
git worktree add --detach <parent>/<dirname>-factory-land-<number> origin/<experimental>
git -C <tmp> merge --no-ff --no-edit refs/factory/pr-<number>
git -C <tmp> push origin HEAD:<experimental>
git worktree remove <tmp>
```

A merge failure runs `git -C <tmp> merge --abort`, then `git worktree remove --force <tmp>`, and sets `reason` on a job file `.cyclopsctl/factory/jobs/pull-<number>/job.json` to `merge conflict`. Disposition stays `open`. No push.

A successful push sets the item disposition to `landed`, `landedSha` to the new experimental SHA, and `landedBranch` to the experimental name. Then:

```text
gh pr comment <number> --repo OWNER/REPO --body "Landed onto <experimental> by cyclopsctl factory. This pull request stays open."
```

A comment failure after a successful push still leaves disposition `landed` and stores `reason` `comment failed`. The land does not call `gh pr merge`.

The main checkout's `HEAD` and current branch name are the same before and after.

## Modules

| Piece | Role |
|---|---|
| `src/cyclopsctl/factory/config.py` | Extend with `load_floor_config`. Keep `load_listen_config` behavior |
| `src/cyclopsctl/factory/floor.py` | Lock, ticks, keys, poll schedule, approve dispatch |
| `src/cyclopsctl/factory/wizard.py` | Checklist and fields |
| `src/cyclopsctl/factory/classify.py` | Prompt, parse, action table |
| `src/cyclopsctl/factory/checks.py` | `statusCheckRollup` cache |
| `src/cyclopsctl/factory/issue_job.py` | PRD gate, worktree, children, publish |
| `src/cyclopsctl/factory/land.py` | Experimental branch create and temporary-worktree merge |
| `src/cyclopsctl/templates/factory-classify-prompt.md` | Classifier prompt |
| `src/cyclopsctl/templates/factory-issue-prd-prompt.md` | Issue PRD prompt |
| `src/cyclopsctl/cli.py` | Windows bare `factory` dispatches to the floor. `factory setup` is the wizard |

`floor.py` imports `cursor_sdk` only inside the function that creates an agent. Wizard and land tests run without the SDK.

## Tests

Pytest. No network, no real `gh`, no real agent, no console window. Git tests that need a repository use a temporary repo. Process starts are injected.

`tests/test_factory_config.py`

- A file with only `listen` still loads in the listener helper, and the floor helper reports setup incomplete.
- `maxJobTasks` 9 fails load. `requiredChecks` of length 2 fails load.
- The default branch is added to `protectedBranches` when the file omitted it. The test passes the detected name in. It does not call `gh`.
- `{version}` with tags `v0.3.5` and `v0.3.6` and `v0.3.6-rc1` resolves to `0.3.6-experimental`. `v0.3.6-rc1` does not count. No tags resolve to `0.0.0-experimental`.

`tests/test_factory_wizard.py`

- A key sequence that toggles the issue pipeline on, accepts the defaults, and confirms writes `setupComplete` true, `issuePipeline` true, and `intervalSeconds` 14400.
- `q` on the checklist writes no file.
- Both watch rows off does not write a file.
- Pull pipeline on with a failing fetch writer writes no file.

`tests/test_factory_floor.py`

- The open table hides baseline, ignored, and closed items. `b` then shows the baseline item.
- `a` on a baseline row sets disposition `open` and appends `queued`.
- `a` on action `human` leaves the registry dispositions unchanged.
- `i` sets `ignoreReason` `operator`.
- `a` on `propose-fix` while another job is `running` does not create a second job directory.
- A second `q` within the fake clock's two-second window exits while the injected child is still the recorded pid. One `q` does not exit.

`tests/test_factory_classify.py`

- The create call receives the read-only tool list and the Composer preset. The project `[routing]` is not consulted. A toml that routes every score to Opus still selects Composer.
- Model JSON `{"class":"feature","confidence":"high","summary":"Add a button.","action":"propose-fix"}` is stored as action `human`.
- Model JSON for a high-confidence bug issue with the issue pipeline on is stored as `propose-fix`.
- A high-confidence bug pull request with check cache `pending` is `human`. The same item with cache `success` and the pull pipeline on is `land-experimental`.
- Two invalid replies store `unclear`.
- A missing API key does not call the factory and leaves `class` absent.

`tests/test_factory_checks.py`

- Rollup `conclusion` `SUCCESS` is `success`. `NEUTRAL` and `SKIPPED` are `pending`. A missing name is `missing`. `FAILURE` is `failure`.

`tests/test_factory_issue_job.py`

- A PRD whose `scan_prd_text` cloud signal is true is rejected and repaired once. The second still-bad reply sets `needs-you` and does not call `git worktree`.
- A missing test command does not call the agent.
- The publish push argv uses `HEAD:factory/<number>-<slug>` and does not use the default branch as the destination.
- A run child whose worktree has no new commit sets `needs-you` and does not call `gh pr create`.
- A successful injected publish writes a body file that contains the line `Cyclopsctl-Factory-Job: <number>`, and the following `apply_snapshot` marks that pull request `ignored`.
- After the injected bootstrap argv runs, the main temp repo's current tag file is unchanged. The bootstrap `--project-root` is the worktree.
- The child environment includes `CYCLOPSCTL_OWN_CONSOLE=1` and omits a bridge variable present in the parent. Use one name from `bridge_env_names()`.

`tests/test_factory_land.py`

- A draft does not call `gh`.
- Check cache `failure` does not fetch.
- The merge `git -C` is the temporary worktree. The main repo `HEAD` is unchanged.
- A conflict stub does not call `git push` and removes the temporary worktree.
- The successful path's push destination is the experimental branch, and no argv is `gh pr merge`.
- The comment body contains the experimental branch name and the words `stays open`.

`tests/test_factory_cli.py` extends the listener command tests. Replace the listener assertion that every bare `factory` exits 0:

- Non-TTY bare `factory` still prints help and exits 0, on Windows and elsewhere. Pytest is this case.
- A Windows TTY is not opened in tests. Call the setup-or-floor function directly.
- The non-Windows bare-`factory` function, given a TTY stub, exits 1 with `The factory floor requires Windows.`
- `factory` is still not rewritten to `launch`.

## Acceptance

```bash
python -m pytest tests/test_factory_config.py tests/test_factory_wizard.py tests/test_factory_floor.py tests/test_factory_classify.py tests/test_factory_checks.py tests/test_factory_issue_job.py tests/test_factory_land.py tests/test_factory_cli.py tests/test_factory_repo.py tests/test_factory_registry.py tests/test_factory_listen.py
```

`python -m pytest` passes.

Manual, once, not part of the agent test budget. On Windows, in a GitHub checkout: `cyclopsctl factory`. Finish setup with both pipelines on. Confirm the floor's open list is empty when every current item was baseline. Promote nothing. Quit. `git status` shows no branch change and no change outside `.cyclopsctl/factory/`.

A second manual pass, only when an operator wants to spend a real agent run: promote one bug issue they are willing to see turned into a pull request, press `a`, and confirm the new pull request's head branch starts with `factory/`, its body contains `Cyclopsctl-Factory-Job:`, and the default branch on the remote did not move.

## Documentation

Update in the same phase:

- `docs/cli/factory-floor.md` — setup rows, floor keys, the approve rules, the issue job, and the experimental land. One line in `docs/index.md` under CLI.
- `docs/setup/cli-configuration.md` does not gain a `[factory]` table. State there that factory settings live in `.cyclopsctl/factory/config.json`, written by the wizard.
- The README command list: one line for `cyclopsctl factory`.
- Both operator skills, next to the listener subsection. State that approve is required, self pull requests stay ignored, and a land never merges the GitHub pull request.

The phase-PRD bullet for this file is already in `docs/index.md`. Do not add a second one.

State in that doc: the floor is the only place that starts a job, a feature stays with a person, and the experimental branch is the only branch a land pushes.
