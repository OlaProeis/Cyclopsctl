# PRD: Chime

Chime is a greeting in two steps. First a command prints it. Then a page shows the same line. The page is not started until the command is done.

It runs on Ubuntu. It does not use Windows APIs or special hardware.

## Tech stack

- **Language:** Python 3.11
- **Dependencies:** standard library and pytest only
- **Layout:**

```
chime/
  __init__.py      # greet(name) -> str
  __main__.py      # python -m chime <name>
  page.html        # phase 2 only
tests/
  test_greet.py
  test_cli.py
  test_page.py
```

## Phase 1: Command

Ship the command before any page.

- `chime/__init__.py` exports `greet(name: str) -> str`.
- `greet("Ada")` returns `Hello, Ada`. A blank name raises `ValueError`.
- `python -m chime Ada` prints `Hello, Ada` and a newline, then exits 0.
- No name, or a blank name, exits 2 and writes one usage line to stderr.
- `tests/test_greet.py` and `tests/test_cli.py` cover those cases.
- No page, no server, and no second command in this phase.

Phase 1 check, separate from the page: install this project on a clean Ubuntu machine that has never seen the repo, run `python -m chime Ada`, and confirm the printed line and the exit code. The report names the command, the stdout, and the exit code. This check finishes before Phase 2 starts. It is not a browser walk-through.

## Phase 2: Page

This phase starts after Phase 1 is done, including the install check above.

The page calls `greet`. It does not format the name on its own.

- `chime/page.html` has one text field and a button labeled `Say hello`.
- A non-empty name shows `Hello, <name>` on the page.
- An empty name shows `Please enter your name` and does not show a greeting.
- `python -m chime --serve` serves that file at `http://127.0.0.1:8765/` and nothing else.
- `tests/test_page.py` reads `page.html` and checks the button label and both messages.

Phase 2 check, a second check and not the Phase 1 install: a browser walk-through of `http://127.0.0.1:8765/` in Firefox once the server is running. Submit `Ada` and confirm the greeting uses that name. Submit an empty name and confirm the error shows instead of a greeting. The report quotes both results. This check needs the project code.

## Out of scope

Accounts, a database, packaging, more than one page, and any command besides `python -m chime`.

## Acceptance

```bash
python -m pytest
```
