# PRD: ClickHello

The office front desk runs a laptop on Ubuntu. ClickHello is the page on that laptop: a visitor types their name, and the screen greets them.

## Overview

One page, served by Python's standard library. No accounts, no database, no build step. A visitor opens `http://127.0.0.1:8765/`, types a name, and submits. The page then shows `Hello, <name>`.

We use it in Firefox on that Ubuntu machine. It does not depend on Windows APIs or on any special hardware.

## Tech stack

- **Language:** Python 3.11
- **Server:** `http.server`. No Flask, Node, or database.
- **Tests:** pytest
- **Layout:**

```
clickhello/
  __init__.py
  __main__.py      # python -m clickhello  →  port 8765
  index.html
tests/
  test_page.py
```

## Requirements

1. `clickhello/index.html` has a text field for the visitor's name and a submit button labeled `Say hello`. A few lines of JavaScript are enough. No CSS framework.
2. A non-empty name shows `Hello, <name>` on the page, using the name they typed.
3. An empty name shows `Please enter your name` and does not show a greeting.
4. `python -m clickhello` serves that file at `http://127.0.0.1:8765/` and nothing else.
5. `tests/test_page.py` reads `index.html` and checks that the form, the button label, and both messages are in the file.

## Out of scope

Accounts, extra pages, a database, Docker, packaging, and deployment.

## Acceptance

Automated:

```bash
python -m pytest
```

Release check, on the Ubuntu laptop, once the server is running: a browser walk-through of the page. Open it, submit a name, and confirm the greeting uses that name. Submit an empty name and confirm the error shows instead of a greeting.
