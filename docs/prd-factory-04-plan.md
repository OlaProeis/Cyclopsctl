# PRD: Factory plan

Factory sequence **4 of 8**. Launch this tag after sequence 2. It does not wait for sequence 3. The order is the Factory sequence list in `docs/index.md`.

## Overview

Add a plan gate for work that is more than one bug. A read-only agent proposes up to five modules. Python checks the dependency graph and the paths. A person approves the map. The factory then writes one PRD per module and runs those PRDs in order, in one worktree, on one `factory/` branch, and opens one pull request at the end.

The sequence 2 approve key stays the one-bug path. This gate starts from the floor key `m`, or from sequence 5.

This document is a **phase PRD**. It does not replace `docs/archive/prd.md`. Implement it with `cyclopsctl launch --prd docs/prd-factory-04-plan.md` on a new tag, after `docs/prd-factory-02-floor.md` is done.

## Problem

What the code does after sequence 2:

- An approved high-confidence bug becomes one short PRD and one pull request.
- A feature stays on the human row. There is no map, no module order, and no shared branch for a multi-step change.
- Bootstrap already accepts `--no-phases`, `--mark-cloud`, and `--no-mark-cloud`. `--yes` does not answer those questions. An explicit flag does.
- `paths_overlap` in `src/cyclopsctl/tasks/paths.py` is true when two repo-relative paths are equal or one is a directory prefix of the other.

## Goals

- A plan file records modules, dependencies, paths, and whether each module wants cloud marking or a scored loop.
- Python rejects a cycle, a missing dependency, a self-dependency, and two modules whose `produces` paths overlap.
- The run order is a topological sort. Ties break by module id, ascending.
- Each module is bootstrapped and run to a clean extra commit before the next module starts.
- One pull request is opened after the last module. The head branch starts with `factory/`. The default branch is not the push destination.
- The main checkout's `HEAD`, branch name, and task-store current tag stay unchanged.

## Non-goals

- Sending a sequence 2 one-bug approval through this gate.
- More than five modules, or more than one pull request for one plan.
- Running two modules at the same time.
- A module with no `produces` paths.
- Phase gates inside a module PRD.
- A factory commit of its own. The child `cyclopsctl run` creates the commits.
- Copying `.env` into the worktree.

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

`id` for a floor item is `issue-<number>` or `pull-<number>`. `delivery` is the string `one-pr`. Any other delivery value fails validation.

Module `id` matches `^[a-z][a-z0-9-]{0,30}$`. Ids are unique.

`produces` has 1 to 20 entries. Each entry is relative, uses forward slashes, and contains no empty segment, no `.` segment, and no `..` segment. It does not start with `.env` or `.cyclopsctl`.

`dependsOn` lists module ids in the same plan. It does not include the module's own id. An unknown id fails validation.

`paths_overlap` across two modules' `produces` lists fails validation. Name both ids in the error.

`cloud` and `iteration` are booleans. `iteration` true requires `measure` to be a one-line string of 1 to 200 characters and `direction` to be `higher` or `lower`. `iteration` false requires `measure` and `direction` to be JSON `null`.

`verify` is one line, 1 to 200 characters. Every module uses that command. The plan has one verify command, not one per module.

`state` is `review`, `running`, `pr-open`, or `needs-you`. Module `state` is `pending`, `running`, `done`, or `needs-you`.

One to five modules. Zero modules fails validation. Six modules fails validation.

Cycle check is a topological sort. A cycle fails validation and names the ids on the cycle.

## Draft

Floor key `m` on a disposition `open` issue or pull request suspends the Live view and drafts a plan. `a` does not draft a plan and does not call this module. A test covers that.

The brief is `.cyclopsctl/factory/plans/<id>.brief.md` with the item title, url, body, class, and summary. The verify command is chosen the same way sequence 2 chooses a test command: `[verification] command` from the main `cyclopsctl.toml` when that key exists, otherwise the first non-empty README line that starts with `pytest`, `python -m pytest`, `cargo test`, or `npm test`. When none exists, stop with `no test command found` and do not call the agent.

