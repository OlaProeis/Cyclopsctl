# PRD: Factory plan

Build order step **6**. Launch this tag after `docs/prd-factory-03-jobs.md` is done. It does not wait for `docs/prd-factory-04-talk.md`. The order is the Build order list in `docs/index.md`.

## Overview

Add a plan gate for work that is more than one bug. A read-only agent proposes up to five modules. Python checks the dependency graph and the paths. A person approves the map. The factory then writes one PRD per module and runs those PRDs in order, in one worktree, on one `factory/` branch, and opens one pull request at the end.

The approve key stays the one-bug path. This gate starts from the factory pane key `m`, from `cyclopsctl factory plan draft`, or from `docs/prd-factory-06-studio.md`.

This document is a **phase PRD**. It does not replace `docs/archive/prd.md`. Implement it with `cyclopsctl launch --prd docs/prd-factory-05-plan.md` on a new tag. The job lock, the desk idle rule, the job workspace, `publish_factory_branch`, and the lesson writer already exist in `docs/prd-factory-03-jobs.md`. This PRD calls them and does not copy them.

## Problem

What the code does after the jobs phase:

- An approved high-confidence bug becomes one short PRD and one pull request.
- A feature stays on the human row. There is no map, no module order, and no shared branch for a multi-step change.
- `bootstrap` accepts `--no-phases`, `--mark-cloud`, `--no-mark-cloud`, `--iterate`, and `--no-iterate`. `--yes` does not answer those questions. An explicit flag does.
- `paths_overlap` in `src/cyclopsctl/tasks/paths.py` is true when two repo-relative paths are equal or one is a directory prefix of the other.
- In a scored loop, attempt tasks are not committed one by one. The best measured tree is stored as a commit on `refs/cyclopsctl/best/<tag>`, made with `git commit-tree`, whose parent is `HEAD`. `HEAD` does not move. When the run ends, the winning tree is in the working directory, uncommitted. The snapshot is built from `git status --porcelain`, so a path git reports as unchanged is not in it.
- An iteration objective's direction is `max` or `min`.

An earlier draft let a module set `iteration` true and then required a clean worktree and a new commit after the run. A scored loop ends with neither, so every such module ended `needs-you`. It also used `higher` and `lower` for the direction, and it tested `bootstrap --help` for a flag that exists.

## Goals

- A plan file records modules, dependencies, paths, and whether each module wants cloud marking or a scored loop.
- Python rejects a cycle, a missing dependency, a self-dependency, and two modules whose `produces` paths overlap.
- The run order is a topological sort. Ties break by module id, ascending.
- Each module is bootstrapped and run to a clean worktree with at least one new commit before the next module starts. That holds for a scored-loop module too.
- One pull request is opened after the last module. The head branch starts with `factory/`. The default branch is not the push destination.
- The plan holds the job lock from its first module to its end. No issue job, land, or second plan runs beside it.
- The main checkout's `HEAD`, branch name, working tree, and task-store current tag stay unchanged.

## Non-goals

- Sending a one-bug approval through this gate.
- More than five modules, or more than one pull request for one plan.
- Running two modules at the same time.
- A module with no `produces` paths.
- Phase gates inside a module PRD.
- A factory commit of its own. The child `cyclopsctl run` creates every commit object, including the scored loop's best commit.
- Copying `.env` or the main `cyclopsctl.toml` into the worktree.
- Reading `lessons.jsonl` into the plan prompt or the module PRD prompt.
- Running a module twice, or drafting a second plan because a lesson signal repeated.
- Treating module `iteration` as a search over factory prompts. `iteration` true means the scored loop in `docs/archive/prd-iteration.md`, with that module's `measure` and `direction`.
- A retry of a plan in `needs-you`.

## Rollout safety

- No orchestrator module is edited. The plan drives `bootstrap` and `run` as children through `workspace.py`.
- `publish.py` already holds the push and pull-request argv. This phase adds a caller, not a second copy.
- The desk gains one key in factory focus. It spawns a process and reads plan files inside the pane's `try`.
- A plan never starts without a typed `y` at its own question.

## Plan file

`.cyclopsctl/factory/plans/<id>.json`, version `1`, written with `write_atomic`.

```json
{
  "version": 1,
  "id": "issue-12",
  "delivery": "one-pr",
  "branch": "factory/issue-12",
  "verify": "python -m pytest",
  "state": "review",
  "reason": null,
  "worktree": null,
  "baseSha": null,
  "pullNumber": null,
  "modules": [
    {
      "id": "parse",
      "title": "Reject an empty document",
      "dependsOn": [],
      "produces": ["src/parse.py", "tests/test_parse.py"],
      "contract": "An empty document returns an error value.",
      "cloud": false,
      "iteration": false,
      "measure": null,
      "direction": null,
      "state": "pending"
    }
  ]
}
```

