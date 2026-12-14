# Audit `findings.json` writer (`write_findings`)

`cyclopsctl.audit.write_findings` writes version-1 `findings.json` under the audit output directory. It rotates one prior generation into `previous/` when a file already exists, then writes through a temp file and atomic replace. It does not write `report.md`, logs, or CLI exit codes.

## API

```python
from datetime import datetime, timezone
from pathlib import Path

from cyclopsctl.audit import (
    AgentFinding,
    AuditPlan,
    DiscardedFinding,
    MergeResult,
    ScannerFinding,
    write_findings,
)

path = write_findings(
    Path(".cyclopsctl/audit"),
    agent_findings=[],       # validated worker rows (pre-merge list)
    scanner_findings=[],
    discarded=[],
    merge_result=MergeResult(status="skipped", final_findings=[], discarded_ids=[]),
    plan=AuditPlan(slices=[[]], not_reviewed=0, not_reviewed_sample=[]),
    scanner_errors=[],
    models={"worker": "composer-2.5", "merge": "grok-4.7"},
    complete=True,
    start_time=datetime.now(timezone.utc),
)
```

Returns the path to `output_dir/findings.json`.

## Rotation

Rotation runs only when `output_dir/findings.json` already exists:

1. Ensure `output_dir` exists.
2. Recreate `output_dir/previous/` (one generation; prior `previous/` contents are removed).
3. For each of `findings.json`, `report.md`, and `plan.json` that exists in `output_dir`, `shutil.move` it into `previous/`.

If any move raises, the exception propagates and no new `findings.json` is written.

## Atomic write

After rotation (if any), the payload is written to `findings.json.tmp`, then `findings.json.tmp.replace(findings.json)`. A failure during `replace` leaves the rotated copy under `previous/findings.json` and does not restore the top-level file.

## JSON schema (v1)

| Field | Type | Notes |
|-------|------|--------|
| `version` | `1` | Integer |
| `complete` | bool | `false` for interrupted runs (set by orchestrator) |
| `timestamp` | string | UTC `YYYY-MM-DDTHH:MM:SSZ` from `start_time` |
| `models` | object | Caller supplies `worker` and `merge` keys |
| `merge` | string | `MergeResult.status` (`ok`, `skipped`, `failed`) |
| `coverage` | object | `files_sent` (sum of slice sizes), `not_reviewed`, `not_reviewed_sample` from `AuditPlan` |
| `scanner_errors` | array | Opaque dict rows from the orchestrator |
| `scanner_findings` | array | Serialized `ScannerFinding` |
| `agent_findings` | array | Serialized `AgentFinding` |
| `discarded` | array | `reason`, `slice_index`, `raw` per `DiscardedFinding` |

All `file` paths in agent, scanner, and discarded `raw` entries are normalized to POSIX relative form (backslashes converted; no absolute project root). `[redacted]` quotes are stored as-is.

## Related

- Merge agent: `docs/tasks/audit-run-merge.md`
- Plan and coverage fields: `docs/tasks/audit-plan.md`
- PRD output layout: `docs/archive/prd-audit.md`

Tests: `python -m pytest tests/test_audit.py -k write_findings`.