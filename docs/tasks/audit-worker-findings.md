# Audit worker finding validation

`cyclopsctl.audit.validate_worker_findings` turns `WorkerResult` replies into kept `AgentFinding` rows and `DiscardedFinding` rows. It does not merge agents or write `findings.json`.

## API

```python
from cyclopsctl.audit import validate_worker_findings
from cyclopsctl.config import AuditConfig

kept, discarded = validate_worker_findings(results, slices, root, AuditConfig())
```

JSON is extracted with `cyclopsctl.tasks.parse_prd.extract_json_text` (not a second parser). A reply with no JSON, or without a `findings` array, sets that `WorkerResult.failed` and skips the slice.

## Per-row checks

Order is fixed. The first failure is the discard reason.

1. **schema** — `title`, `why`, and `verify` are strings; `file` and `quote` are strings; `line` is an int (booleans rejected); `severity` and `confidence` are `high`, `medium`, or `low`; `category` is one of `injection`, `auth`, `deserialization`, `path-traversal`, `command-execution`, `hardcoded-secret`, `xss`.
2. **path** — `file` is relative, resolves inside `root`, and is a member of `slices[slice_index]` (POSIX form).
3. **quote** — file text is read as UTF-8 and passed to `find_quote` with `max_lines=config.quote_max_lines` and `reported_line` set to the reported line. `None` discards the row. A match replaces `line` with the returned start line.
4. **confidence** — `confidence == "low"`.
5. **severity** — `severity == "low"`.

## Redaction and dedup

`hardcoded-secret` stores `quote` as `[redacted]` on the kept finding and on `DiscardedFinding.raw` when the row is discarded. The original quote is not kept on either object.

Dedup key is `(file, quote before redaction)`. A later row with the same key replaces the kept row only when its severity is higher. Ids `w1`, `w2`, … are assigned after dedup in first-appearance order, so the earlier slot keeps the id.

## Related docs

- Quote matcher: `docs/tasks/audit-find-quote.md`.
- Worker loop that produces `WorkerResult`: `docs/tasks/audit-run-workers.md`.
- Worker JSON shape: `docs/tasks/audit-worker-prompt.md`.

## Tests

`tests/test_audit.py -k validate_worker` — nearest-line correction, substring quote, low confidence, low severity, unknown category, path outside the slice, higher-severity dedup, secret redaction, and CRLF source with an LF quote.
