# PRD: Factory reports

Build order step **8**. Launch this tag after `docs/prd-factory-03-jobs.md` and `docs/archive/prd-audit.md` are done. It does not wait for talk, plan, or studio. The order is the Build order list in `docs/index.md`.

## Overview

Two read-only reports the operator can ask the factory for, and one pull request that touches documentation only.

- `cyclopsctl factory audit` runs `cyclopsctl audit --yes` and prints the report path. It does not scan, does not score findings, and does not change the repository.
- `cyclopsctl factory docs` compares documentation to the code and writes a local report.
- `cyclopsctl factory docs pr` asks for approval and then opens one pull request whose diff is documentation only. A finding that says the code is wrong is listed in the report and is not edited.

This document is a **phase PRD**. It does not replace `docs/archive/prd.md`. Implement it with `cyclopsctl launch --prd docs/prd-factory-07-reports.md` on a new tag. `docs/archive/prd-audit.md` stays the owner of the audit command. This PRD does not move it into the factory package.

## Problem

What the code does after the jobs phase and the audit phase:

- `cyclopsctl audit --yes` writes `.cyclopsctl/audit/findings.json` and `.cyclopsctl/audit/report.md`. It does not load the target `.env`. It needs `CURSOR_API_KEY` in the process environment.
- `audit.py` exports the full-line quote check and the source-file walk.
- The factory can open a pull request for a bug. It does not read `docs/` or `README.md` as a review set.
- The job lock, the worktree helper, and `publish_factory_branch` exist.
- One local agent at a time is the limit this repository has tested on one bridge.
- This repository's main checkout is rarely clean. Handover files and `docs/` carry local edits while a phase is in progress.

An earlier draft tested `cyclopsctl audit --help` to find out whether the audit command existed, refused a docs pull request whenever the main checkout was dirty, cut the docs worktree from local `HEAD`, and kept its own copy of the push and pull-request argv. The first is unnecessary in this build order. The second refuses on this repository every time. The third puts unpushed local commits into the pull request.

## Goals

- `factory audit` exits with the audit child's exit code and prints `Report:` and `Findings:` lines on exit 0.
- A docs report at `.cyclopsctl/factory/docs/report.md` and `.cyclopsctl/factory/docs/findings.json`.
- Each kept docs finding quotes one full line from a doc and one full line from a source file. Python drops a finding when either line is absent.
- Kind `doc` means the doc should change. Kind `code` means the doc describes behavior the code does not have, and the code is what a person should look at. Kind `code` is never in the pull request.
- The pull request branch starts with `factory/docs-`. A changed path outside the kept doc paths fails the publish and does not push.
- The docs worktree starts from the fetched default branch. Every finding is checked again against that tree before the agent runs.
- The main checkout's current branch, `HEAD`, and working tree stay unchanged, whether or not it is clean.

## Non-goals

- Reimplementing the audit index, the scanners, the quote check, or the merge pass.
- Parsing audit severities or discarding audit rows.
- Writing `lessons.jsonl` from either report. Turning an audit finding into a factory job or a plan.
- Editing source files, tests, or config from the docs commands.
- Starting an issue job or a plan from a `code` finding or from a lesson line.
- Reading `lessons.jsonl` as a document to fix.
- A pull request that edits prompt templates, `ai-context.md`, or `.cursor/rules` in order to store a repeated signal.
- More than four doc slices, more than 15 files in a slice, or two agents at once.
- A comment on GitHub issues.
- Loading the target `[routing]` table. The worker model is the Composer standard preset.
- A setup question. The commands are the surface.

## Rollout safety

- `audit.py` is imported for two helpers. It is not edited.
- No orchestrator module is edited. The desk gains one key in factory focus, and it spawns a process.
- The reports write only under `.cyclopsctl/`. The pull request command writes only in its own worktree.
- A docs pull request never starts without a typed `y` or an explicit `--yes`.

## Factory audit

```text
cyclopsctl factory audit [--project-root PATH]
```

Works without a terminal and on every platform. It takes no lock. It reads files and writes under `.cyclopsctl/audit/`.

The command calls `load_project_env(<project root>)` first. The audit child does not read `.env`, so a key that lives only there reaches it through the inherited environment.

Child argv:

```text
<sys.executable> -m cyclopsctl audit --yes --project-root <root>
```

The child uses the parent environment. stdin is `DEVNULL`. stdout and stderr are inherited so the audit plan and report text stay visible. The process starter is injected in tests. The factory exit code is the child exit code.

After exit 0, print `Report: .cyclopsctl/audit/report.md`. Then read `.cyclopsctl/audit/findings.json`. An object with a list at `findings` prints `Findings: <len>`. A missing file, invalid JSON, or a missing list prints `Findings: unavailable` and still exits 0.

Exit codes other than 0 print neither line. The child already wrote its own stderr.

The factory does not write the audit files itself.

