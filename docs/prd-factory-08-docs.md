# PRD: Factory docs

Factory sequence **8 of 8**. Launch this tag after sequence 2. It does not wait for sequences 3, 4, 5, 6, or 7. The order is the Factory sequence list in `docs/index.md`.

## Overview

`cyclopsctl factory docs` compares documentation to the code and writes a local report. A second command, `cyclopsctl factory docs pr`, asks for approval and then opens one pull request whose diff is documentation only.

A finding that says the code is wrong is listed in the report and is not edited. This slice does not start a code job from that finding.

This document is a **phase PRD**. It does not replace `docs/archive/prd.md`. Implement it with `cyclopsctl launch --prd docs/prd-factory-08-docs.md` on a new tag, after `docs/prd-factory-02-floor.md` is done. The listener's self filter already ignores a `factory/` branch and the label `cyclopsctl-factory`.

## Problem

What the code does after sequence 2:

- The factory can open a pull request for a bug. It does not read `docs/` or `README.md` as a review set.
- Sequence 6, when installed, caps workers at 15 files and checks that a quote is a real line. This command uses that same cap and the same kind of quote check. It does not call `cyclopsctl audit`.
- One local agent at a time is the limit this repository has tested on one bridge. This command runs slices one after another.

## Goals

- A report at `.cyclopsctl/factory/docs/report.md` and `.cyclopsctl/factory/docs/findings.json`.
- Each kept finding quotes one full line from a doc and one full line from a source file. Python drops a finding when either line is absent.
- Kind `doc` means the doc should change. Kind `code` means the doc describes behavior the code does not have, and the code is what a person should look at. Kind `code` is never in the pull request.
- The pull request branch starts with `factory/docs-`. Paths outside the kept doc paths fail the publish and do not push.
- The main checkout's current branch and `HEAD` stay unchanged. The doc edit happens in a worktree.

## Non-goals

- Editing source files, tests, or config from this command.
- Starting a sequence 2 job or a sequence 4 plan from a `code` finding.
- More than four slices, more than 15 files in a slice, or two agents at once.
- A comment on GitHub issues.
- Loading the target `[routing]` table. The worker model is the Composer standard preset.

## Index

Include `README.md` when it exists, and every `*.md` file under `docs/`, except anything under `docs/archive/`. Skip a file larger than 100000 bytes, a symlink, and a file that is not valid UTF-8. Do not follow a directory symlink.

Order the remaining paths by POSIX relative path, ascending. Fill slices of 15. A fifth slice and anything after it is counted as not reviewed. The report states that count.

Source files the agent may quote are the UTF-8 files outside `.git`, `.cyclopsctl`, `.cursor`, `node_modules`, `dist`, `build`, `target`, `vendor`, `.venv`, `venv`, and `__pycache__`, excluding the doc paths above and excluding files larger than 100000 bytes. The agent chooses which ones to open with the read tools. Python does not pre-select them.

## Worker

One slice at a time. Local agent, `tools=["read", "grep", "glob", "ls"]`, empty `setting_sources` when the SDK accepts it, Composer standard preset, timeout 300 seconds, `cwd` the project root. No API key exits 1 before a worker and writes nothing.

Prompt: `src/cyclopsctl/templates/factory-docs-prompt.md`. It names the slice paths and asks for JSON:

```json
{
  "findings": [
    {
      "kind": "doc",
      "docPath": "docs/cli/example.md",
      "docLine": "The exact line from that file.",
      "codePath": "src/example.py",
      "codeLine": "The exact line from that file.",
      "summary": "The doc names a flag the function does not accept."
    }
  ]
}
```

`kind` is `doc` or `code`. `summary` is one sentence, at most 240 characters. Paths are repo-relative.

Python keeps a finding only when `docPath` is in the slice, `docLine` is one full line of that file, `codePath` is a source file from the index rules, and `codeLine` is one full line of that file. Match lines the way a person would after stripping a trailing carriage return. A line that is only a substring of a longer line is dropped.

Dropped reasons are recorded as counts: `not in slice`, `doc line`, `code path`, `code line`, `kind`, `summary`. A slice whose reply is not JSON counts as a failed slice and adds nothing. Other slices still run.

The findings file:

```json
{
  "version": 1,
  "complete": true,
  "notReviewed": 0,
  "dropped": {"doc line": 1},
  "findings": []
}
```

`complete` is false when a slice failed or the run was interrupted. `report.md` starts with `Incomplete.` in that case. Otherwise it starts with `Docs review.` Then a count line, the not-reviewed count, and one section `Doc updates` for kind `doc` and one section `Code conflicts` for kind `code`. Each entry shows the summary, both paths, and both lines in fences.

Write both files with `write_atomic` after the last slice. A failure before any kept finding still writes the files with an empty list when at least one slice finished. An API-key failure before the first worker writes neither file.