`id` for a registry item is `issue-<number>` or `pull-<number>`. `delivery` is the string `one-pr`. Any other delivery value fails validation.

Module `id` matches `^[a-z][a-z0-9-]{0,30}$`. Ids are unique.

`produces` has 1 to 20 entries. Each entry is relative, uses forward slashes, and contains no empty segment, no `.` segment, and no `..` segment. It does not start with `.env` or `.cyclopsctl`, and it is not `cyclopsctl.toml`, `current-handover-prompt.md`, or `update-handover-prompt.md`.

`dependsOn` lists module ids in the same plan. It does not include the module's own id. An unknown id fails validation.

`paths_overlap` across two modules' `produces` lists fails validation. Name both ids in the error.

`cloud` and `iteration` are booleans. `iteration` true requires `measure` to be a one-line command of 1 to 200 characters and `direction` to be `max` or `min`. `iteration` false requires `measure` and `direction` to be JSON `null`.

`verify` is one line, 1 to 200 characters. Every module uses that command. The plan has one verify command, not one per module.

`state` is `review`, `running`, `pr-open`, or `needs-you`. Module `state` is `pending`, `running`, `done`, or `needs-you`.

One to five modules. Zero modules fails validation. Six modules fails validation.

Cycle check is a topological sort. A cycle fails validation and names the ids on the cycle.

## Commands

```text
cyclopsctl factory plan draft ID [--project-root PATH]
cyclopsctl factory plan run PLAN_ID [--project-root PATH]
```

`ID` is a registry item id, `issue:<number>` or `pull:<number>`. `PLAN_ID` is a plan id such as `issue-12`. Both run on every platform. The factory must be set up. Otherwise exit 1 with `Run cyclopsctl factory setup first.`

| Invocation | Behavior |
|---|---|
| `plan draft ID` | Draft a plan for an `open` item, show it, and ask the approve question when stdin is a terminal. |
| `plan run PLAN_ID` | Show an existing `review` plan and ask the approve question. A missing file, or a plan that is not `review`, exits 1. |

Exit codes: 0 when the plan reached `pr-open`, when the answer was no, and when a draft was written without a terminal. 1 for a refusal, a failed draft, and `needs-you`. 130 on Ctrl+C.

## Draft

`plan draft` refuses, with exit 1 and no agent call, when the item is not `open`, or when a plan file for that item exists in a state other than `review`. A plan in `review` is replaced by the new draft.

The brief is `.cyclopsctl/factory/plans/<id>.brief.md` with the item title, url, body, class, and summary. The verify command comes from `select_verify_command` in `workspace.py`. When none exists, stop with `No test command found.` and do not call the agent.

Prompt: `src/cyclopsctl/templates/factory-plan-prompt.md`. Read-only tools, empty `setting_sources`, Composer preset, timeout 300 seconds, `cwd` the project root. The reply is JSON:

```json
{"modules": []}
```

Each module object has `id`, `title`, `dependsOn`, `produces`, `contract`, `cloud`, `iteration`, `measure`, and `direction`. `contract` is one sentence, at most 240 characters. `title` is at most 80 characters.

Python validates. A failure sends one repair message that quotes the validator error. A second failure prints the error, exits 1, and does not write the plan file.

A valid plan is written with `state` `review` and every module `pending`. The branch is `factory/<id>`. The registry item gains `planId` through `update_registry`.

The draft holds no lock. It reads and writes one plan file.

`draft_plan(project_root, plan_id, brief_path, verify)` is the function. `docs/prd-factory-06-studio.md` calls it with its own brief and verify command.

## Approve question

The screen prints one row per module in run order: id, depends-on, produces, cloud, iteration. The question is `Approve this plan and run it? [y/N]`.

Empty input, `n`, and end of input leave `state` at `review` and do not create a worktree. Without a terminal the question is not asked, the plan stays `review`, and the last line printed is `Approve with: cyclopsctl factory plan run <id>`.

`y` starts the run in this same process.

## Run

In order. Each failure before the worktree exists is a refusal: exit 1, the message, the plan stays `review`.

1. `take_job_lock`. Held: `A factory job is already running.`
2. `desk_busy_reason`. Busy: that reason.
3. `reconcile_stale_jobs`. This phase extends it: a plan file in `running` while the caller holds the job lock is set to `needs-you` with reason `job process ended`, and its `running` module to `needs-you`.
4. The issue job's pre-checks that apply: `CURSOR_API_KEY`, the SDK `tools` check, `gh repo view` with push access, the branch is not protected, the worktree path and the branch do not exist, and `git fetch origin <default>`.
5. Set `state` to `running`.

Worktree path: `<parent of project root>/<directory name>-factory-<id>`. Create it once with the workspace helper, from `origin/<default>`, with `--no-track`. Store `baseSha` and `worktree`.