## Docs report

```text
cyclopsctl factory docs [--project-root PATH]
```

No lock. `load_project_env` first. No API key, or an SDK without `tools`, exits 1 before a worker and writes nothing.

### Index

Include `README.md` when it exists, and every `*.md` file under `docs/`, except anything under `docs/archive/`. Skip a file larger than 100000 bytes, a symlink, and a file that is not valid UTF-8. Do not follow a directory symlink.

Order the remaining paths by POSIX relative path, ascending. Fill slices of 15. A fifth slice and anything after it is counted as not reviewed. The report states that count.

Source files the agent may quote come from the source-file walk `audit.py` exports, with the same skipped directories and the 100000-byte cap, excluding the doc paths above. `.cyclopsctl` is one of the skipped directories. That skip includes `.cyclopsctl/factory/lessons.jsonl`, so the file is not a doc slice and not a source quote. The agent chooses which source files to open with the read tools. Python does not pre-select them.

### Worker

One slice at a time. Local agent, `tools=["read", "grep", "glob", "ls"]`, empty `setting_sources`, Composer standard preset, timeout 300 seconds, `cwd` the project root.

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

Python keeps a finding only when `docPath` is in the slice, `docLine` is one full line of that file, `codePath` is a source file from the index rules, and `codeLine` is one full line of that file. The line match is the quote check `audit.py` exports, with a one-line quote: newlines normalized, trailing whitespace ignored, leading whitespace counted. A line that is only a substring of a longer line is dropped.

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

## Docs pull request

```text
cyclopsctl factory docs pr [--project-root PATH] [--yes]
```

Refusals, in order. Each exits 1, names the reason, and creates no branch and no worktree.

| Check | Message |
|---|---|
| The factory is set up | `Run cyclopsctl factory setup first.` |
| The report exists | `Run cyclopsctl factory docs first.` |
| `complete` is true | `The docs report is incomplete.` |
| At least one kind `doc` finding | `No doc finding to fix.` |
| `git config user.name` and `git config user.email` are both set | `Set git user.name and user.email.` |
| `CURSOR_API_KEY` after `load_project_env`, and the SDK accepts `tools` | the issue job's messages |
| A terminal, or `--yes` | `Re-run with --yes.` |

A terminal asks `Open a docs pull request for <n> findings? [y/N]`. Empty input and `n` exit 0 and change nothing. `--yes` skips the question.

The main checkout is not required to be clean. Nothing in it is read after this point except the report.

Then, in order:

1. `take_job_lock`. Held: exit 1 with `A factory job is already running.` The lock is released when the command ends. The command starts no `cyclopsctl run`, so the desk idle rule does not apply, as for a land.
2. The issue job's `gh repo view` pre-check: push access, and the branch is not protected.
3. Worktree `<parent>/<dirname>-factory-docs`, branch `factory/docs-<UTC yyyymmddTHHMMSSZ>`, created by the workspace helper from `origin/<default>`. An existing path exits 1.
4. Take at most 20 kind `doc` findings, in file order. Ignore kind `code`. Check each one again against the worktree: `docLine` is a full line of `docPath` there, and `codeLine` is a full line of `codePath` there. A finding that fails is dropped and counted. The report was written from the main checkout, which can be ahead of or behind the default branch.
5. No finding left: remove the worktree and the branch with `git worktree remove` and `git branch -D`, and exit 1 with `No finding still applies on <default>.` Nothing was changed in it, so this is the one place the factory removes a worktree.
6. One local agent, `cwd` the worktree, Composer preset, timeout 600 seconds, empty `setting_sources`, `disallowed_tools=["shell", "mcp"]`. It needs the edit tool, so it does not get the read-only allowlist. It cannot run a command. Prompt: `src/cyclopsctl/templates/factory-docs-pr-prompt.md`. It lists the kept findings and says to edit only those doc files so the quoted doc line matches the quoted code line. It says not to edit the code file.
7. `git -C <worktree> status --porcelain` paths must be a subset of the doc paths named by the kept findings. `README.md` is allowed only when a finding names it. Any other path, or no change at all: do not commit, do not push, print the offending paths, exit 1, and leave the worktree.
8. `git -C <worktree> add -- <those paths>` and `git -C <worktree> commit -m "Update docs from the factory review"`. This is the one commit the factory makes itself. No child run exists to make it.
9. `publish_factory_branch` with title `Update docs` and this body file:

```text
Docs review. Code conflicts in the local report were not edited.

Cyclopsctl-Factory-Plan: docs
```

The push destination is the docs branch. A protected destination does not push. No `gh pr merge`. The label and the `factory/` prefix make the next poll ignore the pull request.

Exit 0 prints the pull request url.

## Desk

`u` with factory focus spawns `factory audit` in its own console, the way the approve spawn does, and does not wait. The key does nothing but show `An audit is already running.` while a child it spawned is still alive.

