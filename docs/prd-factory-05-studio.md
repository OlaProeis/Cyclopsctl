# PRD: Factory studio

Factory sequence **5 of 8**. Launch this tag after sequence 4. The order is the Factory sequence list in `docs/index.md`.

## Overview

`cyclopsctl factory studio` asks for an app or a game, recommends a stack, asks four short answers, and hands the brief to the sequence 4 plan gate. The studio does not bootstrap and does not open a pull request. Sequence 4 does that after the plan is approved.

Rust is the recommendation for a CLI, a parser, an agent, or a game that has no page. A page someone opens in a browser is TypeScript with Vite and React. The operator can flip that recommendation before the brief is written. One plan uses one stack.

This document is a **phase PRD**. It does not replace `docs/archive/prd.md`. Implement it with `cyclopsctl launch --prd docs/prd-factory-05-studio.md` on a new tag, after `docs/prd-factory-04-plan.md` is done.

## Problem

What sequence 4 does:

- `validate_plan` checks modules, paths, and dependencies.
- A Windows TTY question approves a `review` plan and runs it.
- Drafting from the floor key `m` starts from an existing GitHub item and a verify command found in the repo.
- Nothing asks for a new product, and nothing writes a brief that names Rust or a web stack.

## Goals

- A Windows TTY collects a description and three sentences, and shows one stack recommendation.
- Enter keeps the recommendation. `s` switches it to the other stack before the brief is written.
- The brief's verify command is `cargo test` for Rust and `npm test` for the web stack.
- The studio calls the sequence 4 drafter with that brief. Every module `verify` must equal the brief verify command.
- A refused plan stays `review`. The studio does not start a run on its own.

## Non-goals

- A third stack, a mixed Rust and web plan, or a free-typed stack.
- Studio code that calls `git worktree`, `cyclopsctl bootstrap`, or `gh pr create`.
- Floor keys. Studio is its own command.
- macOS and Linux prompts. Those platforms exit 1 with `The factory studio requires Windows.`

## Command

```text
cyclopsctl factory studio [--project-root PATH]
```

`factory` is already a known command. `studio` is a subcommand. It must not be rewritten to `launch`.

Setup must be complete. Otherwise exit 1 with `Run cyclopsctl factory setup first.`

Non-TTY exits 1 with `The factory studio requires a terminal.` and writes nothing.

## Questions

The prompts are sequential. Empty input on a required field asks again. `q` exits 0 and writes nothing.

| Step | Input |
|---|---|
| Description | 20 to 2000 characters |
| Stack | Enter keeps the recommendation. `s` flips it. Any other key asks again |
| Audience | 1 to 200 characters, one line |
| First slice | 1 to 200 characters, one line |
| Out of scope | 1 to 200 characters, one line |

The stack recommendation is one read-only agent call, Composer preset, timeout 120 seconds, tools `["read", "grep", "glob", "ls"]`. Prompt file: `src/cyclopsctl/templates/factory-studio-stack-prompt.md`. That file states both rules: recommend `rust` for a CLI, a parser, an agent, or a game with no page; recommend `web` when the description includes a page, a site, or an account someone opens. The reply is JSON `{"stack":"rust","reason":"..."}` or `{"stack":"web","reason":"..."}`. `reason` is one sentence, at most 200 characters. An invalid reply is repaired once. A second failure exits 1 and writes nothing.

Python accepts only `rust` or `web`. The screen prints the stack and the reason before the Enter / `s` key.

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

The web stack writes these two lines instead:

```text
Stack: TypeScript, Vite, React
Verify: npm test
```

## Plan

Call the sequence 4 draft function with this brief and this verify command. Do not use the README test-command search. The draft prompt receives the brief file.

After a valid plan is written, reject it with one repair when any module would need a verify command other than the brief's verify command. The plan object sequence 4 stores has one `verify` field. Set that field from the brief. A model reply that cannot be validated under that verify command follows the sequence 4 one-repair rule.

On a valid `review` plan, call the sequence 4 approve question. `y` runs the plan through sequence 4. `n` returns to the shell and leaves the review file. The studio process does not spawn bootstrap itself.

## Modules

| Piece | Role |
|---|---|
| `src/cyclopsctl/factory/studio.py` | Prompts, stack call, brief, handoff |
| `src/cyclopsctl/factory/plan.py` | Draft and approve, already present. Add a brief entry that takes the brief path and the verify command |
| `src/cyclopsctl/cli.py` | `factory studio` |
| `src/cyclopsctl/templates/factory-studio-stack-prompt.md` | The two stack rules and the JSON shape |

## Tests

Pytest. No network and no real agent. Prompt input is injected.

`tests/test_factory_studio.py`

- The stack prompt file contains the Rust rule and the web rule.
- Model JSON `{"stack":"web","reason":"It is a page."}` for a description that contains `webpage` is shown as the web stack. Injected Enter keeps it. The brief contains `Verify: npm test` and `Stack: TypeScript, Vite, React`.
- Injected `s` after a `rust` recommendation writes a brief that contains `Verify: npm test` and does not contain `Verify: cargo test`.
- A description of 19 characters does not call the agent and does not write a brief.
- `q` at the description writes nothing.
- A non-Windows stub exits 1 with `The factory studio requires Windows.`
- The studio calls the plan drafter and does not call the bootstrap process starter when the approve answer is `n`.
- Module JSON whose only possible verify line differs from `cargo test` on a Rust brief is repaired once through the plan validator.

## Acceptance

```bash
python -m pytest tests/test_factory_studio.py tests/test_factory_plan.py
```

`python -m pytest` passes.

Manual, once, not part of the agent test budget. Run `cyclopsctl factory studio`, describe a small CLI, keep Rust, answer the three sentences, and answer `n` on the plan. Confirm the brief file exists, no worktree was created, and the main branch did not move.

## Documentation

Update in the same phase: `docs/cli/factory-studio.md`, one CLI bullet in `docs/index.md`, and a short subsection in both operator skills. Do not add a second Factory sequence bullet.

State in that doc: Rust is the recommendation when there is no page, the web recommendation is TypeScript with Vite and React, and the studio stops at the plan question.
