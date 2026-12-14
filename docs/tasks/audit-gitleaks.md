# Audit Gitleaks scanner and selection (`run_gitleaks`, `_choose_scanners`)

`cyclopsctl.audit.run_gitleaks` runs Gitleaks directory scan output through the shared scanner runner and maps JSON into secret `ScannerFinding` rows. `_choose_scanners` picks which external scanners the audit orchestrator should run based on PATH and `--no-scanners`. Neither function writes `findings.json` or invokes agents.

## Scanner selection (`_choose_scanners`)

```python
from cyclopsctl.audit import _choose_scanners

names = _choose_scanners(no_scanners=False)
```

| `no_scanners` | PATH | Result |
|---------------|------|--------|
| `True` | any | `[]` |
| `False` | `trivy` present | `["trivy"]` only — `osv-scanner` and `gitleaks` are not run |
| `False` | no `trivy` | `["osv-scanner", "gitleaks"]` filtered to binaries actually on PATH (order preserved) |

Selection uses `is_binary_on_path()` (`shutil.which`). See `docs/archive/prd-audit.md` for product rules (Trivy covers secrets; fallback scanners when Trivy is absent).

## API (`run_gitleaks`)

```python
from pathlib import Path
from cyclopsctl.audit import run_gitleaks

findings, status = run_gitleaks(
    project_root,
    timeout=400,
    run_fn=None,  # optional inject for tests
)
```

| Return | Meaning |
|--------|---------|
| `(findings, "ran")` | Exit 0 and JSON parsed into zero or more rows |
| `([], status)` | `timeout`, `error`, or invalid JSON / wrong top-level shape from `run_scanner` / `json.loads` |

Non-zero exit is always an error. Successful parse with no rows still returns `"ran"`.

## Command line

Argv:

`gitleaks dir . --no-banner --redact --exit-code 0 --report-format json --report-path -`

`cwd` is `root`. `--report-path -` writes the JSON report to stdout. See `run_scanner` in `docs/tasks/audit-scanner-runner.md`.

## JSON mapping

Stdout must decode to either:

- a JSON **array** of finding objects, or
- a JSON **object** with a `findings` array.

Each object contributes at most one row:

| Gitleaks field | `ScannerFinding` |
|----------------|------------------|
| `RuleID` | `rule_id` (string only) |
| `File` | `file` via `_to_rel(File, root)` |
| `StartLine` | `line` when an `int` |

Fixed fields: `source=gitleaks`, `kind=secret`. `Secret`, `Match`, and all other keys are never stored. Rows whose `File` does not map under `root` are dropped (same `_to_rel` rules as Trivy — see `docs/tasks/audit-trivy.md`).

## Related docs

- Subprocess runner and types: `docs/tasks/audit-scanner-runner.md`.
- Trivy (preferred when on PATH): `docs/tasks/audit-trivy.md`.
- OSV fallback: `docs/tasks/audit-osv.md`.
- Timeouts: `docs/setup/audit-config.md` (`scanner_timeout_seconds`).
- Product scope: `docs/archive/prd-audit.md`.

## Tests

`tests/test_audit.py -k gitleaks` — argv flags (`--redact`, `--exit-code`, `--report-path -`), secret field redaction, `{"findings": [...]}` wrapper, and `_choose_scanners` behavior with mocked PATH.