The factory pane's status block gains one line when `.cyclopsctl/audit/findings.json` exists: `Audit <UTC date> findings <n>`, read with the standard library. The pane does not parse the report.

The docs commands have no key. They are run from a shell.

## Modules

| Piece | Role |
|---|---|
| `src/cyclopsctl/factory/audit_hook.py` | Child argv, summary lines |
| `src/cyclopsctl/factory/docs_review.py` | Index, slices, line check, report |
| `src/cyclopsctl/factory/docs_pr.py` | Refusals, worktree, second line check, path check, commit, publish call |
| `src/cyclopsctl/desk_tui.py` | Key `u`, the audit line |
| `src/cyclopsctl/cli.py` | `factory audit`, `factory docs`, `factory docs pr` |
| `src/cyclopsctl/templates/factory-docs-prompt.md` | Finding JSON |
| `src/cyclopsctl/templates/factory-docs-pr-prompt.md` | Edit instruction |

`audit_hook.py` does not import `cursor_sdk`. `docs_review.py` and `docs_pr.py` import it only inside the function that creates an agent.

## Tests

Pytest. No network, no real agent, no scanner. Git tests use a temporary repo with a local bare `origin`.

`tests/test_factory_audit_hook.py`

- One child is spawned whose argv ends with `audit`, `--yes`, `--project-root`, and the root. No argv contains `--help`.
- A key present only in the project `.env` is in the child environment.
- Child exit 0 and a findings file with two objects prints `Report: .cyclopsctl/audit/report.md` and `Findings: 2`.
- Child exit 2 prints neither summary line and the factory exits 2.
- Child exit 0 and a missing findings file prints `Findings: unavailable` and exits 0.
- The hook does not create or modify files under `.cyclopsctl/audit/`. The test writes the findings file itself.
- `factory audit` is not rewritten to `launch`.

`tests/test_factory_docs.py`

- A tree with `docs/archive/old.md`, a 200 KB markdown file, `docs/cli/real.md`, and `README.md` slices only `README.md` and `docs/cli/real.md`. The archive file and the large file are not sent.
- A fifth slice's files count as not reviewed when 61 markdown files exist outside `docs/archive`.
- A finding whose `docLine` is a substring of a longer line is dropped with reason `doc line`. A full line is kept.
- A finding whose `codePath` is `.cyclopsctl/factory/lessons.jsonl` is dropped with reason `code path`.
- Kind `code` is in the report section `Code conflicts` and is absent from the pull-request prompt.
- Two slices run one after another. The create-agent call count equals the slice count. The calls are not overlapping: the test records start and finish on one thread.
- A missing API key writes no report file.

`tests/test_factory_docs_pr.py`

- `docs pr` with only kind `code` exits 1 and does not create a worktree.
- `docs pr` with a dirty main repo does not refuse for that reason, and the dirty file is unchanged afterwards.
- No terminal and no `--yes` exits 1.
- A missing `user.email` exits 1 before the worktree step.
- The worktree is created from `origin/<default>`: a commit that exists only on the local default branch is not an ancestor of the worktree `HEAD`.
- A finding whose `docLine` exists in the main checkout and not on `origin/<default>` is dropped. When it was the only one, the worktree and the branch are removed and the exit code is 1.
- The agent create call receives `disallowed_tools=["shell", "mcp"]` and no `tools`.
- A worktree diff that contains `src/app.py` does not commit, does not push, and exits 1.
- A worktree diff that contains only `docs/cli/real.md` produces one commit and calls `publish_factory_branch` with a branch that starts with `factory/docs-`. No argv is the default branch as the push destination.
- The job lock held from another thread makes `docs pr` exit 1 with no worktree.
- The main repo `HEAD` is unchanged.

`tests/test_factory_desk_pane.py`

- `u` spawns `factory audit` once. A second `u` while the first child is alive spawns nothing.
- A findings file with three findings adds the `Audit` line with `findings 3`.

## Acceptance

```bash
python -m pytest tests/test_factory_audit_hook.py tests/test_factory_docs.py tests/test_factory_docs_pr.py tests/test_factory_desk_pane.py
```

`python -m pytest` passes.

Manual, once, not part of the agent test budget. Run `cyclopsctl factory docs` on this repository with a real key. The command exits 0 or 130. `git status` on the main checkout shows no branch change and no change outside `.cyclopsctl/factory/docs/`. Do not run `factory docs pr` unless you intend to open a documentation pull request.

## Documentation

Update in the same phase: `docs/cli/factory-docs.md`, a short section in `docs/cli/factory-floor.md` for `factory audit` and the `u` key, and CLI bullets in `docs/index.md`. A short subsection in both operator skills. Do not add a second Build order bullet.

State in those docs: the factory hook runs `cyclopsctl audit` and does not turn findings into pull requests, the docs report separates doc updates from code conflicts, and the pull request can contain documentation paths only.