Prompt: `src/cyclopsctl/templates/factory-plan-prompt.md`. Read-only tools, Composer preset, timeout 300 seconds, `cwd` the project root. The reply is JSON:

```json
{"modules": []}
```

Each module object has `id`, `title`, `dependsOn`, `produces`, `contract`, `cloud`, `iteration`, `measure`, and `direction`. `contract` is one sentence, at most 240 characters. `title` is at most 80 characters.

Python validates. A failure sends one repair message that quotes the validator error. A second failure prints the error and does not write the plan file.

A valid plan is written with `state` `review` and every module `pending`. The branch is `factory/<id>`.

The screen then prints one row per module in run order: id, depends-on, produces, cloud, iteration. The question is `Approve this plan and run it? [y/N]`. Empty input, `n`, and EOF leave `state` at `review` and do not create a worktree. `y` sets `state` to `running` and starts the run. This question is asked only on a Windows TTY. Any other platform exits 1 with `Approve the plan from a Windows terminal.` and leaves a `review` file in place when the draft succeeded.

`cyclopsctl factory plan --id ID` shows the same question for an existing `review` plan. `--id` on a missing file exits 1.

While a plan for that item is `running`, sequence 2 `a` prints `A plan is in progress.` and does not start the one-bug job.

Setup must already be complete. Otherwise exit 1 with `Run cyclopsctl factory setup first.`

## Module PRD

For each module, write `.cyclopsctl/factory/plans/<id>/<module-id>.md` with a second read-only agent, prompt `src/cyclopsctl/templates/factory-module-prd-prompt.md`, timeout 300 seconds. The prompt includes the module fields, the verify command, and the contracts of the modules it depends on.

Python accepts the PRD only when:

- The first line starts with `# `.
- The text contains `## Non-goals`.
- The text contains a line `Verify: <the plan verify command>`.
- `scan_prd_text` reports phases false.
- When `cloud` is false, `scan_prd_text` reports cloud false.
- When `iteration` is true, the text contains `Measure: <measure>` and `Direction: higher` or `Direction: lower` matching the module.
- Length is 200 to 20000 characters.

One repair, then that module and the plan go to `needs-you` and later modules do not start.

## Run

Worktree path: `<parent of project root>/<directory name>-factory-<id>`. Create it once, from `HEAD`, with:

```text
git worktree add -b <branch> <path> HEAD
```

Store `baseSha` and `worktree`. An existing path or an existing branch sets the plan to `needs-you` and does not delete anything.

Copy the main `cyclopsctl.toml` when it exists. Do not copy `.env`.

Modules run in topological order. For each pending module, copy its PRD to `<worktree>/prd.md`, then start a child with the sequence 2 console and environment rules (`CYCLOPSCTL_OWN_CONSOLE=1`, bridge variables removed, Windows `new_console_popen_kwargs()`, stdin `DEVNULL`).

Bootstrap argv:

```text
<sys.executable> -m cyclopsctl bootstrap --from-prd prd.md --tag factory-<module-id> --yes --no-phases --project-root <worktree>
```

Plus `--mark-cloud` when `cloud` is true, otherwise `--no-mark-cloud`.

Plus `--iterate` when `iteration` is true, or `--no-iterate` when `iteration` is false, only if `cyclopsctl bootstrap --help` contains that flag. Help text is an injected string in tests. When `iteration` is true and the help text has no `--iterate`, set the module to `needs-you` with reason `cyclopsctl has no --iterate flag` before the child starts.

On bootstrap exit 0, count tasks on that tag in the worktree. Zero, or more than `floor.maxJobTasks` (default 8), sets `needs-you` with reason `task count <n>` and stops the plan.

Run argv:

```text
<sys.executable> -m cyclopsctl run --tag factory-<module-id> --cycles <count> --project-root <worktree>
```

