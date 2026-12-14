# PRD: Factory studio

Build order step **7**. Launch this tag after `docs/prd-factory-05-plan.md` is done. The order is the Build order list in `docs/index.md`.

## Overview

`cyclopsctl factory studio` asks for an app or a game, recommends a stack, asks three short answers, and hands the brief to the plan gate. The studio does not bootstrap and does not open a pull request. The plan gate does that after the plan is approved.

Rust is the recommendation for a CLI, a parser, an agent, or a game that has no page. A page someone opens in a browser is TypeScript with Vite and React. The operator can flip that recommendation before the brief is written. One plan uses one stack.

This document is a **phase PRD**. It does not replace `docs/archive/prd.md`. Implement it with `cyclopsctl launch --prd docs/prd-factory-06-studio.md` on a new tag.

## Problem

What the plan phase does:

- `validate_plan` checks modules, paths, and dependencies.
- `draft_plan(project_root, plan_id, brief_path, verify)` drafts from a brief file and a verify command.
- A terminal question approves a `review` plan and runs it.
- Drafting from the pane key `m` starts from an existing GitHub item and a verify command found in the repo.
- A plan run creates its worktree from `origin/<default>` and ends with a pull request against the default branch.
- Nothing asks for a new product, and nothing writes a brief that names Rust or a web stack.

## Goals

- A terminal collects a description and three sentences, and shows one stack recommendation.
- Enter keeps the recommendation. `s` switches it to the other stack before the brief is written.
- The brief's verify command is `cargo test` for Rust and `npm test` for the web stack.
- The studio calls `draft_plan` with that brief. The plan's `verify` field is the brief verify command.
- A refused plan stays `review`. The studio does not start a run on its own.
- A repository that could not finish a plan is refused before any question is asked.

## Non-goals

- A third stack, a mixed Rust and web plan, or a free-typed stack.
- A verify command other than `cargo test` or `npm test`.
- Studio code that calls `git worktree`, `cyclopsctl bootstrap`, or `gh pr create`.
- Creating a GitHub repository, a first commit, or a remote.
- Installing Rust or Node.
- Desk keys. Studio is its own command.
- Reading `lessons.jsonl`. Choosing the stack from a previous job.

## Rollout safety

One new module and one new subcommand. `studio.py` is imported only inside its own handler. The plan module gains no new branch. The desk is not edited.

## Command

```text
cyclopsctl factory studio [--project-root PATH]
```

`factory` is already a known command. `studio` is a subcommand. It must not be rewritten to `launch`. It runs on every platform.

Checks, in order. Each failure exits 1, prints the message, and writes nothing.

| Check | Message |
|---|---|
| The factory is set up | `Run cyclopsctl factory setup first.` |
| stdin and stdout are terminals | `The factory studio requires a terminal.` |
| `CURSOR_API_KEY` is set after `load_project_env`, and the SDK accepts `tools` | `Set CURSOR_API_KEY in .env.` or `Upgrade cursor-sdk.` |
| `git ls-remote --exit-code origin HEAD` exits 0 | `Push an initial commit first.` |

The last check is there because a plan worktree starts from the fetched default branch and a pull request needs a base. An empty GitHub repository has neither. The check runs before the first question, so nobody types a description that cannot be used.

## Questions

The prompts are sequential `input()` calls. Empty input on a required field asks again. `q` exits 0 and writes nothing.

| Step | Input |
|---|---|
| Description | 20 to 2000 characters |
| Stack | Enter keeps the recommendation. `s` flips it. Any other answer asks again |
| Audience | 1 to 200 characters, one line |
| First slice | 1 to 200 characters, one line |
| Out of scope | 1 to 200 characters, one line |

The stack recommendation is one read-only agent call, Composer preset, timeout 120 seconds, tools `["read", "grep", "glob", "ls"]`, empty `setting_sources`. Prompt file: `src/cyclopsctl/templates/factory-studio-stack-prompt.md`. That file states both rules: recommend `rust` for a CLI, a parser, an agent, or a game with no page; recommend `web` when the description includes a page, a site, or an account someone opens. The reply is JSON `{"stack":"rust","reason":"..."}` or `{"stack":"web","reason":"..."}`. `reason` is one sentence, at most 200 characters. An invalid reply is repaired once. A second failure exits 1 and writes nothing.