Ctrl+C sets `complete` false, keeps the findings gathered so far, and exits 130.

## Pull request

```text
cyclopsctl factory docs pr [--project-root PATH] [--yes]
```

Refuse when the report is missing, `complete` is false, or there is no kind `doc` finding. Exit 1 and name the reason. Do not create a branch.

A dirty main worktree (`git status --porcelain` non-empty, excluding nothing) exits 1 with `worktree is dirty` and does not start.

A TTY asks `Open a docs pull request for <n> findings? [y/N]`. Empty input and `n` exit 0 and change nothing. Non-TTY without `--yes` exits 1 and changes nothing. `--yes` skips the question.

Take at most 20 kind `doc` findings, in file order. Ignore kind `code`.

Worktree: `<parent>/<dirname>-factory-docs`. Branch: `factory/docs-<UTC yyyymmddTHHMMSSZ>`. Create it from `HEAD` the same way sequence 4 creates a plan worktree. An existing path exits 1.

One read-only-tools agent is the wrong shape here, because the doc files must change. This agent is local, Composer preset, timeout 600 seconds, and the default tool set (do not pass the read-only allowlist). Prompt: `src/cyclopsctl/templates/factory-docs-pr-prompt.md`. It lists the kept findings and says to edit only those doc files so the quoted doc line matches the quoted code line. It says not to edit the code file.

After the agent exits 0, `git -C <worktree> status --porcelain` paths must be a subset of the doc paths named by those findings. `README.md` is allowed only when a finding names it. Any other path, a dirty path outside that set, or no change at all, sets the run to stop: do not commit, do not push, print the offending paths, exit 1, and leave the worktree.

When the paths are a subset and there is a change, commit inside the worktree with message `Update docs from the factory review`. Then push and open the pull request from `docs_pr.py` with this argv. Do not import the plan module.

```text
git push -u origin HEAD:<branch>
gh pr create --repo OWNER/REPO --base <default> --head <branch> --title "Update docs" --body-file <body>
```

Create the label `cyclopsctl-factory` when it is missing, using the same create argv as sequence 2, then `gh pr edit <pull> --repo OWNER/REPO --add-label cyclopsctl-factory`.

Body file:

```text
Docs review. Code conflicts in the local report were not edited.

Cyclopsctl-Factory-Plan: docs
```

The push destination is the docs branch. A protected destination does not push. No `gh pr merge`.

The main checkout `HEAD` and branch name stay unchanged.

## Modules

| Piece | Role |
|---|---|
| `src/cyclopsctl/factory/docs_review.py` | Index, slices, quote check, report |
| `src/cyclopsctl/factory/docs_pr.py` | Approval, worktree, path check, publish |
| `src/cyclopsctl/cli.py` | `factory docs` and `factory docs pr` |
| `src/cyclopsctl/templates/factory-docs-prompt.md` | Finding JSON |
| `src/cyclopsctl/templates/factory-docs-pr-prompt.md` | Edit instruction |

`docs_review.py` imports `cursor_sdk` only inside the worker function. The index and the quote check run with no SDK.

## Tests

Pytest. No network and no real agent.

`tests/test_factory_docs.py`

- A tree with `docs/archive/old.md`, a 200 KB markdown file, `docs/cli/real.md`, and `README.md` slices only `README.md` and `docs/cli/real.md`. The archive file and the large file are not sent.
- A fifth slice's files count as not reviewed when 61 markdown files exist outside `docs/archive`.
- A finding whose `docLine` is a substring of a longer line is dropped with reason `doc line`. A full line is kept.
- Kind `code` is in the report section `Code conflicts` and is absent from the pull-request prompt.
- Two slices run one after another. The create-agent call count equals the slice count. The calls are not overlapping: the test records start and finish on one thread.
- A missing API key writes no report file.
- `docs pr` with only kind `code` exits 1 and does not create a worktree.
- `docs pr` with a dirty main repo exits 1.
- Non-TTY `docs pr` without `--yes` exits 1.
- A worktree diff that contains `src/app.py` does not push and exits 1.
- A worktree diff that contains only `docs/cli/real.md` pushes `HEAD:factory/docs-<stamp>` and does not push the default branch.
- The main repo `HEAD` is unchanged.

## Acceptance

```bash
python -m pytest tests/test_factory_docs.py
```

`python -m pytest` passes.

Manual, once, not part of the agent test budget. Run `cyclopsctl factory docs` on this repository with a real key. The command exits 0 or 130. `git status` on the main checkout shows no branch change and no change outside `.cyclopsctl/factory/docs/`. Do not run `factory docs pr` unless you intend to open a documentation pull request.

## Documentation

Update in the same phase: `docs/cli/factory-docs.md` and one CLI bullet in `docs/index.md`. A short subsection in both operator skills. Do not add a second Factory sequence bullet.

State in that doc: the report separates doc updates from code conflicts, and the pull request can contain documentation paths only.