Modules run in topological order. For each pending module:

1. Set the module `running`. Remember `HEAD` as the module base.
2. Write the module PRD. See Module PRD. The bridge is open for that step only.
3. `protect_workspace_files`, then write the workspace files with the plan's verify command.
4. Bootstrap child, tag `factory-<module-id>`.
5. Run child.
6. Finish. See Module finish.
7. Set the module `done`.

Bootstrap argv is the workspace argv with these flags:

```text
<sys.executable> -m cyclopsctl bootstrap --from-prd <plan dir>/<module-id>.md --tag factory-<module-id> --yes --no-phases --test-cmd "<verify>" --project-root <worktree>
```

Plus `--mark-cloud` when `cloud` is true, otherwise `--no-mark-cloud`. Plus `--iterate` when `iteration` is true, otherwise `--no-iterate`. All three capability questions always have an explicit answer on the argv.

`--mark-cloud` writes `[cloud] enabled` into the worktree's generated `cyclopsctl.toml`, which is where the run child reads it. A cloud task makes the run child push the factory branch to `origin` under the same name. That is the destination the final publish uses.

On bootstrap exit 0, count tasks on that tag in the worktree. Zero, or more than `floor.maxJobTasks`, sets `needs-you` with reason `task count <n>` and stops the plan.

Run argv is the workspace run argv with tag `factory-<module-id>` and `--cycles <count>`. For a scored-loop module the count is the scaffold task count. The loop keeps going past that count on its own rules.

A non-zero child sets `needs-you` with reason `bootstrap exited <code>` or `run exited <code>`.

A `needs-you` module leaves later modules `pending` and the plan `needs-you`. The worktree stays. The plan process releases the job lock and exits 1.

### Module PRD

Write `.cyclopsctl/factory/plans/<id>/<module-id>.md` with a read-only agent, prompt `src/cyclopsctl/templates/factory-module-prd-prompt.md`, timeout 300 seconds. `cwd` is the worktree, so the agent reads what earlier modules committed. The prompt includes the module fields, the verify command, and the contracts of the modules it depends on.

Python accepts the PRD only when:

- The first line starts with `# `.
- The text contains `## Non-goals`.
- Exactly one line starts with `Verify: `, and its entire contents are `Verify: ` plus the plan verify command.
- `scan_prd_text` reports phases false.
- When `cloud` is false, `scan_prd_text` reports cloud false.
- When `iteration` is true, the text contains the line `Measure: <measure>` and the line `Direction: max` or `Direction: min` matching the module.
- Length is 200 to 20000 characters.

One repair, with the scan evidence quoted as in the issue job. Then that module and the plan go to `needs-you` and later modules do not start.

### Module finish

For a module whose `iteration` is false: `finish_checks(worktree, <module base>, tag)` from `workspace.py`.

For a module whose `iteration` is true, the scored loop left its result on a ref instead of on the branch. Adopt it first:

1. `git -C <worktree> rev-parse --verify refs/cyclopsctl/best/factory-<module-id>`. Missing ref: no measurement ever improved. Continue to step 4.
2. The ref's first parent must equal `HEAD`. Otherwise `needs-you` with reason `iteration result does not follow HEAD`.
3. `git -C <worktree> reset -q <ref>`. A mixed reset moves the branch to the commit the child made and leaves the files alone. The working directory already holds that tree, so nothing is left modified. The factory created no commit object.
4. `restore_workspace_files`, then `git status --porcelain` must be empty, then `git rev-list --count <module base>..HEAD` must be at least 1. The reasons are `worktree is dirty after the run` and `run produced no commit`.

The task-status check of `finish_checks` is skipped for a scored-loop module. A loop that stops leaves attempt tasks that are not `done`.

The workspace files never enter the best commit. `protect_workspace_files` makes git report them unchanged or ignored, and the snapshot is built from git's status.

## Publish

After every module is `done`, publish once with `publish_factory_branch`. Title: `Plan <id>`, clipped to 70 characters. Body file `.cyclopsctl/factory/plans/<id>/pr-body.md`:

```text
<one line per module id and title, in run order>

Cyclopsctl-Factory-Plan: <id>
```

The push destination is the plan branch. A protected destination does not push. On success the plan `state` is `pr-open` and `pullNumber` is stored. The branch prefix is what makes the next poll ignore the pull request.

The plan calls the lesson writer of `docs/prd-factory-03-jobs.md` when its state becomes `pr-open` or `needs-you`. Subject `plan-<id>`. When a module caused the `needs-you`, that module id is not a second line. The plan line's `detail` is the plan `reason`. There is no second writer.

## Desk

`m` with factory focus, on an `open` row:

| Condition | Result |
|---|---|
| A plan for the item exists and is not `review` | `A plan for this item already exists.` |
| Otherwise | Spawn `factory plan draft <ID>` and do not wait |