Python accepts only `rust` or `web`. The screen prints the stack and the reason before the Enter or `s` answer.

After the stack answer, the tool for that stack must be on `PATH`: `cargo` for Rust, `npm` for the web stack. Missing: exit 1 with `cargo was not found on PATH.` or `npm was not found on PATH.` and write nothing. Every task in the plan runs that verify command. Without the tool, every task fails after the agent time is spent.

## Brief

Plan id is `studio-<slug>`, where the slug is the first 40 characters of the description, lowercased, with runs outside `a-z0-9` replaced by `-`, then stripped of leading and trailing `-`. An empty slug is `app`. An existing plan id gains a suffix `-2`, then `-3`, up to `-5`. A sixth collision exits 1 with `studio plan id already exists`.

Write `.cyclopsctl/factory/plans/<id>.brief.md`:

```text
# Brief

Stack: Rust
Verify: cargo test
Audience: AUDIENCE
First slice: FIRST
Out of scope: OUT

## Description

DESCRIPTION
```

The web stack writes these three lines instead of the first two:

```text
Stack: TypeScript, Vite, React
Verify: npm test
Test script: the package.json test script runs the tests once and exits
```

The third line is there because a test runner that waits for file changes never returns, and the verify step would time out.

## Plan

Call `draft_plan` with this brief and this verify command. Do not use `select_verify_command`. The draft prompt receives the brief file.

The plan object has one `verify` field. `draft_plan` sets that field from its argument, so no module can carry another command. A model reply that cannot be validated follows the plan gate's one-repair rule.

On a valid `review` plan, call the plan gate's approve question. `y` runs the plan through the plan gate, with its lock, its desk idle rule, and its pre-checks. `n` returns to the shell and leaves the review file. The studio process does not spawn bootstrap itself.

## Modules

| Piece | Role |
|---|---|
| `src/cyclopsctl/factory/studio.py` | Checks, prompts, stack call, brief, handoff |
| `src/cyclopsctl/factory/plan.py` | `draft_plan` and the approve question, already present |
| `src/cyclopsctl/cli.py` | `factory studio` |
| `src/cyclopsctl/templates/factory-studio-stack-prompt.md` | The two stack rules and the JSON shape |

## Tests

Pytest. No network and no real agent. Prompt input, the `git` runner, and the `PATH` lookup are injected.

`tests/test_factory_studio.py`

- The stack prompt file contains the Rust rule and the web rule.
- Model JSON `{"stack":"web","reason":"It is a page."}` for a description that contains `webpage` is shown as the web stack. Injected Enter keeps it. The brief contains `Verify: npm test`, `Stack: TypeScript, Vite, React`, and the `Test script:` line.
- Injected `s` after a `rust` recommendation writes a brief that contains `Verify: npm test` and does not contain `Verify: cargo test`.
- A description of 19 characters does not call the agent and does not write a brief.
- `q` at the description writes nothing.
- A failing `git ls-remote` exits 1 with `Push an initial commit first.` before the description prompt is shown.
- A stdin that is not a terminal exits 1 with `The factory studio requires a terminal.`
- A Rust answer with no `cargo` on the injected `PATH` exits 1 and writes no brief.
- The studio calls the plan drafter with verify `cargo test` and does not call the bootstrap process starter when the approve answer is `n`.
- A second run with the same description writes plan id `studio-<slug>-2`.
- The studio module, with a lessons file present, sends no line of it to the agent.

## Acceptance

```bash
python -m pytest tests/test_factory_studio.py tests/test_factory_plan.py
```

`python -m pytest` passes.

Manual, once, not part of the agent test budget. Run `cyclopsctl factory studio`, describe a small CLI, keep Rust, answer the three sentences, and answer `n` on the plan. Confirm the brief file exists, no worktree was created, and the main branch did not move.

## Documentation

Update in the same phase: `docs/cli/factory-studio.md`, one CLI bullet in `docs/index.md`, and a short subsection in both operator skills. Do not add a second Build order bullet.

State in that doc: Rust is the recommendation when there is no page, the web recommendation is TypeScript with Vite and React, the repository needs one pushed commit, and the studio stops at the plan question.
