# Audit Trivy scanner (`run_trivy`)

`cyclopsctl.audit.run_trivy` runs Trivy filesystem scan output through the shared scanner runner and maps JSON into `ScannerFinding` rows. It does not write `findings.json` or invoke agents.

## API

```python
from pathlib import Path
from cyclopsctl.audit import run_trivy

findings, status = run_trivy(
    project_root,
    skipped_dirs,  # one --skip-dirs name per entry (same set as walk_source_files)
    timeout=400,
    run_fn=None,  # optional inject for tests
)
```

| Return | Meaning |
|--------|---------|
| `(findings, "ran")` | Exit 0 and JSON parsed into zero or more rows |
| `([], status)` | `timeout`, `error`, or invalid JSON from `run_scanner` / `json.loads` |

Successful parse with no rows still returns `"ran"`.

## Command line

Argv (no `--skip-db-update`):

`trivy fs --quiet --no-progress --skip-version-check --scanners vuln,secret,misconfig --severity HIGH,CRITICAL --format json` plus `--skip-dirs <name>` for each entry in `skipped_dirs`, then `.`.

`cwd` is `root`. See `run_scanner` in `docs/tasks/audit-scanner-runner.md`.

## Path normalization (`_to_rel`)

`_to_rel(path_str, root)` resolves the path against `root`, returns a POSIX path relative to `root`, or `None` when the resolved path is outside the project. Findings whose `Target` does not map under `root` are dropped.

## JSON mapping

Top-level `Results[]` (filesystem report):

| Trivy array | `ScannerFinding` |
|-------------|------------------|
| `Vulnerabilities[]` | `source=trivy`, `kind=vulnerability`, `id=VulnerabilityID`, `pkg=PkgName`, `version=InstalledVersion`, `severity=Severity.lower()`, `file` from `Target` |
| `Secrets[]` | `source=trivy`, `kind=secret`, `rule_id=RuleID`, `file`, `line=StartLine`; only those fields — `Match`, `Code`, and other keys are never stored |
| `Misconfigurations[]` | `source=trivy`, `kind=misconfig`, `id=ID`, `severity=Severity.lower()`, `file`, `title=Title[:200]` |

## Related docs

- Subprocess runner and types: `docs/tasks/audit-scanner-runner.md`.
- Skip-dir names for inventory: `docs/tasks/audit-walk-source-files.md` (`_SKIP_DIR_NAMES`).
- Timeouts: `docs/setup/audit-config.md` (`scanner_timeout_seconds`).
- Product scope: `docs/archive/prd-audit.md`.

## Tests

`tests/test_audit.py -k trivy` — CVE and secret fixture (secret row has no `Match`/`Code`), argv includes `--skip-dirs` and excludes `--skip-db-update`, and targets outside `root` produce no rows.