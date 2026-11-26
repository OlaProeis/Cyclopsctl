# PRD: Stamp

Shell scripts on the team need one way to turn a name into a greeting. Stamp is that greeting: first a Python function, then a command that prints it.

## Overview

`greet("Ada")` returns `Hello, Ada`. Once that function exists, `python -m stamp Ada` prints the same line and exits. There is no other behavior.

## Tech stack

- **Language:** Python 3.11
- **Dependencies:** standard library and pytest only
- **Layout:**

```
stamp/
  __init__.py      # greet(name) -> str
  __main__.py      # python -m stamp <name>
tests/
  test_greet.py
  test_cli.py
```

## Phase 1: Library

Ship the function before the command.

- `stamp/__init__.py` exports `greet(name: str) -> str`.
- `greet("Ada")` returns `Hello, Ada`.
- A blank or whitespace-only name raises `ValueError`.
- `tests/test_greet.py` covers a normal name and a blank name.

## Phase 2: Command line

The command calls `greet`. It does not format the name on its own.

- `python -m stamp Ada` prints `Hello, Ada` and a newline, then exits 0.
- No name, or a blank name, exits 2 and writes one usage line to stderr.
- `tests/test_cli.py` checks stdout, stderr, and the exit code.
- One command only. No flags, no files, no second subcommand.

## Out of scope

A web page, packaging, config files, logging, and any command besides `python -m stamp`.

## Acceptance

```bash
python -m pytest
```