A non-zero child sets `needs-you` with reason `bootstrap exited <code>` or `run exited <code>`. A dirty worktree, or a `HEAD` equal to the SHA at the start of that module, sets `needs-you` with reason `run produced no commit` or `worktree is dirty after the run`. The factory does not commit.

A `needs-you` module leaves later modules `pending` and the plan `needs-you`. The worktree stays.

## Publish

After every module is `done`, publish once. Add `publish_factory_branch` in `src/cyclopsctl/factory/publish.py` and move sequence 2's push, label, and `gh pr create` argv into it. `issue_job.py` calls it. Sequence 2 tests keep the same argv.

The plan call uses the plan branch, this title, and this body. Title: `Plan <id>`, clipped to 70 characters. Body file `.cyclopsctl/factory/plans/<id>/pr-body.md`:

```text
<one line per module id, in run order>

Cyclopsctl-Factory-Plan: <id>
```

The push destination is the plan branch. A protected destination does not push. The label remains `cyclopsctl-factory`. On success the plan `state` is `pr-open` and `pullNumber` is stored. The branch prefix and the label are what make the next listener poll ignore the pull request.

The main checkout is not the worktree and is not the temporary directory. Its `HEAD` and current branch name stay the same.

## Modules

| Piece | Role |
|---|---|
| `src/cyclopsctl/factory/plan.py` | Validate, topo sort, draft, approve question, module loop |
| `src/cyclopsctl/factory/publish.py` | Shared push and pull-request create |
| `src/cyclopsctl/factory/floor.py` | Key `m` |
| `src/cyclopsctl/cli.py` | `factory plan --id` |
| `src/cyclopsctl/templates/factory-plan-prompt.md` | Module JSON shape |
| `src/cyclopsctl/templates/factory-module-prd-prompt.md` | One module PRD |

`plan.py` imports `cursor_sdk` only inside the draft and PRD functions.

## Tests

Pytest. No network, no real agent, no console window. Git tests use a temporary repo.

`tests/test_factory_plan.py`

- A two-module plan where `ui` depends on `parse` runs `parse` first.
- A cycle, a missing dependency, a self-dependency, six modules, and overlapping `produces` (`src/a.py` and `src`) each fail validation and do not write a file.
- `iteration` true with `measure` null fails validation. `iteration` false with a measure string fails validation.
- `a` on a `propose-fix` row does not create `.cyclopsctl/factory/plans/`.
- Approve answer `n` leaves `state` `review` and does not call the process starter.
- A cloud-false PRD whose cloud scan is true is repaired once. A second failure sets `needs-you` and does not call bootstrap.
- Bootstrap argv contains `--no-phases` and `--no-mark-cloud` when `cloud` is false, and `--mark-cloud` when `cloud` is true.
- Help text without `--iterate`, and a module with `iteration` true, sets `needs-you` with reason `cyclopsctl has no --iterate flag` and does not spawn.
- Help text that contains `--no-iterate`, and a module with `iteration` false, includes `--no-iterate` in the argv.
- The second module does not spawn when the first child exits 1.
- Publish push destination is the plan branch. No argv is the default branch as the push destination. No argv is `gh pr merge`.
- The main temp repo's current tag and `HEAD` stay unchanged.

## Acceptance

```bash
python -m pytest tests/test_factory_plan.py tests/test_factory_issue_job.py
```

`python -m pytest` passes.

Manual, once, not part of the agent test budget. Press `m` on one issue you are willing to plan, answer `n`, and confirm no worktree and no pull request were created. `git status` in the main checkout shows no branch change.

## Documentation

Update in the same phase: `docs/cli/factory-plan.md` and one CLI bullet in `docs/index.md`. A short subsection in both operator skills. Do not add a second Factory sequence bullet.

State in that doc: the map is approved before bootstrap, modules run one at a time on one factory branch, and the one-bug key is unchanged.
