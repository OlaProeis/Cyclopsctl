# Audit OSV scanner (`run_osv`) and CVSS v3.1 base score

`cyclopsctl.audit.run_osv` runs osv-scanner through the shared scanner runner and keeps high or critical vulnerability rows. `compute_cvss31_base_score` is a stdlib-only CVSS v3.0/v3.1 base-score calculator used by that filter. Neither function writes `findings.json` or invokes agents.

## CVSS base score

```python
from cyclopsctl.audit import compute_cvss31_base_score

compute_cvss31_base_score("CVSS:3.1/AV:N/AC:L/PR:N/UI:N/S:U/C:H/I:H/A:H")
```

Returns `float | None`. Vectors must start with `CVSS:3.0/` or `CVSS:3.1/`. Required metrics are `AV`, `AC`, `PR`, `UI`, `S`, `C`, `I`, and `A`. Impact, exploitability, and base score follow the CVSS v3.1 formulae (`math` only). Any parse error, including a CVSS v2 vector, returns `None` and does not raise.

## API

```python
from pathlib import Path
from cyclopsctl.audit import run_osv

findings, status = run_osv(project_root, timeout=400, run_fn=None)
```

| Return | Meaning |
|--------|---------|
| `(findings, "ran")` | Exit 0 or 1 and a JSON object whose `results` value is an array |
| `([], "error")` | Any other exit, bad JSON, or a missing or non-array `results` key |
| `([], "timeout")` | `run_scanner` timed out |

## Command line

`osv-scanner scan --format json -r .` with `cwd` set to `root`. See `run_scanner` in `docs/tasks/audit-scanner-runner.md`.

## Keep filter

For each `results[].packages[].vulnerabilities[]` row, keep the vulnerability when any of these hold:

- `database_specific.severity` or `ecosystem_specific.severity` is `HIGH` or `CRITICAL` (case-insensitive)
- any `severity[].score` string parses as a float `>= 7.0`
- any `severity[].score` starts with `CVSS:3.0/` or `CVSS:3.1/` and `compute_cvss31_base_score` returns `>= 7.0`

The row severity is `critical` when the highest numeric score (parsed float or computed base score) is `>= 9.0`, otherwise `high`.

## JSON mapping

| OSV field | `ScannerFinding` |
|-----------|------------------|
| vulnerability `id` | `id` |
| `packages[].package.name` / `version` | `pkg` / `version` |
| `results[].source.path` via `_to_rel` | `file` (may be `None` when the path is missing or outside `root`) |

Fixed fields: `source=osv-scanner`, `kind=vulnerability`, `rule_id=None`, `line=None`, `title=None`.

## Related docs

- Subprocess runner and types: `docs/tasks/audit-scanner-runner.md`.
- Path helper: `docs/tasks/audit-trivy.md` (`_to_rel`).
- Timeouts: `docs/setup/audit-config.md` (`scanner_timeout_seconds`).

## Tests

`tests/test_audit.py -k osv` — critical vs low vectors, keep/drop, exit code 1 as success, exit code 2 as error, and `None` for a CVSS v2 vector.
