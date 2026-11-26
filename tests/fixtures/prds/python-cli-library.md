# PRD: Tabulate — CLI table formatter library

## Overview

**Tabulate** is a cross-platform Python library that formats rows and columns as ASCII, Markdown, or CSV tables for use in other CLI tools. It has no GUI, no network layer, and no platform-specific native code. Quality is established entirely through **pytest** unit tests on any OS supported by CPython 3.10+.

**Platform:** Platform-neutral (pure Python; verified via unit tests only).

## Goals

- Offer a stable public API: `Table`, `Column`, and `render(format=...)`.
- Support common alignment and padding options without external dependencies beyond the standard library.
- Publish to PyPI with type hints and README examples.

## Requirements

1. Implement `Table.add_row(*cells)` with column count validation and overflow errors.
2. Implement `render("ascii" | "markdown" | "csv")` with deterministic column widths.
3. Export symbols from `tabulate.__init__` and document them in the package docstring.
4. Add `pyproject.toml` with `pytest` as a dev dependency and 90% line coverage threshold in config.
5. Provide CLI entry point `python -m tabulate.demo` that prints a sample table to stdout (demo only).

## Verification

Every check is automated and **local**:

```bash
python -m pytest tests/ -q
python -m pytest tests/ --cov=tabulate --cov-fail-under=90
ruff check src/tabulate
```

1. Unit tests cover edge cases: empty table, wide Unicode cells, CSV escaping, and invalid format names.
2. Integration test loads `tabulate.demo` and asserts non-empty stdout.
3. `mypy src/tabulate` passes with strict mode in CI.

No manual install on a remote machine and no interactive UI walk-through is required for acceptance.