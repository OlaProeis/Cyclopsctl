# Audit run log (`AuditLog` / `open_audit_log`)

`cyclopsctl.audit.open_audit_log` opens an append-only UTF-8 log under `.cyclopsctl/logs/` (or any `logs_dir` the orchestrator passes). Each run gets a new file; the log records plan summary, scanner outcomes, agent ids, and discard reasons. It never records scanner stdout/stderr or agent transcripts.

## API

```python
from pathlib import Path

from cyclopsctl.audit import AuditLog, AuditPlan, open_audit_log

audit_log = open_audit_log(Path(".cyclopsctl/logs"))
audit_log.log_plan(plan)
audit_log.log_scanner("trivy", 0, 3)
audit_log.log_agent("agent-abc", "worker", slice_index=0)
audit_log.log_discard("w1", "quote")
audit_log.close()
```

`AuditLog` supports context managers (`with open_audit_log(...) as log:`). `AuditLog.path` is the open log file.

## File naming

`open_audit_log` creates `logs_dir` if needed and opens:

`audit-YYYYMMDDTHHMMSSZ.log` (UTC, no colons in the compact timestamp).

## Line format

Every line starts with a UTC ISO-8601 prefix (`YYYY-MM-DDTHH:MM:SSZ`) from `_utc_iso8601_z`, then structured key=value fields:

| Method | Fields |
|--------|--------|
| `log_plan` | `plan slices=<n> files=<m>` — file count is the sum of paths in all slices |
| `log_scanner` | `scanner name=… exit_code=… findings=…` — `exit_code=none` when the scanner timed out (`exit_code` argument is `None`) |
| `log_agent` | `agent id=… role=… slice_index=…` — `slice_index=none` for merge agents |
| `log_discard` | `discard id=… reason=…` |

## Out of scope here

`run_audit()` calls this log and may append a `warning` line when a source file outside `.cyclopsctl/` changes during the run (`docs/tasks/audit-run.md`). Tests: `python -m pytest tests/test_audit.py -k audit_log`.

## Related

- PRD log policy: `docs/archive/prd-audit.md` (log vs report/scanner output).
- Findings and report writers: `docs/tasks/audit-write-findings.md`, `docs/tasks/audit-write-report.md`.