# Audit `report.md` writer (`write_report`)

`cyclopsctl.audit.write_report` renders human-readable `report.md` from the same assembled dict shape as `findings.json` v1 (plus an optional `failed_slices` integer the orchestrator supplies for count lines). It writes through `report.md.tmp` and atomic replace. It does not rotate `previous/` (rotation happens in `write_findings` when a prior `findings.json` exists).

## API

```python
from pathlib import Path

from cyclopsctl.audit import write_report

path = write_report(
    Path(".cyclopsctl/audit"),
    data={
        "merge": "ok",
        "coverage": {
            "files_sent": 10,
            "not_reviewed": 2,
            "not_reviewed_sample": ["src/unreviewed.py"],
        },
        "scanner_errors": [{"name": "trivy", "status": "ran"}],
        "scanner_findings": [],
        "agent_findings": [],
        "discarded": [],
        "failed_slices": 0,
    },
    complete=True,
)
```

Returns `output_dir / "report.md"`.

## Report sections

1. **Incomplete banner** — first line `Incomplete: interrupted.` when `complete` is false; omitted on finished runs.
2. **Counts** — lengths of `scanner_findings`, `agent_findings`, and `discarded`, plus `failed_slices` (default `0`).
3. **Coverage** — `coverage.files_sent`, `coverage.not_reviewed`, and up to 50 bulleted paths from `coverage.not_reviewed_sample`.
4. **Scanners** — one line per `scanner_errors` row (`name` / `binary` / `scanner` plus `status`, or `exit N` from `exit_code` / `exit`). No stdout or stderr.
5. **Scanner findings** — grouped by `kind`; each row shows source, kind, severity (vuln/misconfig) or rule id (secret), file, and line or version.
6. **Agent findings** — id, severity, category, file, line, fenced quote, why, verify. When `merge` is `failed`, a note states the merge pass did not review these rows.
7. **Disclaimer** — last line always: agent rows are hypotheses; scanner rows are tool matches; this command did not confirm either.

`[redacted]` quotes are written verbatim; callers must not place secret text in the dict.

## Related

- JSON output and rotation: `docs/tasks/audit-write-findings.md`
- PRD layout: `docs/archive/prd-audit.md`

Tests: `python -m pytest tests/test_audit.py -k write_report`.