The spawn is the approve spawn: its own console on Windows, `CYCLOPSCTL_OWN_CONSOLE=1`, the same environment rule. The draft, the module table, and the approve question appear in that window.

The row's state column shows `plan <state>` when the item has a `planId`. The status line shows `job plan issue-12 running` while a plan holds the lock. The detail block lists the modules and their states.

The footer key line for factory focus gains `m plan`.

## Modules

| Piece | Role |
|---|---|
| `src/cyclopsctl/factory/plan.py` | Validate, topo sort, `draft_plan`, approve question, module loop, module finish |
| `src/cyclopsctl/factory/workspace.py` | `reconcile_stale_jobs` learns about plan files. Bootstrap argv takes the cloud and iterate flags |
| `src/cyclopsctl/factory/inbox.py` | Plan view for a row |
| `src/cyclopsctl/desk_tui.py` | Key `m`, plan state in the row |
| `src/cyclopsctl/cli.py` | `factory plan draft`, `factory plan run` |
| `src/cyclopsctl/templates/factory-plan-prompt.md` | Module JSON shape |
| `src/cyclopsctl/templates/factory-module-prd-prompt.md` | One module PRD |

`plan.py` imports `cursor_sdk` only inside the draft and module-PRD functions.

## Tests

Pytest. No network, no real agent, no console window. Git tests use a temporary repo with a local bare `origin`.

`tests/test_factory_plan.py`

- A two-module plan where `ui` depends on `parse` runs `parse` first.
- A cycle, a missing dependency, a self-dependency, six modules, and overlapping `produces` (`src/a.py` and `src`) each fail validation and do not write a file.
- `produces` containing `cyclopsctl.toml` fails validation.
- `iteration` true with `measure` null fails validation. `iteration` false with a measure string fails validation. `direction` `higher` fails validation. `max` passes.
- `approve` on a `propose-fix` row does not create `.cyclopsctl/factory/plans/`.
- Approve answer `n` leaves `state` `review` and does not call the process starter. No terminal leaves `review` and prints the `plan run` line.
- `y` while the job lock is held from another thread leaves `review` and creates no worktree.
- `y` while the desk is busy leaves `review`.
- A cloud-false PRD whose cloud scan is true is repaired once. A second failure sets `needs-you` and does not call bootstrap.
- Bootstrap argv contains `--no-phases`, `--no-mark-cloud`, and `--no-iterate` when both flags are false, `--mark-cloud` when `cloud` is true, and `--iterate` when `iteration` is true. No test reads `bootstrap --help`.
- The module PRD agent's `cwd` is the worktree.
- The second module does not spawn when the first child exits 1.
- A scored-loop module in a temporary repo: the fake run child creates a commit with `git commit-tree` whose parent is `HEAD`, points `refs/cyclopsctl/best/factory-<id>` at it, and leaves that tree in the working directory. After the finish step `HEAD` is that commit, `git status --porcelain` is empty, and the module is `done`. No `git commit` argv was issued by the factory.
- The same module with a best ref whose parent is not `HEAD` sets `needs-you` with reason `iteration result does not follow HEAD`.
- A scored-loop module with no best ref and no new commit sets `needs-you` with reason `run produced no commit`.
- Publish push destination is the plan branch. No argv is the default branch as the push destination. No argv is `gh pr merge`.
- A plan that reaches `needs-you` with reason `run produced no commit` appends one lesson line, subject `plan-<id>`, signal `no-commit`. A plan that reaches `pr-open` appends signal `pr-open` and does not call the agent again.
- The plan prompt and the module PRD prompt, built with a lessons file present, contain no line from it.
- A `running` plan file with the job lock free is reconciled to `needs-you` with reason `job process ended`.
- The main temp repo's current tag, `HEAD`, and `git status --porcelain` stay unchanged.

`tests/test_factory_desk_pane.py`

- `m` on an open row spawns `factory plan draft issue:<n>`. `m` on a row whose plan is `pr-open` spawns nothing.

## Acceptance

```bash
python -m pytest tests/test_factory_plan.py tests/test_factory_workspace.py tests/test_factory_issue_job.py tests/test_factory_desk_pane.py
```

`python -m pytest` passes.

Manual, once, not part of the agent test budget. Press `m` on one issue you are willing to plan, answer `n`, and confirm no worktree and no pull request were created. `git status` in the main checkout shows no branch change.

## Documentation

Update in the same phase: `docs/cli/factory-plan.md` and one CLI bullet in `docs/index.md`. A short subsection in both operator skills. The `m` key in `docs/cli/factory-floor.md`. Do not add a second Build order bullet.

State in that doc: the map is approved before bootstrap, modules run one at a time on one factory branch, a scored-loop module ends on the loop's best commit, and the one-bug approve path is unchanged.
