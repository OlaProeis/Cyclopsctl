# PRD: Factory audit hook

Factory sequence **7 of 8**. Launch this tag after sequence 2 and sequence 6. The order is the Factory sequence list in `docs/index.md`.

## Overview

Add `cyclopsctl factory audit`. It runs the sequence 6 command `cyclopsctl audit --yes` and prints the report path. It does not scan, does not score findings, and does not change the repository.

Sequence 6 remains `docs/prd-audit.md`. This PRD does not move that command into the factory package.

This document is a **phase PRD**. It does not replace `docs/archive/prd.md`. Implement it with `cyclopsctl launch --prd docs/prd-factory-07-audit.md` on a new tag, after both `docs/prd-factory-02-floor.md` and `docs/prd-audit.md` are done.

## Problem

What the code does after sequence 2 and sequence 6:

- `cyclopsctl audit --yes` writes `.cyclopsctl/audit/findings.json` and `.cyclopsctl/audit/report.md` when sequence 6 is installed.
- The factory CLI has listen, status, setup, and the floor. It has no audit subcommand.
- An unknown top-level command is rewritten to `launch`. A factory subcommand must not use that rewrite. `cyclopsctl factory audit` is parsed as factory's subcommand.

## Goals

- `cyclopsctl factory audit` exits 1 with `Sequence 6 is not installed.` when `cyclopsctl audit --help` does not mention the audit command, and it does not spawn a run.
- When the help check passes, the child argv is `sys.executable -m cyclopsctl audit --yes --project-root <root>`.
- The factory exit code is the child exit code.
- On exit 0, stdout includes the line `Report: .cyclopsctl/audit/report.md` and, when `findings.json` is a JSON object with a `findings` array, the line `Findings: <count>`.
- The factory does not write those audit files itself.

## Non-goals

- Reimplementing the index, the scanners, the quote check, or the merge pass.
- Opening a pull request, writing a task, or editing a source file.
- A wizard checkbox. The command is the surface.
- Parsing finding severities or discarding rows. Sequence 6 already did that.
- A new credential or a new Python dependency.

## Command

```text
cyclopsctl factory audit [--project-root PATH]
```

The help check runs first:

```text
<sys.executable> -m cyclopsctl audit --help
```

Exit 0 and stdout or stderr containing the word `audit` is installed. Any other result exits 1 with `Sequence 6 is not installed.` and does not start the audit child.

The audit child uses the parent environment. Stdin is `DEVNULL`. Stdout and stderr are inherited so the sequence 6 plan and report text stay visible. The process starter is injected in tests.

The Windows floor gains key `u`. It calls the same function and then reprints the two summary lines in the floor footer. A non-zero result reprints `Audit exited <code>.` The floor does not parse the report.

`factory audit` works without a TTY and on every platform. It does not take the listener lock.

## Report lines

After exit 0, read `.cyclopsctl/audit/findings.json` when it exists. A JSON object with a list at `findings` prints `Findings: <len>`. A missing file, invalid JSON, or a missing list prints `Findings: unavailable` and still exits 0. The report line is printed whenever the child exited 0, even when the file is missing.

Exit codes other than 0 print nothing of those two lines. The child already wrote its own stderr.

## Modules

| Piece | Role |
|---|---|
| `src/cyclopsctl/factory/audit_hook.py` | Help check, child argv, summary lines |
| `src/cyclopsctl/factory/floor.py` | Key `u` |
| `src/cyclopsctl/cli.py` | `factory audit` |

`audit_hook.py` does not import `cursor_sdk`.

## Tests

Pytest. No audit agent and no scanner.

`tests/test_factory_audit_hook.py`

- Help text that is launch help, with no `audit` word, exits 1, prints `Sequence 6 is not installed.`, and does not call the audit starter. Use a help string that is the launch usage line.
- Help text containing `cyclopsctl audit` spawns one child whose argv ends with `audit`, `--yes`, and `--project-root`.
- Child exit 0 and a findings file with two objects prints `Report: .cyclopsctl/audit/report.md` and `Findings: 2`.
- Child exit 2 prints neither summary line and the factory exits 2.
- Child exit 0 and a missing findings file prints `Findings: unavailable` and exits 0.
- The hook does not create or modify files under `.cyclopsctl/audit/`. The test writes the findings file itself.
- `factory audit` is not rewritten to `launch`.

## Acceptance

```bash
python -m pytest tests/test_factory_audit_hook.py
```

`python -m pytest` passes.

Manual, once, not part of the agent test budget, only after sequence 6 is installed: `cyclopsctl factory audit`. The command exits 0 or 2. `git status` shows no change outside `.cyclopsctl/audit/` and `.cyclopsctl/logs/`.

## Documentation

Update in the same phase: a short section in `docs/cli/factory-floor.md` for `factory audit` and the `u` key. One CLI bullet in `docs/index.md`. Do not add a second Factory sequence bullet.

State in that doc: the factory hook runs `cyclopsctl audit` and does not turn findings into pull requests.
